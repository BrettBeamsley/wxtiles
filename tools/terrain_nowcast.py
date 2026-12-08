"""Experimental, bounded orographic adjustment of radar advection, not an NWP model."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import io
from pathlib import Path
import uuid

import numpy as np
from PIL import Image
from pysteps.extrapolation.semilagrangian import extrapolate
from scipy.ndimage import gaussian_filter, map_coordinates

if __package__:
    from .generate_nz_ensemble import CommonGrid, TileClient, ensemble_statistics, load_fields
else:
    from generate_nz_ensemble import CommonGrid, TileClient, ensemble_statistics, load_fields


DEM_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium"
DEM_ZOOM = 7
DEM_ATTRIBUTION = (
    "Mapzen Terrain Tiles; New Zealand terrain: Copyright 2011 Crown copyright (c) "
    "Land Information New Zealand and the New Zealand Government (All rights reserved), "
    "CC BY 3.0 NZ; global SRTM/GMTED2010: USGS; ETOPO1: NOAA."
)
DEM_LICENSE = "https://github.com/tilezen/joerd/blob/master/docs/attribution.md"
HUMIDITY = "air.humidity.at-2m"
TEMPERATURE = "air.temperature.at-2m"
PRESSURE = "air.pressure.at-sea-level"
CLOUD = "cloud.cover"
CAPE = "atmosphere.convective.potential.energy"
WIND_LEVELS = (10, 100)
WIND_WEIGHTS = (0.25, 0.75)
VARIABLES = tuple(
    f"wind.speed.{component}.at-{height}m"
    for height in WIND_LEVELS for component in ("eastward", "northward")
) + (HUMIDITY, TEMPERATURE, PRESSURE, CLOUD, CAPE)

# These are conservative experimental response scales, not fitted NZ coefficients.
UPLIFT_SCALE = 0.3
RESPONSE_MINUTES = 20
SPILLOVER_MINUTES = 5
MAX_FACTOR = 2.0
HUMIDITY_REFERENCE = 0.008
LCL_SCALE = 1000
CAPE_SCALE = 500
PARAMETERS = {
    "windHeightsMetresAGL": list(WIND_LEVELS),
    "windWeights": list(WIND_WEIGHTS),
    "upliftScaleMetresPerSecond": UPLIFT_SCALE,
    "responseMinutes": RESPONSE_MINUTES,
    "spilloverMinutes": SPILLOVER_MINUTES,
    "specificHumidityReferenceKgKg": HUMIDITY_REFERENCE,
    "liftingCondensationLevelScaleMetres": LCL_SCALE,
    "capeDampingScaleJkg": CAPE_SCALE,
    "minimumFactor": 1 / MAX_FACTOR,
    "maximumFactor": MAX_FACTOR,
}
DIAGNOSTIC_COLORS = ["#8c510a", "#bf812d", "#dfc27d", "#f6e8c3", "#d9d9d9",
                     "#c7eae5", "#80cdc1", "#35978f", "#01665e"]
UPLIFT_PALETTE = ([-100, -0.5, -0.2, -0.05, -0.005, 0.005, 0.05, 0.2, 0.5], DIAGNOSTIC_COLORS)
CHANGE_PALETTE = ([-50, -30, -15, -5, -0.5, 0.5, 5, 15, 30], DIAGNOSTIC_COLORS)


@dataclass
class Terrain:
    elevation: np.ndarray
    slope_east: np.ndarray
    slope_north: np.ndarray
    ground_scale: np.ndarray
    dx: float
    dy: float


def validate_metadata(meta: dict) -> None:
    expected = {
        HUMIDITY: ("relative_humidity_at_2m_above_ground_level", "percent"),
        TEMPERATURE: ("air_temperature_at_2m_above_ground_level", "K"),
        PRESSURE: ("air_pressure_at_sea_level", "Pa"),
        CLOUD: ("cloud_area_fraction", "percent"),
        CAPE: ("atmosphere_convective_available_potential_energy", "J.kg^{-1}"),
    }
    for height in WIND_LEVELS:
        for component in ("eastward", "northward"):
            expected[f"wind.speed.{component}.at-{height}m"] = (
                f"{component}_wind_at_{height}m_above_ground_level", "m.s^{-1}",
            )
    for name, (standard, units) in expected.items():
        field = meta["variablesMeta"].get(name, {})
        if field.get("standard_name") != standard or field.get("units") != units:
            raise ValueError(f"{name}: terrain adjustment requires verified {standard} in {units}")


def decode_dem(payload: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(payload)) as image:
        if image.format != "PNG" or image.size != (256, 256) or image.mode != "RGB":
            raise ValueError("Expected a 256x256 RGB Terrarium elevation PNG")
        rgb = np.asarray(image).astype(np.float64)
    elevation = rgb[..., 0] * 256 + rgb[..., 1] + rgb[..., 2] / 256 - 32768
    if np.any((elevation < -12000) | (elevation > 9000)):
        raise ValueError("DEM contains invalid elevations or voids")
    # Bathymetry must not generate spurious uplift over the ocean.
    return np.maximum(elevation, 0)


def terrain_geometry(elevation: np.ndarray, grid: CommonGrid) -> Terrain:
    if elevation.shape != (len(grid.y), len(grid.x)) or not np.isfinite(elevation).all():
        raise ValueError("DEM must be finite and aligned to the forecast grid")
    if len(grid.x) < 2 or len(grid.y) < 2 or np.any(np.diff(grid.x) <= 0) or np.any(np.diff(grid.y) <= 0):
        raise ValueError("Terrain grid coordinates must increase eastward and northward")
    dx, dy = float(grid.x[1] - grid.x[0]), float(grid.y[1] - grid.y[0])
    if not np.allclose(np.diff(grid.x), dx) or not np.allclose(np.diff(grid.y), dy):
        raise ValueError("Terrain requires a regular Web Mercator grid")
    # Mercator metres are not ground metres: dx_ground = dx_map * cos(latitude).
    scale = np.broadcast_to(1 / np.cosh(grid.y[:, None] / 6378137), elevation.shape)
    north, east = np.gradient(elevation, grid.y, grid.x)
    return Terrain(elevation, east / scale, north / scale, scale, dx, dy)


def load_terrain(client: TileClient, grid: CommonGrid, cache: Path) -> Terrain:
    if grid.zoom != 5:
        raise ValueError("Experimental DEM preparation currently requires the common zoom-5 grid")
    factor, pad = 2 ** (DEM_ZOOM - grid.zoom), 4
    height, width = len(grid.y) + 2 * pad, len(grid.x) + 2 * pad
    col, row = (grid.col - pad) * factor, (grid.row - pad) * factor
    mosaic = np.full((height * factor, width * factor), np.nan)
    tasks = [(x, y) for x in range(col // 256, (col + width * factor - 1) // 256 + 1)
             for y in range(row // 256, (row + height * factor - 1) // 256 + 1)]
    cache.mkdir(parents=True, exist_ok=True)

    def fetch(task: tuple[int, int]) -> tuple[int, int, np.ndarray]:
        x, y = task
        wrapped_x = x % (2 ** DEM_ZOOM)
        path = cache / f"terrarium_{DEM_ZOOM}_{wrapped_x}_{y}.png"
        payload = path.read_bytes() if path.exists() else client.read(
            f"{DEM_URL}/{DEM_ZOOM}/{wrapped_x}/{y}.png")
        tile = decode_dem(payload)
        if not path.exists():
            temporary = path.with_name(f"{path.stem}_{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_bytes(payload)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        return x, y, tile

    with ThreadPoolExecutor(max_workers=4) as pool:
        for x, y, tile in pool.map(fetch, tasks):
            x0, y0 = max(col, x * 256), max(row, y * 256)
            x1, y1 = min(col + width * factor, (x + 1) * 256), min(row + height * factor, (y + 1) * 256)
            mosaic[y0 - row:y1 - row, x0 - col:x1 - col] = tile[
                y0 - y * 256:y1 - y * 256, x0 - x * 256:x1 - x * 256]
    coarse = mosaic.reshape(height, factor, width, factor).mean(axis=(1, 3))[::-1]
    smooth = gaussian_filter(coarse, sigma=1, mode="nearest")[pad:-pad, pad:-pad]
    return terrain_geometry(smooth, grid)


def terrain_response(fields: dict[str, np.ndarray], terrain: Terrain) -> tuple[np.ndarray, np.ndarray]:
    """Return kinematic uplift (m/s) and a bounded equilibrium log-rain factor."""
    shape = terrain.elevation.shape
    if any(fields[name].shape != shape for name in VARIABLES):
        raise ValueError("Every terrain atmospheric field must match the DEM")
    limits = {HUMIDITY: (0, 100.01), TEMPERATURE: (180, 340), PRESSURE: (80000, 110000),
              CLOUD: (0, 100.01), CAPE: (-0.01, 20000)}
    for name in VARIABLES:
        low, high = limits.get(name, (-150, 150))
        finite = np.isfinite(fields[name])
        if np.any(finite & ((fields[name] < low) | (fields[name] > high))):
            raise ValueError(f"{name}: values outside supported physical range")
    valid = np.logical_and.reduce([np.isfinite(fields[name]) for name in VARIABLES])
    u = sum(weight * fields[f"wind.speed.eastward.at-{height}m"]
            for height, weight in zip(WIND_LEVELS, WIND_WEIGHTS))
    v = sum(weight * fields[f"wind.speed.northward.at-{height}m"]
            for height, weight in zip(WIND_LEVELS, WIND_WEIGHTS))
    uplift = u * terrain.slope_east + v * terrain.slope_north
    rh = np.clip(fields[HUMIDITY] / 100, 0.001, 1)
    temperature = fields[TEMPERATURE]
    celsius = temperature - 273.15
    saturation = 611.2 * np.exp(17.67 * celsius / (celsius + 243.5))
    vapour = rh * saturation
    surface_pressure = fields[PRESSURE] * np.exp(-9.80665 * terrain.elevation / (287.05 * temperature))
    specific_humidity = 0.622 * vapour / (surface_pressure - 0.378 * vapour)
    dewpoint_term = np.log(rh) + 17.67 * celsius / (243.5 + celsius)
    dewpoint = 243.5 * dewpoint_term / (17.67 - dewpoint_term)
    lcl = np.maximum(125 * (celsius - dewpoint), 0)
    moisture = np.clip(specific_humidity / HUMIDITY_REFERENCE, 0, 1)
    moisture *= np.exp(-lcl / LCL_SCALE)
    moisture *= np.clip(fields[CLOUD] / 100, 0, 1)
    convective_damping = 1 / (1 + np.maximum(fields[CAPE], 0) / CAPE_SCALE)
    response = 0.5 * np.log(MAX_FACTOR) * np.tanh(uplift / UPLIFT_SCALE) * moisture * convective_damping
    # A short upwind average represents delayed fallout/spillover, not a cloud microphysics solver.
    yy, xx = np.indices(shape, dtype=float)
    safe_u, safe_v = np.where(valid, u, 0), np.where(valid, v, 0)
    upstream = map_coordinates(np.where(valid, response, np.nan), [
        yy - safe_v * SPILLOVER_MINUTES * 60 / (terrain.dy * terrain.ground_scale),
        xx - safe_u * SPILLOVER_MINUTES * 60 / (terrain.dx * terrain.ground_scale),
    ], order=1, mode="constant", cval=np.nan, prefilter=False)
    return np.where(valid, uplift, np.nan), np.where(valid, (response + upstream) / 2, np.nan)


def adjust_radar(radar: np.ndarray, velocity: np.ndarray, responses: np.ndarray,
                 leads: np.ndarray, interval: int) -> tuple[np.ndarray, np.ndarray]:
    """Remove the transported initial terrain imprint before applying the new one."""
    if responses.shape != radar.shape or len(leads) != len(radar) or len(leads) < 2:
        raise ValueError("Terrain responses must match every radar forecast frame")
    if interval <= 0 or leads[0] != 0 or not np.array_equal(np.diff(leads), np.full(len(leads) - 1, interval)):
        raise ValueError("Terrain leads must start at zero and use the radar motion interval")
    transported = extrapolate(responses[0], velocity, len(leads) - 1,
                              outval=np.nan, allow_nonfinite_values=True)
    initial_imprint = np.concatenate((responses[:1], transported))
    relaxation = (1 - np.exp(-leads / RESPONSE_MINUTES))[:, None, None]
    log_change = np.clip(responses - initial_imprint, -np.log(MAX_FACTOR), np.log(MAX_FACTOR))
    factor = np.exp(relaxation * log_change)
    factor[0] = np.where(np.isfinite(radar[0]), 1, np.nan)
    factor[~np.isfinite(radar)] = np.nan
    adjusted = radar * factor
    adjusted[0] = radar[0]
    return adjusted, factor


def forecast(client: TileClient, datasets: tuple[str, ...], metas: list[dict], grid: CommonGrid,
             brackets: list[tuple[str, str, float]], radar: np.ndarray, velocity: np.ndarray,
             leads: np.ndarray, interval: int, cache: Path) -> tuple[dict[str, np.ndarray], dict]:
    for meta in metas:
        validate_metadata(meta)
    print("Preparing cached Mapzen/LINZ terrain", flush=True)
    terrain = load_terrain(client, grid, cache)
    needed = sorted({value for a, b, _ in brackets for value in (a, b)})
    members, factors, uplifts, provenance = [], [], [], []
    for dataset, meta in zip(datasets, metas):
        print(f"Loading experimental terrain guidance {dataset}: {len(needed)} times", flush=True)
        fields = {value: load_fields(client, dataset, meta["instance"], value, VARIABLES, grid)
                  for value in needed}
        responses, uplift_frames = [], []
        for a, b, fraction in brackets:
            interpolated = fields[a] if a == b else {
                name: (1 - fraction) * fields[a][name] + fraction * fields[b][name] for name in VARIABLES}
            uplift, response = terrain_response(interpolated, terrain)
            responses.append(response)
            uplift_frames.append(uplift)
        adjusted, factor = adjust_radar(radar, velocity, np.stack(responses), leads, interval)
        members.append(adjusted)
        factors.append(factor)
        uplifts.append(np.stack(uplift_frames))
        provenance.append({"dataset": dataset, "modelCycle": meta["instance"], "validTimes": needed})
    mean, spread = ensemble_statistics(np.stack(members))
    mean[0] = radar[0]
    spread[0] = np.where(np.isfinite(radar[0]), 0, np.nan)
    if any(not np.isfinite(frame).any() for frame in mean):
        raise ValueError("Experimental terrain product has a lead with no jointly valid radar/WRF/DEM coverage")
    return {
        "terrain_mean": mean,
        "terrain_spread": spread,
        "terrain_uplift": np.mean(uplifts, axis=0),
        "terrain_change": 100 * (np.mean(factors, axis=0) - 1),
    }, {
        "status": "available", "experimental": True,
        "method": "Radar advection times relaxed equilibrium terrain factor / advected initial factor",
        "wrfRole": "Atmospheric terrain forcing only; no WRF precipitation in terrain products",
        "windReference": "earth", "motionChanged": False,
        "parameters": PARAMETERS,
        "fields": {name: {key: metas[0]["variablesMeta"][name][key] for key in ("standard_name", "units")}
                   for name in VARIABLES},
        "members": provenance,
        "dem": {"source": "Mapzen Terrain Tiles (LINZ / USGS / NOAA)", "url": DEM_URL,
                "zoom": DEM_ZOOM, "attribution": DEM_ATTRIBUTION, "license": DEM_LICENSE,
                "processing": "Ocean elevations clamped to zero; 4x4 cell means; Gaussian sigma 1 forecast cell",
                "groundDistance": "Web Mercator distances corrected by cos(latitude)"},
        "limitations": [
            "Uncalibrated heuristic, not validated forecast skill or quantitative orographic rainfall",
            "Only 10 m / 100 m AGL winds and surface thermodynamics are available, not cloud-layer profiles",
            "Surface RH, approximate surface pressure and LCL do not determine cloud depth or stability",
            "CAPE dampens the correction in convection; it is not a stability-profile calculation",
            "Windward/lee response uses 5-minute delayed fallout; it is not resolved cloud microphysics or blocking",
            "Initial terrain imprint removal is approximate; radar motion itself can still contain growth/decay bias",
            "Dry radar remains dry; missing radar/WRF/DEM remains unknown; no new storm initiation",
            "Terrain-member spread is correlated forcing sensitivity, not calibrated confidence",
        ],
    }
