from datetime import datetime, timezone
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from pyproj import CRS

from tools.generate_nz_ensemble import (
    DATASETS, EAST, NORTH, RAIN, common_grid, common_time, decode_tile,
    ensemble_statistics, generate, load_member, validate_metadata, write_product,
)
from tools.generate_rain_nowcast import WrfInput, predict


VALID = "1990-01-01T00:00:00Z"


def metadata() -> dict:
    return {
        "instance": VALID, "times": [VALID, "1990-01-01T01:00:00Z"], "maxZoom": 5,
        "boundaries": {"boundariesnorm": {"west": 173, "east": 174, "south": -42, "north": -41}},
        "variablesMeta": {
            RAIN: {"units": "mm.hr^{-1}"},
            EAST: {"units": "m.s^{-1}", "standard_name": "eastward_wind_at_100m_above_ground_level"},
            NORTH: {"units": "m.s^{-1}", "standard_name": "northward_wind_at_100m_above_ground_level"},
        },
    }


class FakeClient:
    def metadata(self, dataset: str) -> dict:
        return metadata()

    def tile(self, dataset, cycle, valid, variable, zoom, x, y):
        if variable == RAIN:
            return np.full((256, 256), DATASETS.index(dataset) + 1.0)
        return np.full((256, 256), 1.0 if variable == EAST else 2.0)


