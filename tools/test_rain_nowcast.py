import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from pyproj import CRS, Transformer
import xarray as xr

from tools.generate_rain_nowcast import (
    COLORS, LEVELS, WrfInput, colorize, generate, mercator_grid, predict, read_wrf, wind_velocity,
)


def snapshot() -> xr.Dataset:
    rain = np.zeros((1, 21, 21))
    rain[0, 10, 10] = 1 / 3600
    crs = CRS.from_proj4("+proj=lcc +lat_1=-30 +lat_2=-60 +lat_0=-40 +lon_0=179 +R=6370000")
    ds = xr.Dataset(
        {
            "Precipitation_rate_surface": (("time1", "y", "x"), rain,
                                           {"units": "kg/m2/s", "grid_mapping": "projection"}),
            "u-component_of_wind_height_above_ground": (
                ("time1", "height_above_ground", "y", "x"), np.full((1, 1, 21, 21), 4000 / 600),
                {"units": "m/s", "grid_mapping": "projection"}),
            "v-component_of_wind_height_above_ground": (
                ("time1", "height_above_ground", "y", "x"), np.zeros((1, 1, 21, 21)),
                {"units": "m/s", "grid_mapping": "projection"}),
            "projection": ((), 0, crs.to_cf()),
        },
        coords={
            "time1": [np.datetime64("1990-01-01T00:00:00", "ns")],
            "x": ("x", np.arange(-40, 44, 4), {"units": "km"}),
            "y": ("y", np.arange(-40, 44, 4), {"units": "km"}),
            "height_above_ground": ("height_above_ground", [200], {"units": "m"}),
        },
    )
    return ds


