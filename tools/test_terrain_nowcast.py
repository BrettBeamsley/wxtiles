from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from pysteps.extrapolation.semilagrangian import extrapolate

from tools.generate_nz_ensemble import CommonGrid, DATASETS, HALF_WORLD, TileClient, parse_time, write_product
from tools.generate_radar_nowcast import RADAR, generate
from tools.terrain_nowcast import (
    CAPE, CHANGE_PALETTE, CLOUD, HUMIDITY, PRESSURE, TEMPERATURE, VARIABLES,
    adjust_radar, decode_dem, forecast, load_terrain, terrain_geometry, terrain_response, validate_metadata,
)


def grid_at(col: int = 7900, row: int = 5000, width: int = 41, height: int = 41) -> CommonGrid:
    spacing = 2 * HALF_WORLD / (256 * 32)
    return CommonGrid(col, row, (col + np.arange(width) + 0.5) * spacing - HALF_WORLD,
                      HALF_WORLD - (row + np.arange(height)[::-1] + 0.5) * spacing,
                      [[-45, 170], [-40, 175]])


def atmosphere(shape: tuple[int, int], u: float = 10, v: float = 0) -> dict[str, np.ndarray]:
    values = {HUMIDITY: 100, TEMPERATURE: 288, PRESSURE: 101000, CLOUD: 100, CAPE: 0}
    for level in (10, 100):
        values[f"wind.speed.eastward.at-{level}m"] = u
        values[f"wind.speed.northward.at-{level}m"] = v
    return {name: np.full(shape, value, dtype=float) for name, value in values.items()}


def variable_metadata() -> dict:
    fields = {
        HUMIDITY: ("relative_humidity_at_2m_above_ground_level", "percent"),
        TEMPERATURE: ("air_temperature_at_2m_above_ground_level", "K"),
        PRESSURE: ("air_pressure_at_sea_level", "Pa"),
        CLOUD: ("cloud_area_fraction", "percent"),
        CAPE: ("atmosphere_convective_available_potential_energy", "J.kg^{-1}"),
    }
    for level in (10, 100):
        for component in ("eastward", "northward"):
            fields[f"wind.speed.{component}.at-{level}m"] = (
                f"{component}_wind_at_{level}m_above_ground_level", "m.s^{-1}")
    return {name: {"standard_name": standard, "units": units} for name, (standard, units) in fields.items()}


def encode_dem(height: np.ndarray) -> bytes:
    shifted = height + 32768
    rgb = np.stack((np.floor(shifted / 256), np.floor(shifted % 256),
                    np.floor((shifted % 1) * 256)), axis=-1).astype(np.uint8)
    with io.BytesIO() as output:
        Image.fromarray(rgb).save(output, format="PNG")
        return output.getvalue()