class NzEnsembleTests(unittest.TestCase):
    def test_numerical_webp_decode_header_border_signed_values_and_missing(self):
        rgba = np.zeros((258, 258, 4), dtype=np.uint8)
        rgba[:, :, 3] = 255
        raw = np.full((256, 256), 32768, dtype=np.uint16)
        raw[0, 0], raw[1, 1] = 0, 65535
        rgba[1:-1, 1:-1, 0] = raw & 255
        rgba[1:-1, 1:-1, 1] = raw >> 8
        rgba.reshape(-1, 4)[:8, 2] = list(struct.pack("<ff", -20, 20))
        rgba.reshape(-1, 4)[8, 2] = 1
        buffer = io.BytesIO()
        Image.fromarray(rgba).save(buffer, format="WEBP", lossless=True, exact=True)
        result = decode_tile(buffer.getvalue())
        self.assertEqual(result.shape, (256, 256))
        self.assertTrue(np.isnan(result[0, 0]))
        self.assertAlmostEqual(result[1, 1], 20)
        self.assertAlmostEqual(result[2, 2], -20 + 32768 * 40 / 65535)
        png = io.BytesIO()
        Image.fromarray(rgba).save(png, format="PNG")
        np.testing.assert_array_equal(decode_tile(png.getvalue()), result)
        rgba.reshape(-1, 4)[8, 2] = 2
        buffer = io.BytesIO()
        Image.fromarray(rgba).save(buffer, format="WEBP", lossless=True, exact=True)
        with self.assertRaisesRegex(ValueError, "encoding version"):
            decode_tile(buffer.getvalue())

    def test_component_metadata_must_be_verified_not_inferred_from_dataset_name(self):
        meta = metadata()
        validate_metadata(meta)
        meta["variablesMeta"][EAST]["standard_name"] = "grid_eastward_wind"
        with self.assertRaisesRegex(ValueError, "orientation"):
            validate_metadata(meta)

    def test_common_time_is_exact_shared_time_not_nearest_per_member(self):
        metas = [metadata(), metadata()]
        metas[1]["times"].append("1990-01-01T02:00:00Z")
        now = datetime(1990, 1, 1, 1, 30, tzinfo=timezone.utc)
        self.assertEqual(common_time(metas, None, now), "1990-01-01T01:00:00Z")
        with self.assertRaisesRegex(ValueError, "every WRF"):
            common_time(metas, "1990-01-01T02:00:00Z", now)
        metas[1]["times"] = ["1991-01-01T00:00:00Z"]
        with self.assertRaisesRegex(ValueError, "No common"):
            common_time(metas, None, now)

    def test_tiles_are_flipped_once_and_missing_winds_exclude_rain(self):
        meta = metadata()
        grid = common_grid([meta, meta])

        class DirectionClient(FakeClient):
            def tile(self, dataset, cycle, valid, variable, zoom, x, y):
                result = np.full((256, 256), 4.0)
                if variable == RAIN:
                    result[:] = np.arange(y * 256, (y + 1) * 256)[:, None] / 1000
                if variable == EAST and x == grid.col // 256 and y == grid.row // 256:
                    result[(grid.row + 3) % 256, (grid.col + 2) % 256] = np.nan
                return result

        data, member = load_member(DirectionClient(), DATASETS[0], meta, VALID, grid)
        self.assertGreater(data.y[-1], data.y[0])
        self.assertGreater(data.rain[0, 0], data.rain[-1, 0])
        self.assertTrue(np.isnan(data.rain[-4, 2]))
        self.assertEqual(member["maskedInputCells"], 1)
        self.assertEqual(data.wind_reference, "earth")
        self.assertGreaterEqual(grid.bounds[0][1], 173)
        self.assertLessEqual(grid.bounds[1][1], 174)

    def test_physical_earth_winds_advect_toward_cardinal_directions(self):
        for u, v, axis, sign in ((10, 0, 1, 1), (-10, 0, 1, -1), (0, 10, 0, 1), (0, -10, 0, -1)):
            with self.subTest(u=u, v=v):
                rain = np.zeros((31, 31))
                rain[15, 15] = 10
                data = WrfInput(rain, np.full_like(rain, u), np.full_like(rain, v),
                                19300000 + np.arange(31) * 4000,
                                -5100000 + np.arange(31) * 4000,
                                CRS.from_epsg(3857), np.datetime64(VALID.removesuffix("Z")), 100, "earth")
                result = predict(data, 10, 10, "earth")
                position = np.unravel_index(np.nanargmax(result[1]), rain.shape)
                self.assertGreater((position[axis] - 15) * sign, 0)
                if v > 0:
                    png_row = np.unravel_index(np.nanargmax(result[1, ::-1]), rain.shape)[0]
                    self.assertLess(png_row, 15)

    def test_mean_and_population_spread_require_all_members(self):
        stack = np.broadcast_to(np.arange(6)[:, None, None, None] * 2.0, (6, 2, 2, 2)).copy()
        stack[0, 0, 0, 0] = np.nan
        mean, spread = ensemble_statistics(stack)
        self.assertAlmostEqual(mean[1, 1, 1], 5)
        self.assertAlmostEqual(spread[1, 1, 1], np.sqrt(35 / 3))
        self.assertTrue(np.isnan(mean[0, 0, 0]))
        self.assertTrue(np.isnan(spread[0, 0, 0]))

    def test_spread_displays_zero_and_small_values_but_not_missing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            values = np.array([[[0, 0.005, 0.02, 0.07, np.nan, 7.0]]])
            product = write_product(Path(directory), "test", "spread", "Spread", "Test",
                                    values, np.datetime64("2026-01-01"), 10)
            self.assertEqual(product["levels"][:3], [0, 0.01, 0.05])
            with Image.open(Path(directory) / "spread_000.png") as image:
                pixels = np.asarray(image)[0]
            self.assertTrue(np.all(pixels[[0, 1, 2, 3, 5], 3] == 255))
            self.assertEqual(pixels[4, 3], 0)
            np.testing.assert_array_equal(pixels[0], pixels[1])
            self.assertFalse(np.array_equal(pixels[1], pixels[2]))
            self.assertFalse(np.array_equal(pixels[2], pixels[3]))
            self.assertEqual(tuple(pixels[5, :3]), tuple(bytes.fromhex(product["colors"][-1][1:])))

    def test_six_real_member_identities_and_eight_products_are_published_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            with patch("tools.generate_nz_ensemble.TileClient", FakeClient):
                manifest = generate(output, VALID)
            self.assertEqual(len(manifest["members"]), 6)
            self.assertEqual({m["dataset"] for m in manifest["members"]}, set(DATASETS))
            self.assertEqual({m["validTime"] for m in manifest["members"]}, {VALID})
            self.assertAlmostEqual(sum(m["weight"] for m in manifest["members"]), 1)
            self.assertEqual(len(manifest["products"]), 8)
            for product in manifest["products"]:
                self.assertEqual(len(product["frames"]), 13)
                self.assertEqual(product["frames"][-1]["validTime"], "1990-01-01T02:00:00Z")
                for frame in product["frames"]:
                    with Image.open(output / frame["image"]) as image:
                        self.assertEqual(image.mode, "RGBA")
            before = (output / "manifest.json").read_bytes()
            self.assertEqual(json.loads(before), manifest)
            with patch("tools.generate_nz_ensemble.TileClient.metadata", side_effect=OSError("unavailable")):
                with self.assertRaisesRegex(OSError, "unavailable"):
                    generate(output, VALID)
            self.assertEqual((output / "manifest.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
