"""The brightness gain model of the colour profile (for cameras whose tone mapping works on the pixel's brightness, such as the
sensor HDR of the Camera Module 3): fitted next to the per-channel model, the better one is kept."""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam.colorprofile import (CLIP, GRAY, PATCHES, BrightnessProfile, ColorProfile, build_profile,  # noqa: E402
                                  delta_e, make_stored, profile_from_dict)
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402

SENT = np.array([p.rgb for p in PATCHES], float)
# What the Camera Module 3 measured in sensor HDR mode at 1/60 s (2026-12-15, the 46 reference colors in the order of PATCHES).
HDR_MEASURED = [
    (2.6, 0.8, 0.5), (12.6, 10.4, 9.9), (39.6, 33.3, 37.2), (68.1, 60.8, 65.6),
    (103.7, 95.8, 102.0), (143.7, 139.7, 144.7), (156.2, 152.8, 158.3), (170.5, 169.4, 171.4),
    (178.2, 178.3, 180.1), (186.0, 185.8, 188.5), (194.0, 193.4, 195.0), (200.1, 199.7, 200.2),
    (202.9, 202.8, 203.3), (255.0, 0.0, 0.0), (0.0, 244.1, 0.0), (0.0, 0.0, 255.0),
    (0.0, 221.5, 219.6), (239.3, 0.0, 232.7), (225.0, 222.3, 0.0), (254.3, 0.0, 0.0),
    (0.0, 227.8, 0.3), (0.0, 0.0, 250.6), (253.5, 150.1, 0.2), (84.0, 182.4, 225.8),
    (126.4, 210.2, 99.2), (226.5, 170.9, 186.4), (154.6, 201.8, 209.5), (128.6, 225.5, 146.1),
    (207.1, 167.8, 205.1), (219.8, 195.5, 172.4), (214.4, 210.5, 149.7), (221.3, 197.8, 160.9),
    (218.7, 188.7, 175.3), (227.3, 194.0, 119.6), (229.7, 189.7, 106.9), (235.3, 175.5, 66.7),
    (232.9, 152.5, 40.6), (220.3, 130.9, 56.1), (244.9, 121.3, 0.1), (235.0, 103.2, 1.1),
    (197.7, 61.9, 5.9), (206.0, 118.9, 63.6), (228.8, 0.0, 7.9), (0.4, 61.6, 202.4),
    (0.2, 185.5, 88.0), (171.0, 15.2, 204.2),
]


def lift_camera(sent, lift=0.55, black=2.0, noise=0.0, seed=1):
    """A camera whose tone mapping scales every pixel by a gain that falls with the pixel's brightness (dark is lifted a lot)."""
    rng = np.random.default_rng(seed)
    lin = (np.asarray(sent, float) / 255.0) ** 2.2
    y = lin @ np.array([0.2126, 0.7152, 0.0722])
    gain = (np.maximum(y, 1e-4) + 0.02) ** (-lift) * 0.02 ** lift  # 1 at y=0.02 ... falls to ~0.3 at y=1
    cam = 255.0 * np.clip(lin * gain[:, None] * 1.5, 0, 1) ** (1 / 2.2) + black
    return np.clip(cam + rng.normal(0, noise, cam.shape), 0, 255)


class RealHdrDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile, cls.report = build_profile(np.array(HDR_MEASURED, float), PATCHES[:46])

    def test_the_fixture_is_in_the_order_of_the_reference_colors(self):
        self.assertEqual(len(HDR_MEASURED), 46)  # the yellows came later, at the end of PATCHES
        gray = [HDR_MEASURED[i][0] for i in GRAY]
        self.assertEqual(gray, sorted(gray))  # the gray ramp rises

    def test_the_brightness_model_is_chosen_and_clearly_beats_the_channel_model(self):
        self.assertEqual(self.report["model"], "brightness")
        self.assertIsInstance(self.profile, BrightnessProfile)
        models = self.report["models"]
        self.assertLess(models["brightness"], 0.8 * models["channels"])

    def test_pastels_skin_and_dark_scenes_are_read_better_than_by_the_channel_model(self):
        groups = self.report["groups"]
        self.assertLess(groups["Pastell"]["after"], 12.0)
        self.assertLess(groups["Haut"]["after"], 8.0)
        self.assertLess(groups["Nacht"]["after"], 11.0)

    def test_colors_with_a_channel_at_the_limit_are_reported_and_named(self):
        text = " ".join(self.report["warnings"])
        self.assertIn("am Anschlag", text)
        self.assertIn("Rot", text)
        self.assertIn("kürzere Belichtung", text)

    def test_the_stored_profile_comes_back_as_the_same_kind_and_gives_the_same_colors(self):
        stored = make_stored(self.profile, self.report)
        self.assertEqual(stored["model"], "brightness")
        self.assertEqual(stored["summary"]["model"], "brightness")
        back = profile_from_dict(stored)
        self.assertIsInstance(back, BrightnessProfile)
        np.testing.assert_allclose(back.apply(np.array(HDR_MEASURED, float)), self.profile.apply(np.array(HDR_MEASURED, float)), atol=0.5)