class RainNowcastTests(unittest.TestCase):
    def test_rate_units_reversed_grid_and_invalid_values(self):
        ds = snapshot()
        ds["Precipitation_rate_surface"].values[0, 0, 0] = -1
        ds = ds.isel(x=slice(None, None, -1), y=slice(None, None, -1))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wrf.nc"
            ds.to_netcdf(path)
            data = read_wrf(path, 0, 200)
        self.assertAlmostEqual(data.rain[10, 10], 1)
        self.assertTrue(np.isnan(data.rain[0, 0]))
        self.assertAlmostEqual(data.x[1] - data.x[0], 4000)
        self.assertAlmostEqual(data.y[1] - data.y[0], 4000)
        self.assertEqual(str(data.valid_time), "1990-01-01T00:00:00.000000000")

    def test_missing_height_and_accumulation_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wrf.nc"
            ds = snapshot()
            ds.to_netcdf(path)
            with self.assertRaisesRegex(ValueError, "unavailable"):
                read_wrf(path, 0, 1000)
            ds["Precipitation_rate_surface"].attrs["units"] = "kg/m2"
            ds.to_netcdf(path)
            with self.assertRaisesRegex(ValueError, "accumulation"):
                read_wrf(path, 0, 200)

    def test_grid_wind_moves_rain_east_and_leaves_unknown_edges(self):
        size = 21
        rain = np.zeros((size, size))
        rain[10, 10] = 8
        data = WrfInput(rain, np.full_like(rain, 4000 / 600), np.zeros_like(rain),
                        (np.arange(size) - 10) * 4000, (np.arange(size) - 10) * 4000,
                        CRS.from_epsg(3857), np.datetime64("1990-01-01"), 200)
        result = predict(data, 10, 120, "grid")
        self.assertEqual(result.shape, (13, 21, 21))
        np.testing.assert_array_equal(result[0], rain)
        self.assertAlmostEqual(result[1, 10, 11], 8)
        self.assertAlmostEqual(result[2, 10, 12], 8)
        self.assertTrue(np.isnan(result[1, 10, 0]))
        with self.assertRaisesRegex(ValueError, "positive multiple"):
            predict(data, 10, 125, "grid")

    def test_earth_wind_uses_projection_rotation_and_scale(self):
        crs = CRS.from_proj4("+proj=lcc +lat_1=-30 +lat_2=-60 +lat_0=-40 +lon_0=172.5 +R=6370000")
        grid = np.array([400000, 404000], dtype=float)
        data = WrfInput(np.ones((2, 2)), np.full((2, 2), 10.0), np.zeros((2, 2)),
                        grid, grid, crs, np.datetime64("1990-01-01"), 200)
        velocity = wind_velocity(data, 10, "earth")
        x, y = grid[0], grid[0]
        inverse = Transformer.from_crs(crs, crs.geodetic_crs, always_xy=True)
        forward = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True)
        lon, lat = inverse.transform(x, y)
        lon2, lat2, _ = crs.get_geod().fwd(lon, lat, 90, 6000)
        x2, y2 = forward.transform(lon2, lat2)
        np.testing.assert_allclose(velocity[:, 0, 0], [(x2 - x) / 4000, (y2 - y) / 4000],
                                   atol=0.002)
        self.assertGreater(abs(velocity[1, 0, 0]), 0.01)

    def test_grid_relative_wind_includes_physical_to_projected_scale(self):
        crs = CRS.from_epsg(3857)
        project = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
        x, y = project.transform(174, -41)
        data = WrfInput(np.ones((2, 2)), np.full((2, 2), 10.0), np.full((2, 2), 5.0),
                        np.array([x, x + 4000]), np.array([y, y + 4000]), crs,
                        np.datetime64("1990-01-01"), 200)
        velocity = wind_velocity(data, 10, "grid")
        scale = 1 / np.cos(np.radians(41))
        np.testing.assert_allclose(velocity[:, 0, 0], np.array([10, 5]) * 600 * scale / 4000, rtol=1e-6)

    def test_metadata_prevents_wrong_rotation_and_swapped_components(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wrf.nc"
            ds = snapshot()
            ds["u-component_of_wind_height_above_ground"].attrs["standard_name"] = "eastward_wind"
            ds["v-component_of_wind_height_above_ground"].attrs["standard_name"] = "northward_wind"
            ds.to_netcdf(path)
            data = read_wrf(path, 0, 200)
            self.assertEqual(data.wind_reference, "earth")
            with self.assertRaisesRegex(ValueError, "contradict"):
                wind_velocity(data, 10, "grid")
            ds["u-component_of_wind_height_above_ground"].attrs["standard_name"] = "northward_wind"
            ds.to_netcdf(path)
            with self.assertRaisesRegex(ValueError, "eastward component"):
                read_wrf(path, 0, 200)

    def test_mercator_is_north_up_and_crosses_dateline_without_wrapping(self):
        crs = CRS.from_epsg(3857)
        data = WrfInput(np.ones((21, 21)), np.zeros((21, 21)), np.zeros((21, 21)),
                        np.linspace(19900000, 20200000, 21), np.linspace(-5000000, -4700000, 21),
                        crs, np.datetime64("1990-01-01"), 200)
        coordinates, bounds = mercator_grid(data, 128)
        self.assertLess(bounds[0][1], 180)
        self.assertGreater(bounds[1][1], 180)
        self.assertLess(bounds[1][1] - bounds[0][1], 5)
        self.assertGreater(coordinates[0, 0, 0], coordinates[0, -1, 0])
        self.assertLess(coordinates[1, 0, 0], coordinates[1, 0, -1])

    def test_color_thresholds_and_missing_data_transparency(self):
        rate = np.array([[np.nan, -1, 0, 0.099, 0.1, 0.5, 50, 100]])
        rgba = colorize(rate)
        np.testing.assert_array_equal(rgba[0, :4, 3], 0)
        self.assertEqual(tuple(rgba[0, 4]), tuple(bytes.fromhex(COLORS[0][1:])) + (255,))
        self.assertEqual(tuple(rgba[0, 5]), tuple(bytes.fromhex(COLORS[1][1:])) + (255,))
        np.testing.assert_array_equal(rgba[0, 6], rgba[0, 7])

    def test_publication_has_thirteen_frames_and_failure_keeps_previous_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            path, output = Path(directory) / "wrf.nc", Path(directory) / "output"
            snapshot().to_netcdf(path)
            manifest = generate(path, output, 10, 120, 0, 200, "grid", 64)
            self.assertEqual([f["leadMinutes"] for f in manifest["frames"]], list(range(0, 121, 10)))
            self.assertEqual(manifest["frames"][-1]["validTime"], "1990-01-01T02:00:00Z")
            self.assertEqual(manifest["levels"], LEVELS)
            for frame in manifest["frames"]:
                with Image.open(output / frame["image"]) as image:
                    self.assertEqual(image.mode, "RGBA")
                    self.assertEqual(image.width, 64)
            before = (output / "manifest.json").read_bytes()
            self.assertEqual(json.loads(before), manifest)
            with patch("tools.generate_rain_nowcast.Image.fromarray", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    generate(path, output, 10, 120, 0, 200, "grid", 64)
            self.assertEqual((output / "manifest.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