class TerrainNowcastTests(unittest.TestCase):
    def test_dem_decode_retains_fractional_land_but_removes_bathymetric_slopes(self):
        elevation = np.full((256, 256), 2523.265625)
        elevation[0, 0] = -3500
        decoded = decode_dem(encode_dem(elevation))
        self.assertEqual(decoded[0, 0], 0)
        self.assertEqual(decoded[1, 1], 2523.265625)
        with self.assertRaisesRegex(ValueError, "voids"):
            decode_dem(encode_dem(np.full((256, 256), -32768)))

    def test_dem_loader_wraps_dateline_flips_north_and_reuses_validated_cache(self):
        requests = []

        class FakeDemClient:
            def read(self, url):
                requests.append(url)
                tile_y = int(url.rsplit("/", 1)[1].removesuffix(".png"))
                height = 1000 - (tile_y * 256 + np.arange(256)[:, None]) / 100
                return encode_dem(np.broadcast_to(height, (256, 256)))

        grid = grid_at(col=8190, width=8, height=8)
        with tempfile.TemporaryDirectory() as directory:
            first = load_terrain(FakeDemClient(), grid, Path(directory))
            count = len(requests)
            second = load_terrain(FakeDemClient(), grid, Path(directory))
        self.assertEqual(len(requests), count)
        self.assertTrue(any("/7/0/" in url for url in requests))
        self.assertTrue(any("/7/127/" in url for url in requests))
        self.assertGreater(first.elevation[-1, 4], first.elevation[0, 4])
        self.assertGreater(first.slope_north[4, 4], 0)
        np.testing.assert_array_equal(first.elevation, second.elevation)

    def test_earth_relative_winds_at_both_heights_and_ground_distance_set_uplift(self):
        grid = grid_at()
        yy, xx = np.meshgrid(grid.y, grid.x, indexing="ij")
        height = 2000 + 0.01 * (xx - xx.mean()) + 0.005 * (yy - yy.mean())
        terrain = terrain_geometry(height, grid)
        fields = atmosphere(height.shape, u=10, v=4)
        fields["wind.speed.eastward.at-10m"][:] = 2
        fields["wind.speed.northward.at-10m"][:] = 0
        uplift, _ = terrain_response(fields, terrain)
        latitude = np.arctan(np.sinh(grid.y / 6378137))
        expected = (8 * 0.01 + 3 * 0.005) / np.cos(latitude)
        np.testing.assert_allclose(uplift[:, 20], expected, rtol=1e-10)
        for name in VARIABLES:
            if "wind." in name:
                fields[name] *= -1
        reversed_uplift, _ = terrain_response(fields, terrain)
        np.testing.assert_allclose(reversed_uplift, -uplift)

    def test_humidity_temperature_cloud_and_cape_gate_response_not_kinematic_uplift(self):
        grid = grid_at()
        height = np.broadcast_to(np.linspace(200, 2000, len(grid.x)), (len(grid.y), len(grid.x))).copy()
        terrain = terrain_geometry(height, grid)
        fields = atmosphere(height.shape)
        uplift, humid = terrain_response(fields, terrain)
        humid_value = humid[20, 20]
        self.assertGreater(humid_value, 0)
        for name, value in ((HUMIDITY, 30), (TEMPERATURE, 270), (CLOUD, 0), (CAPE, 5000)):
            changed = {key: field.copy() for key, field in fields.items()}
            changed[name][:] = value
            new_uplift, response = terrain_response(changed, terrain)
            np.testing.assert_array_equal(new_uplift, uplift)
            self.assertLess(response[20, 20], humid_value)
        calm = atmosphere(height.shape, u=0, v=0)
        calm_uplift, calm_response = terrain_response(calm, terrain)
        np.testing.assert_allclose(calm_uplift, 0)
        np.testing.assert_allclose(calm_response, 0)

    def test_missing_and_invalid_atmospheric_inputs_are_not_silently_substituted(self):
        grid = grid_at()
        terrain = terrain_geometry(np.zeros((41, 41)), grid)
        fields = atmosphere((41, 41))
        fields[HUMIDITY][20, 20] = np.nan
        uplift, response = terrain_response(fields, terrain)
        self.assertTrue(np.isnan(uplift[20, 20]))
        self.assertTrue(np.isnan(response[20, 20]))
        fields[HUMIDITY][20, 20] = 140
        with self.assertRaisesRegex(ValueError, "physical range"):
            terrain_response(fields, terrain)
        metadata = {"variablesMeta": variable_metadata()}
        validate_metadata(metadata)
        metadata["variablesMeta"]["wind.speed.northward.at-10m"]["standard_name"] = "grid_northward_wind"
        with self.assertRaisesRegex(ValueError, "verified"):
            validate_metadata(metadata)

    def test_terrain_imprint_stays_geographically_anchored_instead_of_double_counting(self):
        shape = (40, 80)
        response = np.broadcast_to(0.3 * np.sin(np.linspace(0, 3 * np.pi, shape[1])), shape).copy()
        initial = 2 * np.exp(response)
        velocity = np.zeros((2, *shape))
        velocity[0] = 1
        radar = np.concatenate((initial[None], extrapolate(initial, velocity, 12)))
        responses = np.broadcast_to(response, radar.shape)
        adjusted, factor = adjust_radar(radar, velocity, responses, np.arange(0, 121, 10), 10)
        np.testing.assert_array_equal(adjusted[0], initial)
        np.testing.assert_allclose(adjusted[-1, :, 15:], initial[:, 15:], rtol=0.002)
        self.assertGreater(np.nanmax(factor[-1]), 1.01)
        self.assertLess(np.nanmin(factor[-1]), 0.99)
        stationary = np.zeros_like(velocity)
        radar = np.broadcast_to(initial, radar.shape)
        unchanged, factors = adjust_radar(radar, stationary, responses, np.arange(0, 121, 10), 10)
        np.testing.assert_allclose(unchanged, radar)
        np.testing.assert_allclose(factors, 1)

    def test_correction_is_bounded_noncompounding_and_preserves_dry_and_unknown(self):
        radar = np.full((13, 8, 8), 3.0)
        radar[:, 2, 2] = 0
        radar[:, 4, 4] = np.nan
        responses = np.full_like(radar, 100)
        responses[0] = -100
        responses[:, :, :4] *= -1
        responses[:, 5, 5] = np.nan
        adjusted, factors = adjust_radar(radar, np.zeros((2, 8, 8)), responses, np.arange(0, 121, 10), 10)
        self.assertGreaterEqual(np.nanmin(factors), 0.5)
        self.assertLessEqual(np.nanmax(factors), 2)
        self.assertGreater(factors[-1, 1, 6], 1.99)
        self.assertLess(factors[-1, 1, 1], 0.51)
        np.testing.assert_array_equal(adjusted[0], radar[0])
        np.testing.assert_allclose(adjusted[:, 2, 2], 0)
        self.assertTrue(np.isnan(adjusted[:, 4, 4]).all())
        self.assertTrue(np.isnan(adjusted[1:, 5, 5]).all())
        with self.assertRaisesRegex(ValueError, "interval"):
            adjust_radar(radar, np.zeros((2, 8, 8)), responses, np.arange(0, 121, 10), 5)

    def test_signed_diagnostic_palette_shows_shadow_neutral_uplift_and_missing_distinctly(self):
        with tempfile.TemporaryDirectory() as directory:
            product = write_product(Path(directory), "test", "terrain_change", "Change", "Test",
                                    np.array([[[-40, 0, 40, np.nan]]]), np.datetime64("2026-01-01"), 10,
                                    units="%", palette=CHANGE_PALETTE)
            self.assertEqual(product["units"], "%")
            with Image.open(Path(directory) / "terrain_change_000.png") as image:
                pixels = np.asarray(image)[0]
            self.assertTrue(np.all(pixels[:3, 3] == 255))
            self.assertEqual(pixels[3, 3], 0)
            self.assertEqual(tuple(pixels[1, :3]), (217, 217, 217))
            self.assertEqual(len({tuple(pixel) for pixel in pixels}), 4)

    def test_ensemble_anchor_is_exact_radar_with_exact_zero_spread_not_roundoff(self):
        grid = grid_at(width=9, height=9)
        radar = np.full((2, 9, 9), 0.1)
        radar[:, 4, 4] = np.nan
        meta = {"instance": "2026-01-01T00:00:00Z", "variablesMeta": variable_metadata()}
        terrain = terrain_geometry(np.zeros((9, 9)), grid)
        with patch("tools.terrain_nowcast.load_terrain", return_value=terrain), \
                patch("tools.terrain_nowcast.load_fields", return_value=atmosphere((9, 9), u=0)):
            products, _ = forecast(TileClient(), DATASETS, [meta] * 6, grid,
                                   [("2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", 0)] * 2,
                                   radar, np.zeros((2, 9, 9)), np.array([0, 10]), 10, Path("unused"))
        np.testing.assert_array_equal(products["terrain_mean"][0], radar[0])
        np.testing.assert_array_equal(products["terrain_spread"][0], np.where(np.isfinite(radar[0]), 0, np.nan))

    def test_optional_terrain_generation_preserves_all_base_products_and_reports_failures(self):
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        hours = [(now.replace(minute=0) + timedelta(hours=i)).isoformat() for i in range(-1, 5)]
        scans = [{
            "instance": (now - timedelta(minutes=m)).isoformat(), "instanced": True, "maxZoom": 10,
            "variablesMeta": {"reflectivity": {"units": "dBZ"}},
            "boundaries": {"boundariesnorm": {"west": 173, "east": 174, "south": -42, "north": -41}},
        } for m in (17, 9, 2)]

        class FakeClient:
            def instances(self, dataset):
                return scans

            def metadata(self, dataset):
                return {"instance": hours[0], "times": hours, "boundaries": scans[-1]["boundaries"],
                        "variablesMeta": variable_metadata()}

            def tile(self, dataset, cycle, valid, variable, zoom, x, y):
                if dataset == RADAR:
                    value = 10 * np.log10(200)
                elif variable == "precipitation.rate":
                    value = 5 + DATASETS.index(dataset)
                else:
                    value = atmosphere((1, 1))[variable][0, 0]
                    if "eastward" in variable:
                        value *= 1 + (parse_time(valid).hour % 3)
                return np.full((256, 256), value)

        def fake_motion(rates, times, interval):
            velocity = np.zeros((2, *rates.shape[1:]))
            velocity[0] = 0.5
            return velocity, {"method": "Test optical flow", "pairMinutes": [8, 7],
                              "trackedVectorsPerPair": [2, 2], "wrfWindUsed": False}

        def fake_terrain(client, grid, cache):
            height = np.broadcast_to(800 * (1 + np.sin(np.linspace(0, 2 * np.pi, len(grid.x)))),
                                     (len(grid.y), len(grid.x))).copy()
            return terrain_geometry(height, grid)

        with tempfile.TemporaryDirectory() as directory, \
                patch("tools.generate_radar_nowcast.TileClient", FakeClient), \
                patch("tools.generate_radar_nowcast.radar_motion", side_effect=fake_motion):
            baseline = generate(Path(directory))
            with patch("tools.terrain_nowcast.load_terrain", side_effect=fake_terrain):
                experimental = generate(Path(directory), terrain=True)
            self.assertEqual(len(experimental["products"]), 14)
            self.assertEqual(experimental["terrain"]["status"], "available")
            for base, new in zip(baseline["products"], experimental["products"][:10]):
                self.assertEqual(base["id"], new["id"])
                for a, b in zip(base["frames"], new["frames"]):
                    with Image.open(Path(directory) / a["image"]) as image_a, \
                            Image.open(Path(directory) / b["image"]) as image_b:
                        np.testing.assert_array_equal(image_a, image_b)
            terrain_products = experimental["products"][10:]
            self.assertEqual([p["units"] for p in terrain_products], ["mm/h", "mm/h", "m/s", "%"])
            for product in terrain_products:
                self.assertEqual(len(product["frames"]), 13)
                self.assertTrue(all(f["validPixels"] > 0 and f["radarWeight"] is None and f["modelWeight"] is None
                                    for f in product["frames"]))
            with patch("tools.terrain_nowcast.load_terrain", side_effect=OSError("DEM unavailable")), \
                    self.assertWarnsRegex(RuntimeWarning, "DEM unavailable"):
                unavailable = generate(Path(directory), terrain=True)
            self.assertEqual(len(unavailable["products"]), 10)
            self.assertEqual(unavailable["terrain"], {"status": "unavailable", "error": "DEM unavailable"})


if __name__ == "__main__":
    unittest.main()
