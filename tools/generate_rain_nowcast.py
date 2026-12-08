"""Generate static Leaflet rain overlays from a CF WRF snapshot using pySTEPS."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

import numpy as np
from PIL import Image
from pyproj import CRS, Proj, Transformer
from pysteps.extrapolation.semilagrangian import extrapolate
from scipy.ndimage import map_coordinates
import xarray as xr


RAIN_VARIABLE = "Precipitation_rate_surface"
U_VARIABLE = "u-component_of_wind_height_above_ground"
V_VARIABLE = "v-component_of_wind_height_above_ground"
LEVELS = [0.1, 0.5, 1, 2, 5, 10, 20, 50]
COLORS = ["#91cfff", "#369cf0", "#2066d6", "#29b567",
          "#e4d635", "#f49b27", "#e44735", "#ae2987"]


@dataclass
class WrfInput:
    rain: np.ndarray
    u: np.ndarray
    v: np.ndarray
    x: np.ndarray
    y: np.ndarray
    crs: CRS
    valid_time: np.datetime64
    wind_height: float
    wind_reference: str | None = None
    wind_reference_evidence: str = "Input metadata does not specify the wind reference"


def axis_metres(axis: xr.DataArray) -> np.ndarray:
    units = str(axis.attrs.get("units", ""))
    if units not in ("m", "km"):
        raise ValueError(f"{axis.name}: expected coordinate units m or km, got {units!r}")
    values = np.asarray(axis.values, dtype=float) * (1000 if units == "km" else 1)
    if values.ndim != 1 or len(values) < 2 or not np.isfinite(values).all():
        raise ValueError(f"{axis.name}: expected a finite one-dimensional coordinate")
    spacing = np.diff(values)
    if not ((spacing > 0).all() or (spacing < 0).all()):
        raise ValueError(f"{axis.name}: coordinates must be strictly monotonic")
    if not np.allclose(spacing, spacing[0], rtol=1e-4, atol=0.1):
        raise ValueError(f"{axis.name}: pySTEPS requires regular grid spacing")
    return values


def read_wrf(path: Path, time_index: int, wind_height: float) -> WrfInput:
    with xr.open_dataset(path, engine="netcdf4") as ds:
        rain = ds[RAIN_VARIABLE]
        if rain.dims != ("time1", "y", "x"):
            raise ValueError(f"Expected {RAIN_VARIABLE} dimensions (time1, y, x)")
        if not 0 <= time_index < rain.sizes["time1"]:
            raise ValueError("time-index is outside the WRF precipitation time coordinate")
        rain_units = str(rain.attrs.get("units", ""))
        if rain_units not in ("kg/m2/s", "kg m-2 s-1", "mm/h"):
            raise ValueError(f"Unsupported rain-rate units: {rain_units!r}; accumulation is not a rate")
        crs = CRS.from_cf(ds[str(rain.attrs["grid_mapping"])].attrs)
        if not crs.is_projected:
            raise ValueError("Expected a projected WRF grid")
        x, y = axis_metres(ds["x"]), axis_metres(ds["y"])
        valid_time = np.datetime64(ds["time1"].values[time_index], "ns")
        if np.isnat(valid_time):
            raise ValueError("WRF precipitation valid time is missing")
        fields = []
        references = []
        for name, direction in ((U_VARIABLE, "eastward"), (V_VARIABLE, "northward")):
            field = ds[name]
            if field.dims != ("time1", "height_above_ground", "y", "x"):
                raise ValueError(f"{name}: expected wind dimensions (time1, height_above_ground, y, x)")
            if field.attrs.get("units") != "m/s":
                raise ValueError(f"{name}: wind units must be m/s")
            if field.attrs.get("grid_mapping") != rain.attrs["grid_mapping"]:
                raise ValueError(f"{name}: wind and rain must use the same grid mapping")
            standard = str(field.attrs.get("standard_name", ""))
            if standard.startswith(f"grid_{direction}_wind"):
                references.append("grid")
            elif standard.startswith(f"{direction}_wind"):
                references.append("earth")
            elif "wind" in standard:
                raise ValueError(f"{name}: standard_name does not match the {direction} component")
            else:
                references.append(None)
            if ds["height_above_ground"].attrs.get("units") != "m":
                raise ValueError("Wind heights must be in metres")
            heights = np.asarray(ds["height_above_ground"].values, dtype=float)
            matches = np.flatnonzero(np.isclose(heights, wind_height))
            if len(matches) != 1:
                raise ValueError(f"Wind height {wind_height:g} m is unavailable; choose from {heights.tolist()}")
            fields.append(np.asarray(field.isel(time1=time_index, height_above_ground=int(matches[0])).values,
                                     dtype=float))
        rate = np.asarray(rain.isel(time1=time_index).values, dtype=float)
        if rain_units != "mm/h":
            rate *= 3600
        rate = np.where(np.isfinite(rate) & (rate >= 0), rate, np.nan)
    if not np.isfinite(rate).any():
        raise ValueError("Precipitation has no valid non-negative rain rates")
    if not all(np.isfinite(field).all() for field in fields):
        raise ValueError("Wind contains missing/nonfinite values; cannot infer advection there")
    if x[1] < x[0]:
        x, rate = x[::-1], rate[:, ::-1]
        fields = [field[:, ::-1] for field in fields]
    if y[1] < y[0]:
        y, rate = y[::-1], rate[::-1, :]
        fields = [field[::-1, :] for field in fields]
    if references[0] != references[1]:
        raise ValueError("Wind component metadata has inconsistent earth/grid references")
    evidence = ("CF standard_name attributes" if references[0] else
                "Input metadata does not specify the wind reference")
    return WrfInput(rate, fields[0], fields[1], x, y, crs, valid_time, wind_height,
                    references[0], evidence)


def wind_velocity(data: WrfInput, interval_minutes: int, reference: str) -> np.ndarray:
    """Convert physical winds to grid pixels per forecast interval."""
    if data.wind_reference is not None and data.wind_reference != reference:
        raise ValueError(f"Requested {reference}-relative winds contradict {data.wind_reference} metadata")
    dx, dy = data.x[1] - data.x[0], data.y[1] - data.y[0]
    xx, yy = np.meshgrid(data.x, data.y)
    inverse = Transformer.from_crs(data.crs, data.crs.geodetic_crs, always_xy=True)
    lon, lat = inverse.transform(xx, yy)
    if reference == "grid":
        factors = Proj(data.crs).get_factors(lon, lat)
        if not np.allclose(factors.parallel_scale, factors.meridional_scale, rtol=1e-5):
            raise ValueError("Grid-relative physical winds require a conformal projection")
        # WRF winds are physical m/s, while x/y spacing is in projected metres.
        grid_u = data.u * np.asarray(factors.parallel_scale)
        grid_v = data.v * np.asarray(factors.meridional_scale)
    elif reference == "earth":
        forward = Transformer.from_crs(data.crs.geodetic_crs, data.crs, always_xy=True)
        bearing = np.degrees(np.arctan2(data.u, data.v))
        speed = np.hypot(data.u, data.v)
        # A one-second geodesic step accounts for convergence and projection scale.
        next_lon, next_lat, _ = data.crs.get_geod().fwd(lon, lat, bearing, speed)
        next_x, next_y = forward.transform(next_lon, next_lat)
        grid_u, grid_v = next_x - xx, next_y - yy
    else:
        raise ValueError("wind reference must be earth or grid")
    velocity = np.stack((grid_u / dx, grid_v / dy)) * interval_minutes * 60
    if not np.isfinite(velocity).all():
        raise ValueError("Projected advection velocity is nonfinite")
    return velocity


def predict(data: WrfInput, interval: int, horizon: int, reference: str) -> np.ndarray:
    if interval <= 0 or horizon <= 0 or horizon % interval:
        raise ValueError("Horizon must be a positive multiple of the positive interval")
    velocity = wind_velocity(data, interval, reference)
    forecast = extrapolate(data.rain, velocity, horizon // interval,
                           outval=np.nan, allow_nonfinite_values=True)
    return np.concatenate((data.rain[None, :, :], forecast), axis=0)


def mercator_grid(data: WrfInput, size: int) -> tuple[np.ndarray, list[list[float]]]:
    if not 64 <= size <= 2048:
        raise ValueError("Image size must be between 64 and 2048 pixels")
    dx, dy = data.x[1] - data.x[0], data.y[1] - data.y[0]
    left, right = data.x[0] - dx / 2, data.x[-1] + dx / 2
    bottom, top = data.y[0] - dy / 2, data.y[-1] + dy / 2
    forward = Transformer.from_crs(data.crs, "EPSG:3857", always_xy=True, force_over=True)
    west, south, east, north = forward.transform_bounds(left, bottom, right, top, densify_pts=101)
    if not np.isfinite([west, south, east, north]).all() or east <= west or north <= south:
        raise ValueError("Invalid Web Mercator bounds")
    if east - west > 20037508:
        raise ValueError("Domain spans more than half the world; split it before rendering")
    height = max(1, round(size * (north - south) / (east - west)))
    if height > 4096:
        raise ValueError("Projected image aspect ratio is too tall")
    mx = west + (np.arange(size) + 0.5) * (east - west) / size
    my = north - (np.arange(height) + 0.5) * (north - south) / height
    xx, yy = np.meshgrid(mx, my)
    inverse = Transformer.from_crs("EPSG:3857", data.crs, always_xy=True, force_over=True)
    sx, sy = inverse.transform(xx, yy)
    sample_coordinates = np.array([(sy - data.y[0]) / dy, (sx - data.x[0]) / dx])
    geographic = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True, force_over=True)
    min_lon, min_lat = geographic.transform(west, south)
    max_lon, max_lat = geographic.transform(east, north)
    return sample_coordinates, [[min_lat, min_lon], [max_lat, max_lon]]


def colorize(rate: np.ndarray, levels: list[float] = LEVELS, colors: list[str] = COLORS) -> np.ndarray:
    indices = np.searchsorted(levels, rate, side="right") - 1
    palette = np.array([tuple(bytes.fromhex(color[1:])) + (255,) for color in colors], dtype=np.uint8)
    rgba = palette[np.clip(indices, 0, len(colors) - 1)]
    rgba[~np.isfinite(rate) | (rate < levels[0])] = 0
    return rgba


def utc_string(value: np.datetime64) -> str:
    return np.datetime_as_string(value, unit="s") + "Z"


def generate(path: Path, output: Path, interval: int, horizon: int, time_index: int,
             wind_height: float, reference: str, size: int) -> dict:
    data = read_wrf(path, time_index, wind_height)
    frames = predict(data, interval, horizon, reference)
    coordinates, bounds = mercator_grid(data, size)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    run_dir = output / "runs" / run_id
    run_dir.mkdir(parents=True)
    manifest = {
        "schemaVersion": 1,
        "product": "wrf-pysteps-extrapolation",
        "analysisTime": utc_string(data.valid_time),
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "inputFile": path.name,
        "motion": (f"Wind-driven advection at {wind_height:g} m; "
                   f"{'metadata identifies' if data.wind_reference else 'assumed'} {reference}-relative winds"),
        "windReferenceEvidence": data.wind_reference_evidence,
        "method": "pySTEPS semi-Lagrangian extrapolation of one WRF rain-rate field",
        "limitations": [
            "Not radar-based; wind is only a proxy for precipitation motion",
            "No storm initiation, growth or decay; not a calibrated probability forecast",
            "Rain below 0.1 mm/h, missing input and advection outside the domain are transparent",
            "Input valid time, not generation time, defines the forecast origin",
        ],
        "units": "mm/h",
        "intervalMinutes": interval,
        "horizonMinutes": horizon,
        "bounds": bounds,
        "levels": LEVELS,
        "colors": COLORS,
        "frames": [],
    }
    for i, frame in enumerate(frames):
        image_name = f"rain_{i * interval:03d}.png"
        reprojected = map_coordinates(frame, coordinates, order=1, mode="constant", cval=np.nan,
                                      prefilter=False)
        Image.fromarray(colorize(reprojected)).save(run_dir / image_name)
        manifest["frames"].append({
            "leadMinutes": i * interval,
            "validTime": utc_string(data.valid_time + np.timedelta64(i * interval, "m")),
            "image": f"runs/{run_id}/{image_name}",
        })
    # Publish only after every immutable image is complete; readers keep a consistent run.
    temporary = output / f"manifest_{run_id}.tmp"
    temporary.write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(output / "manifest.json")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="CF-converted WRF NetCDF snapshot")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "main" / "nowcast")
    parser.add_argument("--interval", type=int, default=10, help="Forecast spacing in minutes")
    parser.add_argument("--horizon", type=int, default=120, help="Forecast duration in minutes")
    parser.add_argument("--time-index", type=int, default=0)
    parser.add_argument("--wind-height", type=float, default=200, help="Exact wind height in metres")
    parser.add_argument("--wind-reference", choices=("earth", "grid"), required=True,
                        help="Explicit assumption: east/north or model-grid x/y components")
    parser.add_argument("--size", type=int, default=900, help="Web Mercator image width")
    args = parser.parse_args()
    result = generate(args.input, args.output, args.interval, args.horizon, args.time_index,
                      args.wind_height, args.wind_reference, args.size)
    print(f"Generated {len(result['frames'])} frames from {result['analysisTime']} in {args.output}")
    print("EXPERIMENTAL: WRF wind-driven extrapolation, not a radar nowcast or current-weather service.")


if __name__ == "__main__":
    main()