class SyntheticCameraTest(unittest.TestCase):
    def test_a_camera_that_lifts_by_brightness_is_recognised_and_read_back_well(self):
        meas = lift_camera(SENT, noise=0.4)
        self.assertLess(meas.max(axis=1)[[i for i, p in enumerate(PATCHES) if p.group != "Grau"]].max(), CLIP)
        profile, report = build_profile(meas)
        self.assertEqual(report["model"], "brightness")
        self.assertLess(report["models"]["brightness"], 0.7 * report["models"]["channels"])
        self.assertLess(report["mean"]["after"], 5.0)

    def test_an_ordinary_per_channel_camera_keeps_the_simple_model(self):
        meas = 255.0 * (SENT / 255.0) ** 0.8 * 0.92 + 4.0
        profile, report = build_profile(meas)
        self.assertEqual(report["model"], "channels")
        self.assertIsInstance(profile, ColorProfile)

    def test_noise_in_the_gray_ramp_cannot_bend_the_table_backwards(self):
        meas = lift_camera(SENT)
        meas[GRAY[7]] = meas[GRAY[6]] - 3.0  # one reading comes out lower than the one before it
        profile, report = build_profile(meas)
        self.assertEqual(report["model"], "brightness")
        self.assertTrue(np.all(np.diff(profile.cam_y) > 0))
        again = profile_from_dict(make_stored(profile, report))  # a table that bends back could not even be loaded
        np.testing.assert_allclose(again.apply(meas), profile.apply(meas), atol=0.5)

    def test_the_gray_ramp_comes_back_as_gray(self):
        meas = lift_camera(SENT)
        profile, _ = build_profile(meas)
        gray = np.array([SENT[i] for i in GRAY])
        got = profile.apply(meas[GRAY])
        self.assertLess(float(delta_e(got, gray).mean()), 2.0)


class StoredKindsTest(unittest.TestCase):
    def test_an_older_profile_without_a_model_loads_as_the_channel_kind(self):
        d = ColorProfile(np.array([[0, 255.0]] * 3), np.array([[0, 255.0]] * 3), np.eye(3)).to_dict()
        self.assertNotIn("model", d)
        self.assertIsInstance(profile_from_dict(d), ColorProfile)

    def test_a_broken_brightness_profile_is_refused(self):
        good = BrightnessProfile(np.array([0.0, 1.0]), np.array([0.0, 1.0]), np.eye(3)).to_dict()
        for bad in ({**good, "table": [[0.5, 0.2], [0, 1]]}, {**good, "table": [[0, 1]]}, {**good, "matrix": [[1, 0, 0]]},
                    {**good, "table": [[0, float("nan")], [0, 1]]}):
            with self.assertRaises(ValueError, msg=str(bad)):
                profile_from_dict(bad)

    def test_the_identity_profile_changes_nothing_at_the_ends(self):
        p = BrightnessProfile(np.array([0.0, 1.0]), np.array([0.0, 1.0]), np.eye(3))
        np.testing.assert_allclose(p.apply([[0, 0, 0], [255, 255, 255], [128, 128, 128]]), [[0, 0, 0], [255, 255, 255], [128, 128, 128]], atol=0.6)


class PipelineTest(unittest.TestCase):
    def test_the_pipeline_uses_a_stored_brightness_profile(self):
        profile, report = build_profile(np.array(HDR_MEASURED, float), PATCHES[:46])
        cfg = Config(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2, color_profile=make_stored(profile, report),
                     color_profile_enabled=True)
        app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
        self.assertIsInstance(app.colors.profile, BrightnessProfile)
        out = app.colors.profile.apply(np.array([HDR_MEASURED[GRAY[6]]], float))
        self.assertLess(float(np.abs(out - SENT[GRAY[6]]).max()), 12.0)


if __name__ == "__main__":
    unittest.main()
