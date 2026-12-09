from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from scipy.ndimage import shift

from tools.generate_nz_ensemble import DATASETS, TileClient
from tools.generate_radar_nowcast import (
    RADAR, blend_members, generate, model_brackets, model_weights, radar_forecast,
    radar_motion, reflectivity_to_rain, select_scans, write_alert_image,
)


def stamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def radar_meta(value: datetime) -> dict:
    return {"instance": stamp(value), "instanced": True, "maxZoom": 10,
            "variablesMeta": {"reflectivity": {"units": "dBz"}},
            "boundaries": {"boundariesnorm": {"west": 173, "east": 174, "south": -42, "north": -41}}}


class RadarNowcastTests(unittest.TestCase):
    def test_alert_image_distinguishes_dry_rain_and_unknown_and_is_north_up(self):
        frame = np.array([[np.nan, 0.099], [0.1, 2.0]])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alert.png"
            write_alert_image(frame, path)
            with Image.open(path) as image:
                np.testing.assert_array_equal(np.array(image), [[255, 255], [0, 128]])

    def test_reflectivity_conversion_preserves_missing_and_distinguishes_dry(self):
        dbz = np.array([[10 * np.log10(200), 30, -31.5, np.nan]])
        rain = reflectivity_to_rain(dbz)
        self.assertAlmostEqual(rain[0, 0], 1)
        self.assertAlmostEqual(rain[0, 1], 5 ** (1 / 1.6))
        self.assertEqual(rain[0, 2], 0)
        self.assertTrue(np.isnan(rain[0, 3]))

    def test_scan_selection_accepts_seven_eight_minute_spacing_but_rejects_stale(self):
        now = datetime.now(timezone.utc)
        scans = [radar_meta(now - timedelta(minutes=m)) for m in (3, 10, 18, 25)]
        selected = select_scans(scans, now)
        self.assertEqual([meta["instance"] for meta in selected], [meta["instance"] for meta in scans[2::-1]])
        with self.assertRaisesRegex(ValueError, "stale"):
            select_scans(scans, now + timedelta(minutes=21))
        with self.assertRaisesRegex(ValueError, "At least three"):
            select_scans(scans[:2], now)

    def test_optical_flow_scales_each_pair_by_its_actual_elapsed_time(self):
        times = [datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=m) for m in (0, 7, 15)]
        xy = np.array([[3, 3], [6, 6]], dtype=float)
        displacements = [(xy, np.array([[7, 0], [7, 0]], dtype=float)),
                         (xy, np.array([[8, 0], [8, 0]], dtype=float))]
        with patch("tools.generate_radar_nowcast.dense_lucaskanade", side_effect=displacements):
            velocity, evidence = radar_motion(np.ones((3, 10, 10)), times, 10)
        np.testing.assert_allclose(velocity[0], 10)
        np.testing.assert_allclose(velocity[1], 0)
        self.assertEqual(evidence["pairMinutes"], [7, 8])
        self.assertFalse(evidence["wrfWindUsed"])

    def test_actual_lucas_kanade_tracks_translated_radar_not_wrf_wind(self):
        base = np.zeros((128, 128))
        base[40:70, 30:60] = np.random.default_rng(42).uniform(0.2, 5, (30, 30))
        rates = np.stack([shift(base, (0, x), order=1, mode="constant", cval=0) for x in (0, 7, 15)])
        times = [datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=m) for m in (0, 7, 15)]
        velocity, evidence = radar_motion(rates, times, 10)
        self.assertGreater(sum(evidence["trackedVectorsPerPair"]), 0)
        self.assertAlmostEqual(float(np.median(velocity[0])), 10, delta=0.8)
        self.assertAlmostEqual(float(np.median(velocity[1])), 0, delta=0.5)

    def test_wet_untrackable_radar_fails_instead_of_using_model_wind(self):
        times = [datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=m) for m in (0, 7, 15)]
        with patch("tools.generate_radar_nowcast.dense_lucaskanade",
                   return_value=(np.empty((0, 2)), np.empty((0, 2)))):
            with self.assertRaisesRegex(ValueError, "no WRF-wind fallback"):
                radar_forecast(np.ones((3, 10, 10)), times, 10, 120)
            result, evidence, _ = radar_forecast(np.zeros((3, 10, 10)), times, 10, 120)
        self.assertIn("Dry radar", evidence["method"])
        np.testing.assert_allclose(result[:, 3:7, 3:7], 0)

    def test_first_hour_is_exact_radar_even_with_missing_or_extreme_wrf(self):
        leads = np.arange(0, 121, 10)
        radar = np.full((13, 2, 2), 2.0)
        radar[:, 0, 0] = np.nan
        models = np.full((6, 13, 2, 2), 100.0)
        models[:, :7] = np.nan
        blended = blend_members(radar, models, leads)
        np.testing.assert_array_equal(blended[:, :7], np.broadcast_to(radar[:7], (6, 7, 2, 2)))
        self.assertEqual(blended[0, -1, 1, 1], 51)
        self.assertTrue(np.isnan(blended[:, :, 0, 0]).all())
        np.testing.assert_allclose(model_weights(np.array([0, 30, 60, 90, 120])), [0, 0, 0, 0.25, 0.5])

    def test_wrf_time_interpolation_brackets_radar_origin_without_clamping(self):
        times = ["2026-01-01T21:00:00Z", "2026-01-01T22:00:00Z", "2026-01-01T23:00:00Z"]
        target = datetime(2026, 1, 1, 21, 23, tzinfo=timezone.utc)
        brackets = model_brackets([{"times": times}, {"times": times}], [target])
        self.assertEqual(brackets[0][:2], tuple(times[:2]))
        self.assertAlmostEqual(brackets[0][2], 23 / 60)
        with self.assertRaisesRegex(ValueError, "will not shift"):
            model_brackets([{"times": times}], [target + timedelta(hours=4)])

    def test_protocol_missing_tiles_are_unknown_not_dry_and_other_errors_fail(self):
        client = TileClient()
        with patch("tools.generate_nz_ensemble.urlopen") as request:
            response = request.return_value.__enter__.return_value
            response.status = 204
            response.headers.get.return_value = "y-not-found"
            with self.assertWarnsRegex(RuntimeWarning, "Unknown tile coverage"):
                field = client.tile(RADAR, "cycle", "valid", "reflectivity", 5, 31, 19)
            self.assertTrue(np.isnan(field).all())
            response.status = 503
            with self.assertRaisesRegex(ValueError, "HTTP 503"):
                client.tile(RADAR, "cycle", "valid", "reflectivity", 5, 31, 19)

    def test_end_to_end_radar_anchor_is_independent_of_model_values(self):
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        scans = [radar_meta(now - timedelta(minutes=m)) for m in (17, 9, 2)]
        hours = [stamp(now.replace(minute=0) + timedelta(hours=i)) for i in range(-1, 5)]

        class FakeClient:
            model_rain = 2.0

            def instances(self, dataset):
                return scans

            def metadata(self, dataset):
                return {"instance": hours[0], "times": hours, "boundaries": scans[-1]["boundaries"]}

            def tile(self, dataset, cycle, valid, variable, zoom, x, y):
                value = 10 * np.log10(200) if dataset == RADAR else self.model_rain + DATASETS.index(dataset)
                return np.full((256, 256), value)

        def fixed_motion(rates, times, interval):
            return np.zeros((2, *rates.shape[1:])), {"method": "Test optical flow",
                    "pairMinutes": [8, 7], "trackedVectorsPerPair": [2, 2], "wrfWindUsed": False}

        with tempfile.TemporaryDirectory() as directory:
            with patch("tools.generate_radar_nowcast.TileClient", FakeClient), \
                    patch("tools.generate_radar_nowcast.radar_motion", side_effect=fixed_motion):
                first = generate(Path(directory))
                FakeClient.model_rain = 100
                second = generate(Path(directory))
            self.assertEqual(len(second["products"]), 10)
            self.assertEqual(second["products"][0]["id"], "radar_mean")
            for i in range(7):
                self.assertTrue((Path(directory) / second["products"][0]["frames"][i]["alertImage"]).is_file())
                with Image.open(Path(directory) / first["products"][0]["frames"][i]["image"]) as a, \
                        Image.open(Path(directory) / second["products"][0]["frames"][i]["image"]) as b, \
                        Image.open(Path(directory) / second["products"][1]["frames"][i]["image"]) as radar:
                    np.testing.assert_array_equal(a, b)
                    np.testing.assert_array_equal(b, radar)
            last = second["products"][0]["frames"][-1]
            self.assertEqual((last["radarWeight"], last["modelWeight"]), (0.5, 0.5))
            self.assertTrue(all(not member["windUsed"] for member in second["members"]))


if __name__ == "__main__":
    unittest.main()
