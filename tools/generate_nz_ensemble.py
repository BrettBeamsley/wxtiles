"""Generate a six-member NZ WRF / pySTEPS semi-ensemble from numerical WxTiles."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import json
import math
from pathlib import Path
import ssl
import struct
from urllib.parse import quote
from urllib.request import urlopen
import uuid
import warnings

import numpy as np
from PIL import Image
from pyproj import CRS, Transformer
import truststore

if __package__:
    from .generate_rain_nowcast import COLORS, LEVELS, WrfInput, colorize, predict, utc_string
else:
    from generate_rain_nowcast import COLORS, LEVELS, WrfInput, colorize, predict, utc_string


SERVER = "https://tiles.metoceanapi.com/data/"
DATASETS = tuple(f"wrf-{forcing}.nzl.national-{km}km"
                 for forcing in ("ecmwf", "gfs", "ukmo") for km in (4, 8))
RAIN = "precipitation.rate"
EAST = "wind.speed.eastward.at-100m"
NORTH = "wind.speed.northward.at-100m"
HALF_WORLD = math.pi * 6378137
MERCATOR = CRS.from_epsg(3857)


def parse_time(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Times must include UTC or an explicit timezone")
    return result.astimezone(timezone.utc)


class TileClient:
    def __init__(self) -> None:
        self.context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    def read(self, url: str) -> bytes:
        with urlopen(url, context=self.context, timeout=30) as response:
            return response.read()

    def instances(self, dataset: str) -> list[dict]:
        instances = json.loads(self.read(f"{SERVER}{dataset}/metafull.json"))
        if not isinstance(instances, list) or not instances:
            raise ValueError(f"{dataset}: no data instances available")
        return instances

    def metadata(self, dataset: str) -> dict:
        instances = self.instances(dataset)
        current = [item for item in instances
                   if parse_time(item["instance"]) <= datetime.now(timezone.utc)]
        if not current:
            raise ValueError(f"{dataset}: only future model cycles available")
        meta = max(current, key=lambda item: parse_time(item["instance"]))
        validate_metadata(meta)
        return meta

    def tile(self, dataset: str, cycle: str, valid: str, variable: str,
             zoom: int, x: int, y: int) -> np.ndarray:
        parts = (dataset, cycle, variable, valid, str(zoom), str(x % (2 ** zoom)), f"{y}.webp")
        url = SERVER + "/".join(quote(part, safe="") for part in parts)
        with urlopen(url, context=self.context, timeout=30) as response:
            reason = response.headers.get("x-reason")
            if response.status == 204 and reason in ("x-not-found", "y-not-found"):
                warnings.warn(f"Unknown tile coverage ({reason}): {url}", RuntimeWarning)
                return np.full((256, 256), np.nan)
            if response.status != 200:
                raise ValueError(f"Unexpected numerical tile response HTTP {response.status}: {url}")
            return decode_tile(response.read())


def validate_metadata(meta: dict) -> None:
    variables = meta["variablesMeta"]
    expected = ((EAST, "eastward_wind_at_100m_above_ground_level"),
                (NORTH, "northward_wind_at_100m_above_ground_level"))
    for name, standard in expected:
        if variables[name].get("standard_name") != standard:
            raise ValueError(f"{name}: cannot verify earth-relative component orientation")
        if variables[name].get("units") != "m.s^{-1}":
            raise ValueError(f"{name}: expected m.s^{{-1}} units")
    if variables[RAIN].get("units") not in ("mm.hr^{-1}", "mm/h"):
        raise ValueError("Expected precipitation rate in mm/h, not accumulation or reflectivity")
    if meta["maxZoom"] < 5:
        raise ValueError("Every member must support the common numerical tile zoom 5")


def decode_tile(payload: bytes) -> np.ndarray:
    """Decode WxTiles v1 RG uint16 data and B-channel little-endian float limits."""
    with Image.open(io.BytesIO(payload)) as image:
        if image.format not in ("WEBP", "PNG") or image.size != (258, 258):
            raise ValueError("Expected a 258x258 numerical PNG/WebP tile with one-pixel borders")
        rgba = np.asarray(image.convert("RGBA"))
    header = rgba.reshape(-1, 4)
    if header[8, 2] != 1:
        raise ValueError("Unsupported numerical WxTiles encoding version")
    minimum, maximum = struct.unpack("<ff", header[:8, 2].tobytes())
    if not np.isfinite([minimum, maximum]).all() or maximum < minimum:
        raise ValueError("Invalid numerical tile value limits")
    raw = rgba[1:-1, 1:-1, 0].astype(np.uint16) | (rgba[1:-1, 1:-1, 1].astype(np.uint16) << 8)
    # Raw zero is missing, not a physical zero; no rendered palette is decoded.
    return np.where(raw != 0, minimum + raw * ((maximum - minimum) / 65535), np.nan)


def common_time(metas: list[dict], requested: str | None, now: datetime) -> str:
    times = set(metas[0]["times"]).intersection(*(set(meta["times"]) for meta in metas[1:]))
    if requested is not None:
        if requested not in times:
            raise ValueError("Requested valid time is not present in every WRF member")
        return requested
    past = [value for value in times if parse_time(value) <= now]
    if not past:
        raise ValueError("No common valid time at or before now; will not mix or shift member times")
    return max(past, key=parse_time)


@dataclass
class CommonGrid:
    col: int
    row: int
    x: np.ndarray
    y: np.ndarray
    bounds: list[list[float]]
    zoom: int = 5


def common_grid(metas: list[dict]) -> CommonGrid:
    boxes = [meta["boundaries"]["boundariesnorm"] for meta in metas]
    west, east = max(box["west"] for box in boxes), min(box["east"] for box in boxes)
    south, north = max(box["south"] for box in boxes), min(box["north"] for box in boxes)
    if not (-180 <= west < east <= 360 and -85 < south < north < 85):
        raise ValueError("WRF domains have no supported common geographical coverage")
    to_map = Transformer.from_crs("EPSG:4326", MERCATOR, always_xy=True, force_over=True)
    left, bottom = to_map.transform(west, south)
    right, top = to_map.transform(east, north)
    resolution = 2 * HALF_WORLD / (256 * 2 ** 5)
    col, end_col = math.ceil((left + HALF_WORLD) / resolution), math.floor((right + HALF_WORLD) / resolution)
    row, end_row = math.ceil((HALF_WORLD - top) / resolution), math.floor((HALF_WORLD - bottom) / resolution)
    if end_col - col < 2 or end_row - row < 2:
        raise ValueError("Insufficient common grid coverage")
    x = (np.arange(col, end_col) + 0.5) * resolution - HALF_WORLD
    y = (HALF_WORLD - (np.arange(row, end_row) + 0.5) * resolution)[::-1]
    to_geo = Transformer.from_crs(MERCATOR, "EPSG:4326", always_xy=True, force_over=True)
    lon1, lat1 = to_geo.transform(x[0] - resolution / 2, y[0] - resolution / 2)
    lon2, lat2 = to_geo.transform(x[-1] + resolution / 2, y[-1] + resolution / 2)
    return CommonGrid(col, row, x, y, [[lat1, lon1], [lat2, lon2]])


def load_fields(client: TileClient, dataset: str, cycle: str, valid: str,
                variables: tuple[str, ...], grid: CommonGrid) -> dict[str, np.ndarray]:
    height, width = len(grid.y), len(grid.x)
    tile_x = range(grid.col // 256, (grid.col + width - 1) // 256 + 1)
    tile_y = range(grid.row // 256, (grid.row + height - 1) // 256 + 1)
    tasks = [(variable, x, y) for variable in variables for x in tile_x for y in tile_y]
    arrays = {variable: np.full((height, width), np.nan) for variable in variables}

    def fetch(task: tuple[str, int, int]) -> tuple[str, int, int, np.ndarray]:
        variable, x, y = task
        return variable, x, y, client.tile(dataset, cycle, valid, variable, grid.zoom, x, y)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for variable, x, y, tile in pool.map(fetch, tasks):
            x0, y0 = max(grid.col, x * 256), max(grid.row, y * 256)
            x1, y1 = min(grid.col + width, (x + 1) * 256), min(grid.row + height, (y + 1) * 256)
            arrays[variable][y0 - grid.row:y1 - grid.row, x0 - grid.col:x1 - grid.col] = (
                tile[y0 - y * 256:y1 - y * 256, x0 - x * 256:x1 - x * 256])
    return {name: field[::-1].copy() for name, field in arrays.items()}


def load_member(client: TileClient, dataset: str, meta: dict, valid: str,
                grid: CommonGrid) -> tuple[WrfInput, dict]:
    arrays = load_fields(client, dataset, meta["instance"], valid, (RAIN, EAST, NORTH), grid)
    rain, u, v = (arrays[name] for name in (RAIN, EAST, NORTH))
    valid_mask = np.isfinite(rain) & (rain >= 0) & np.isfinite(u) & np.isfinite(v)
    if not valid_mask.any():
        raise ValueError(f"{dataset}: no cells with valid rain and both wind components")
    # Missing wind cells are excluded from rain coverage, not interpreted as calm/dry forecasts.
    rain[~valid_mask] = np.nan
    u[~valid_mask], v[~valid_mask] = 0, 0
    data = WrfInput(rain, u, v, grid.x, grid.y, MERCATOR,
                    np.datetime64(parse_time(valid).replace(tzinfo=None), "ns"), 100, "earth",
                    f"{EAST} / {NORTH} standard_name metadata")
    forcing = dataset.split(".")[0].removeprefix("wrf-")
    km = int(dataset.rsplit("-", 1)[1].removesuffix("km"))
    provenance = {
        "id": f"{forcing}{km}km",
        "label": f"WRF {forcing.upper()} {km} km",
        "dataset": dataset,
        "modelCycle": meta["instance"],
        "validTime": valid,
        "nominalResolutionKm": km,
        "weight": 1 / len(DATASETS),
        "windHeightMetres": 100,
        "windReference": "earth",
        "windReferenceEvidence": data.wind_reference_evidence,
        "validInputCells": int(valid_mask.sum()),
        "maskedInputCells": int((~valid_mask).sum()),
    }
    return data, provenance


def ensemble_statistics(members: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if members.ndim != 4 or members.shape[0] < 2:
        raise ValueError("Semi-ensemble requires at least two members with (time, y, x) forecasts")
    # Ordinary mean/std propagate missing data, requiring every member at each pixel.
    return np.mean(members, axis=0), np.std(members, axis=0, ddof=0)


SPREAD_LEVELS = [0, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5]
SPREAD_COLORS = ["#d9d9d9", "#c5e8ff", "#91cfff", "#369cf0", "#2066d6",
                 "#29b567", "#e4d635", "#f49b27", "#e44735"]


def write_product(directory: Path, run_id: str, key: str, label: str, description: str,
                  frames: np.ndarray, origin: np.datetime64, interval: int, *,
                  units: str = "mm/h", palette: tuple[list[float], list[str]] | None = None) -> dict:
    levels, colors = palette if palette is not None else (
        (SPREAD_LEVELS, SPREAD_COLORS) if key == "spread" else (LEVELS, COLORS))
    product = {"id": key, "label": label, "description": description, "units": units,
               "levels": levels, "colors": colors, "frames": []}
    for i, frame in enumerate(frames):
        image_name = f"{key}_{i * interval:03d}.png"
        Image.fromarray(colorize(frame[::-1], levels, colors)).save(directory / image_name)
        product["frames"].append({
            "leadMinutes": i * interval,
            "validTime": utc_string(origin + np.timedelta64(i * interval, "m")),
            "image": f"runs/{run_id}/{image_name}",
            "validPixels": int(np.isfinite(frame).sum()),
        })
    return product


def publish_manifest(output: Path, manifest: dict, run_id: str) -> None:
    temporary = output / f"manifest_{run_id}.tmp"
    temporary.write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(output / "manifest.json")


def generate(output: Path, requested: str | None = None, interval: int = 10, horizon: int = 120) -> dict:
    if interval <= 0 or horizon <= 0 or horizon % interval:
        raise ValueError("Horizon must be a positive multiple of the positive interval")
    client = TileClient()
    with ThreadPoolExecutor(max_workers=3) as pool:
        metas = list(pool.map(client.metadata, DATASETS))
    valid = common_time(metas, requested, datetime.now(timezone.utc))
    grid = common_grid(metas)
    members, provenance = [], []
    for dataset, meta in zip(DATASETS, metas):
        print(f"Loading {dataset} cycle={meta['instance']} valid={valid}", flush=True)
        data, member = load_member(client, dataset, meta, valid, grid)
        frames = predict(data, interval, horizon, "earth").astype(np.float32)
        frames[:, ~np.isfinite(data.rain)] = np.nan
        members.append(frames)
        provenance.append(member)
    stack = np.stack(members)
    mean, spread = ensemble_statistics(stack)
    if not np.isfinite(mean[0]).any():
        raise ValueError("No jointly valid ensemble input pixels")
    products = [
        ("mean", "Semi-ensemble mean", "Equal-weight mean of all six correlated WRF members", mean),
        ("spread", "Inter-member spread", "Population standard deviation, not forecast error or probability", spread),
    ]
    products.extend((member["id"], member["label"], f"Model cycle {member['modelCycle']}", frames)
                    for member, frames in zip(provenance, members))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    directory = output / "runs" / run_id
    directory.mkdir(parents=True)
    manifest = {
        "schemaVersion": 2,
        "product": "wrf-pysteps-semi-ensemble",
        "analysisTime": valid,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "motion": "100 m eastward/northward winds verified from feed metadata; advected toward the wind",
        "method": "Independent pySTEPS semi-Lagrangian advection per WRF member; fixed winds",
        "members": provenance,
        "bounds": grid.bounds,
        "grid": {"crs": "EPSG:3857", "tileZoom": grid.zoom, "shape": [len(grid.y), len(grid.x)],
                 "northUp": True},
        "intervalMinutes": interval,
        "horizonMinutes": horizon,
        "limitations": [
            "Correlated resolution/forcing members, not a calibrated or independent ensemble",
            "Low-level wind is a storm-motion proxy; no initiation, growth or decay",
            "Model fields, not radar observations; model cycles may differ but valid times are identical",
            "Statistics require all six members at each pixel; missing coverage remains transparent",
            "WxTiles numerical uint16 fields are quantized and already regridded by the provider",
        ],
        "products": [],
    }
    origin = np.datetime64(parse_time(valid).replace(tzinfo=None), "ns")
    for key, label, description, frames in products:
        manifest["products"].append(write_product(directory, run_id, key, label, description,
                                                   frames, origin, interval))
    publish_manifest(output, manifest, run_id)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "main" / "nowcast")
    parser.add_argument("--valid-time", help="Exact common UTC valid time; default latest shared time <= now")
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--horizon", type=int, default=120)
    args = parser.parse_args()
    manifest = generate(args.output, args.valid_time, args.interval, args.horizon)
    print(f"Published {len(manifest['members'])} members, {len(manifest['products'])} products; "
          f"input valid time {manifest['analysisTime']}. Not calibrated forecast probabilities.")


if __name__ == "__main__":
    main()
