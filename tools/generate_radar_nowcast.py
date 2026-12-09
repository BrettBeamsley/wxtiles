"""Publish a radar-led pySTEPS nowcast with explicitly limited later WRF guidance."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import URLError
import uuid
import warnings

import numpy as np
from PIL import Image
from pysteps.extrapolation.semilagrangian import extrapolate
from pysteps.motion.lucaskanade import dense_lucaskanade
from pysteps.utils.interpolate import idwinterp2d

if __package__:
    from . import terrain_nowcast
    from .generate_nz_ensemble import (
        DATASETS, RAIN, TileClient, common_grid, ensemble_statistics, load_fields,
        parse_time, publish_manifest, SPREAD_COLORS, SPREAD_LEVELS, write_product,
    )
else:
    import terrain_nowcast
    from generate_nz_ensemble import (
        DATASETS, RAIN, TileClient, common_grid, ensemble_statistics, load_fields,
        parse_time, publish_manifest, SPREAD_COLORS, SPREAD_LEVELS, write_product,
    )


RADAR = "obs-radar.rain.nzl.national"
REFLECTIVITY = "reflectivity"
FRESHNESS_MINUTES = 20


def write_alert_image(frame: np.ndarray, path: Path) -> None:
    """Encode unknown, dry and >=0.1 mm/h pixels as 0, 128 and 255."""
    values = np.where(np.isfinite(frame), np.where(frame >= 0.1, 255, 128), 0)
    Image.fromarray(values[::-1].astype(np.uint8)).save(path)


def select_scans(instances: list[dict], now: datetime) -> list[dict]:
    available = sorted((meta for meta in instances if parse_time(meta["instance"]) <= now),
                       key=lambda meta: parse_time(meta["instance"]))
    if len(available) < 3:
        raise ValueError("At least three recent numerical radar scans are required")
    scans = available[-3:]
    age = (now - parse_time(scans[-1]["instance"])).total_seconds() / 60
    if age > FRESHNESS_MINUTES:
        raise ValueError(f"Latest radar is {age:.1f} minutes old; refusing a stale radar-led publication")
    for meta in scans:
        if (meta["variablesMeta"][REFLECTIVITY].get("units", "").lower() != "dbz" or
                not meta.get("instanced") or meta["maxZoom"] < 5):
            raise ValueError("Expected instanced numerical radar reflectivity in dBZ at zoom >= 5")
    minutes = [parse_time(meta["instance"]) for meta in scans]
    if any(not 0 < (b - a).total_seconds() / 60 <= 15 for a, b in zip(minutes, minutes[1:])):
        raise ValueError("Radar scan gaps must be positive and no longer than 15 minutes")
    return scans


def reflectivity_to_rain(dbz: np.ndarray) -> np.ndarray:
    rate = (np.power(10.0, dbz / 10) / 200) ** (1 / 1.6)
    if np.isinf(rate).any():
        raise ValueError("Reflectivity conversion produced an invalid rain rate")
    return np.where(np.isfinite(dbz), np.where(rate >= 0.1, rate, 0), np.nan)


def radar_motion(rates: np.ndarray, times: list[datetime], interval: int) -> tuple[np.ndarray, dict]:
    if rates.ndim != 3 or len(times) != rates.shape[0] or len(times) < 3:
        raise ValueError("Motion requires at least three timestamped radar fields")
    xy_points, velocities, counts, elapsed = [], [], [], []
    for i in range(len(times) - 1):
        minutes = (times[i + 1] - times[i]).total_seconds() / 60
        if not 0 < minutes <= 15:
            raise ValueError("Motion pair has invalid radar scan timing")
        pair = rates[i:i + 2]
        log_rate = np.where(pair >= 0.1, 10 * np.log10(np.maximum(pair, 0.1)), -15)
        images = np.ma.masked_array(log_rate, mask=~np.isfinite(pair))
        xy, uv = dense_lucaskanade(images, dense=False, size_opening=0, decl_scale=10)
        counts.append(len(xy))
        elapsed.append(minutes)
        if len(xy):
            xy_points.append(xy)
            # Optical flow is displacement per scan pair, not m/s or pixels per ten minutes.
            velocities.append(uv * interval / minutes)
    if not velocities:
        if np.any(rates[-1] >= 0.1):
            raise ValueError("Radar is wet but optical flow found no trackable motion; no WRF-wind fallback")
        velocity = np.zeros((2, *rates.shape[1:]))
        method = "Dry radar field; zero-motion persistence"
    else:
        velocity = idwinterp2d(np.concatenate(xy_points), np.concatenate(velocities),
                              np.arange(rates.shape[2]), np.arange(rates.shape[1]))
        method = "pySTEPS Lucas-Kanade optical flow from radar scan pairs"
    if not np.isfinite(velocity).all():
        raise ValueError("Radar-derived motion is nonfinite")
    return velocity, {"method": method, "pairMinutes": elapsed, "trackedVectorsPerPair": counts,
                      "units": f"grid pixels per {interval} minutes", "wrfWindUsed": False}


def radar_forecast(rates: np.ndarray, times: list[datetime], interval: int,
                   horizon: int) -> tuple[np.ndarray, dict, np.ndarray]:
    if interval <= 0 or horizon <= 0 or horizon % interval:
        raise ValueError("Horizon must be a positive multiple of the positive interval")
    if not np.isfinite(rates[-1]).any():
        raise ValueError("Latest radar scan has no valid rain-rate pixels")
    velocity, evidence = radar_motion(rates, times, interval)
    future = extrapolate(rates[-1], velocity, horizon // interval,
                         outval=np.nan, allow_nonfinite_values=True)
    return np.concatenate((rates[-1][None], future)), evidence, velocity


def model_brackets(metas: list[dict], targets: list[datetime]) -> list[tuple[str, str, float]]:
    common = set(metas[0]["times"]).intersection(*(set(meta["times"]) for meta in metas[1:]))
    ordered = sorted(common, key=parse_time)
    brackets = []
    for target in targets:
        before = [value for value in ordered if parse_time(value) <= target]
        after = [value for value in ordered if parse_time(value) >= target]
        if not before or not after:
            raise ValueError("WRF fields do not bracket every radar forecast time; will not shift/clamp times")
        a, b = before[-1], after[0]
        fraction = 0 if a == b else (target - parse_time(a)).total_seconds() / (parse_time(b) - parse_time(a)).total_seconds()
        brackets.append((a, b, fraction))
    return brackets


def model_weights(leads: np.ndarray) -> np.ndarray:
    return np.clip((leads - 60) / 120, 0, 0.5)


def blend_members(radar: np.ndarray, models: np.ndarray, leads: np.ndarray) -> np.ndarray:
    if models.ndim != 4 or models.shape[1:] != radar.shape or len(leads) != len(radar):
        raise ValueError("Radar and WRF members must have matching forecast times and grid shapes")
    weights = model_weights(leads)
    result = np.empty_like(models)
    for i, weight in enumerate(weights):
        if weight == 0:
            # Do not let missing model values affect the radar-only first hour (0 * NaN).
            result[:, i] = radar[i]
        else:
            result[:, i] = (1 - weight) * radar[i] + weight * models[:, i]
    return result


def generate(output: Path, interval: int = 10, horizon: int = 120, *, terrain: bool = False) -> dict:
    if interval <= 0 or horizon <= 0 or horizon % interval:
        raise ValueError("Horizon must be a positive multiple of the positive interval")
    client = TileClient()
    scans = select_scans(client.instances(RADAR), datetime.now(timezone.utc))
    with ThreadPoolExecutor(max_workers=3) as pool:
        metas = list(pool.map(client.metadata, DATASETS))
    grid = common_grid([*metas, scans[-1]])
    times = [parse_time(meta["instance"]) for meta in scans]
    fields = []
    for scan in scans:
        stamp = scan["instance"]
        print(f"Loading observed radar {stamp}", flush=True)
        dbz = load_fields(client, RADAR, stamp, stamp, (REFLECTIVITY,), grid)[REFLECTIVITY]
        fields.append(reflectivity_to_rain(dbz))
    radar, motion, velocity = radar_forecast(np.stack(fields), times, interval, horizon)
    leads = np.arange(0, horizon + 1, interval)
    targets = [times[-1] + timedelta(minutes=int(lead)) for lead in leads]
    brackets = model_brackets(metas, targets)
    needed = sorted({value for a, b, _ in brackets for value in (a, b)}, key=parse_time)
    members, provenance = [], []
    for dataset, meta in zip(DATASETS, metas):
        print(f"Loading WRF precipitation guidance {dataset}: {len(needed)} times", flush=True)
        model_fields = {value: load_fields(client, dataset, meta["instance"], value, (RAIN,), grid)[RAIN]
                        for value in needed}
        if any(np.any(np.isfinite(field) & (field < 0)) for field in model_fields.values()):
            raise ValueError(f"{dataset}: negative model precipitation rates")
        frames = np.stack([model_fields[a] if a == b else
                           (1 - fraction) * model_fields[a] + fraction * model_fields[b]
                           for a, b, fraction in brackets])
        members.append(frames)
        forcing = dataset.split(".")[0].removeprefix("wrf-")
        km = int(dataset.rsplit("-", 1)[1].removesuffix("km"))
        provenance.append({"id": f"{forcing}{km}km", "label": f"WRF {forcing.upper()} {km} km",
                           "dataset": dataset, "modelCycle": meta["instance"], "validTimes": needed,
                           "nominalResolutionKm": km, "weight": 1 / len(DATASETS), "windUsed": False})
    models = np.stack(members)
    blended = blend_members(radar, models, leads)
    mean, spread = ensemble_statistics(blended)
    pure_radar = leads <= 60
    mean[pure_radar] = radar[pure_radar]
    spread[pure_radar] = np.where(np.isfinite(radar[pure_radar]), 0, np.nan)
    wrf_mean, _ = ensemble_statistics(models)
    products = [
        ("radar_mean", "Radar-led blend mean", "Radar only to +60 min, then WRF reaches 50% at +120 min", mean, "blend"),
        ("radar_only", "Radar-only extrapolation", "Latest radar rain estimate advected using radar-derived motion", radar, "radar"),
        ("spread", "Blended-member spread", "Model disagreement only; zero in first hour by construction, not confidence", spread, "spread"),
        ("wrf_mean", "WRF-only comparison", "Time-interpolated six-member WRF precipitation; no radar influence", wrf_mean, "model"),
    ]
    products.extend((member["id"], f"Radar + {member['label']}", f"Model cycle {member['modelCycle']}",
                     frames, "blend") for member, frames in zip(provenance, blended))
    terrain_info = {"status": "disabled"}
    if terrain:
        try:
            terrain_fields, terrain_info = terrain_nowcast.forecast(
                client, DATASETS, metas, grid, brackets, radar, velocity, leads, interval,
                Path(__file__).resolve().parents[1] / ".cache" / "nowcast-dem")
        except (URLError, OSError, ValueError) as error:
            warnings.warn(f"Experimental terrain products unavailable: {error}", RuntimeWarning)
            terrain_info = {"status": "unavailable", "error": str(error)}
        else:
            products.extend([
                ("terrain_mean", "Terrain-adjusted radar (experimental)",
                 "Radar motion retained; moisture-aware 10/100 m WRF terrain response, bounded 0.5x-2x",
                 terrain_fields["terrain_mean"], "terrain"),
                ("terrain_spread", "Terrain-member spread (experimental)",
                 "Sensitivity to six correlated atmospheric members; not calibrated uncertainty",
                 terrain_fields["terrain_spread"], "terrain-spread"),
                ("terrain_uplift", "Terrain upslope forcing (experimental)",
                 "Mean 10/100 m weighted wind dot terrain gradient; positive upslope, negative downslope",
                 terrain_fields["terrain_uplift"], "terrain-uplift"),
                ("terrain_change", "Terrain enhancement / shadow (experimental)",
                 "Relative correction to radar-only advection; positive wetter, negative drier; dry pixels stay dry",
                 terrain_fields["terrain_change"], "terrain-factor"),
            ])
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    directory = output / "runs" / run_id
    directory.mkdir(parents=True)
    manifest = {
        "schemaVersion": 3, "product": "radar-wrf-pysteps-blend",
        "analysisTime": scans[-1]["instance"], "generatedAt": datetime.now(timezone.utc).isoformat(),
        "motion": motion["method"] + "; no WRF winds used",
        "radar": {"dataset": RADAR, "scanTimes": [meta["instance"] for meta in scans],
                  "conversion": "Estimated rain rate: Z = 200 R^1.6; not calibrated radar rainfall",
                  "zrA": 200, "zrB": 1.6, "freshnessLimitMinutes": FRESHNESS_MINUTES,
                  "motion": motion},
        "blend": {"radarOnlyThroughMinutes": 60, "halfModelAtMinutes": 120,
                  "maximumModelWeight": 0.5, "noModelFillOutsideRadar": True},
        "members": provenance, "bounds": grid.bounds,
        "terrain": terrain_info,
        "grid": {"crs": "EPSG:3857", "tileZoom": grid.zoom, "shape": [len(grid.y), len(grid.x)], "northUp": True},
        "intervalMinutes": interval, "horizonMinutes": horizon,
        "limitations": [
            "Radar rain rates estimated from reflectivity using assumed Z-R; not calibrated observations",
            "Radar advection predicts no storm initiation, growth or decay",
            "Radar coverage gaps and advection outside radar coverage remain unknown; no model-only fill",
            "WRF guidance uses actual forecast rain-rate fields interpolated to radar valid times",
            "Correlated WRF spread is not calibrated uncertainty; it is zero early by construction",
            "Scheduled static generation may be delayed or fail; not a warning-quality service",
        ],
        "products": [],
    }
    origin = np.datetime64(times[-1].replace(tzinfo=None), "ns")
    weights = model_weights(leads)
    for key, label, description, frames, source in products:
        units, palette = "mm/h", None
        if source == "terrain-uplift":
            units, palette = "m/s", terrain_nowcast.UPLIFT_PALETTE
        elif source == "terrain-factor":
            units, palette = "%", terrain_nowcast.CHANGE_PALETTE
        elif source == "terrain-spread":
            palette = (SPREAD_LEVELS, SPREAD_COLORS)
        product = write_product(directory, run_id, key, label, description, frames, origin, interval,
                                units=units, palette=palette)
        product["source"] = source
        for i, frame in enumerate(product["frames"]):
            if key == "radar_mean" and leads[i] <= 60:
                name = f"alert_{int(leads[i]):03d}.png"
                write_alert_image(frames[i], directory / name)
                frame["alertImage"] = f"runs/{run_id}/{name}"
            if source == "spread" or source.startswith("terrain"):
                frame["modelWeight"] = None
                frame["radarWeight"] = None
            else:
                weight = 1.0 if source == "model" else 0.0 if source == "radar" else float(weights[i])
                frame["modelWeight"], frame["radarWeight"] = weight, 1 - weight
        manifest["products"].append(product)
    # Long downloads must not publish a nowcast that has become stale in the meantime.
    select_scans(scans, datetime.now(timezone.utc))
    publish_manifest(output, manifest, run_id)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "main" / "nowcast")
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--horizon", type=int, default=120)
    parser.add_argument("--terrain", action="store_true", help="Include experimental DEM/WRF terrain adjustment")
    args = parser.parse_args()
    manifest = generate(args.output, args.interval, args.horizon, terrain=args.terrain)
    print(f"Published radar-led forecast from {manifest['analysisTime']}; "
          "100% radar through +60 min; maximum 50% WRF at +120 min.")


if __name__ == "__main__":
    main()
