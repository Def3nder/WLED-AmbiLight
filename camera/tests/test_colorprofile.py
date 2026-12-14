"""Automatic color calibration: fit, honest error measure, and the whole flow with a camera that sees colors wrongly."""

import os
import sys
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402

from ambicam import calibration  # noqa: E402
from ambicam.calibration import AdbTv, CalibrationError, run_color_calibration  # noqa: E402
from ambicam.colorprofile import (GRAY, PATCHES, ColorProfile, build_profile, delta_e,  # noqa: E402
                                  make_stored, srgb_to_lab)
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402

# a camera that mixes colors and compresses mid-tones
CAM_MATRIX = np.array([[0.88, 0.08, 0.04], [0.04, 0.90, 0.06], [0.05, 0.10, 0.85]])
CAM_GAMMA = 1.15
SENT = np.array([p.rgb for p in PATCHES], dtype=float)


def camera(rgb, matrix=CAM_MATRIX, gamma=CAM_GAMMA, black=6.0, gain=0.92):
    """What such a camera reports for TV colors `rgb` (before the pipeline)."""
    x = (np.asarray(rgb, dtype=float) / 255.0) ** gamma
    return np.clip(x @ matrix.T * 255.0 * gain + black, 0, 255)


class MeasureTest(unittest.TestCase):
    def test_lab_reference_values(self):
        lab = srgb_to_lab([[255, 255, 255], [0, 0, 0], [255, 0, 0]])
        np.testing.assert_allclose(lab[0], [100, 0, 0], atol=0.1)
        np.testing.assert_allclose(lab[1], [0, 0, 0], atol=0.1)
        np.testing.assert_allclose(lab[2], [53.2, 80.1, 67.2], atol=0.3)  # sRGB red in D65 Lab
        self.assertAlmostEqual(0.0, float(delta_e([[10, 20, 30]], [[10, 20, 30]])[0]))
        self.assertGreater(float(delta_e([[255, 255, 255]], [[0, 0, 0]])[0]), 99)

    def test_patch_set_covers_the_requested_colors(self):
        groups = {p.group for p in PATCHES}
        self.assertTrue({"Grau", "Grundfarbe", "Pastell", "Haut"} <= groups)
        self.assertGreaterEqual(sum(p.group == "Haut" for p in PATCHES), 5)
        self.assertGreaterEqual(sum(p.group == "Pastell" for p in PATCHES), 5)
        self.assertEqual((0, 0, 0), PATCHES[GRAY[0]].rgb)
        self.assertEqual((255, 255, 255), PATCHES[GRAY[-1]].rgb)
        self.assertEqual(len(PATCHES), len({p.rgb for p in PATCHES}), "no color twice")


class FitTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(3)

    def test_profile_removes_most_of_the_error_even_for_held_out_colors(self):
        measured = camera(SENT) + self.rng.normal(0, 0.8, SENT.shape)
        profile, report = build_profile(measured)
        self.assertIsNotNone(profile)
        self.assertTrue(report["improved"])
        self.assertLess(report["mean"]["after"], 0.4 * report["mean"]["before"])
        self.assertLess(report["groups"]["Haut"]["after"], 0.4 * report["groups"]["Haut"]["before"])
        self.assertLess(report["groups"]["Haut"]["after"], 4.0)  # skin tones: hardly visible
        self.assertEqual(len(PATCHES), len(report["patches"]))

    def test_new_colors_not_in_the_set_are_also_improved(self):
        profile, _ = build_profile(camera(SENT) + self.rng.normal(0, 0.8, SENT.shape))
        fresh = np.array([[200, 100, 150], [60, 160, 90], [230, 190, 160], [20, 40, 200], [250, 140, 40]], float)
        seen = camera(fresh)
        raw = np.clip((seen - camera([[0, 0, 0]])[0]) * 255 / (camera([[255, 255, 255]])[0] - camera([[0, 0, 0]])[0]), 0, 255)
        self.assertLess(delta_e(profile.apply(seen), fresh).mean(), 0.5 * delta_e(raw, fresh).mean())

    def test_perfect_camera_needs_no_profile(self):
        profile, report = build_profile(SENT.copy())
        self.assertIsNone(profile)
        self.assertFalse(report["improved"])

    def test_too_little_contrast_is_rejected(self):
        with self.assertRaises(ValueError):
            build_profile(SENT * 0.05 + 100)

    def test_overexposed_white_warns(self):
        measured = np.clip(camera(SENT) * 1.12, 0, 255)
        measured[GRAY[-1]] = 255
        _, report = build_profile(measured)
        self.assertTrue(any("überbelichtet" in w for w in report["warnings"]))

    def test_noise_cannot_bend_the_curve_backwards(self):
        measured = camera(SENT)
        measured[GRAY[1]] += 9  # first gray looks brighter than the second
        profile, _ = build_profile(measured)
        out = profile.apply(np.linspace(0, 255, 64)[:, None] * np.ones(3))
        self.assertTrue((np.diff(out[:, 1]) >= -1e-6).all())

    def test_stored_profile_round_trips(self):
        profile, report = build_profile(camera(SENT))
        stored = make_stored(profile, report)
        clone = ColorProfile.from_dict(stored)
        probe = np.array([[30.0, 90, 200], [220, 180, 120]])
        np.testing.assert_allclose(profile.apply(probe), clone.apply(probe), atol=0.01)
        self.assertIn("summary", stored)
        self.assertEqual(len(PATCHES), len(stored["patches"]))


class ConfigPipelineTest(unittest.TestCase):
    def test_profile_replaces_black_and_gains_and_is_hidden_from_the_web_config(self):
        profile, report = build_profile(camera(SENT))
        # the absurd black level would be taken off before the profile (that is the point of profile_black_subtract, see
        # test_profile_fit); this test is about the white-balance gains, which the profile never uses
        cfg = Config(black_level_rgb=[50, 50, 50], white_gains_rgb=[2, 2, 2], saturation=1.0, profile_black_subtract=False,
                     color_profile=make_stored(profile, report))
        app = Ambilight(cfg, None, SimulatedRoom(fps=30))
        pub = cfg.public_dict()
        self.assertNotIn("color_profile", pub)
        self.assertTrue(pub["color_profile_present"])
        got = app.colors.correct(camera([[200.0, 120, 80]]))
        self.assertLess(float(delta_e(got, [[200, 120, 80]])[0]), 5.0)  # not the absurd black/gain path
        cfg.update({"color_profile_enabled": False})
        app._rebuild()
        self.assertIsNone(app.colors.profile)

    def test_config_accepts_dict_and_json_string_and_clears(self):
        cfg = Config()
        cfg.update({"color_profile": {"a": 1}})
        self.assertEqual({"a": 1}, cfg.color_profile)
        cfg.update({"color_profile": "{}"})
        self.assertEqual({}, cfg.color_profile)
        with self.assertRaises(ValueError):
            cfg.update({"color_profile": [1, 2]})

    def test_profiles_of_the_wrong_shape_are_rejected_when_loaded(self):
        good = {"xs": [[0, 255]] * 3, "ys": [[0, 255]] * 3, "matrix": np.eye(3).tolist()}
        ColorProfile.from_dict(good)
        for broken in ({**good, "xs": []}, {**good, "xs": [[0, 255]] * 2}, {**good, "matrix": [[1, 0], [0, 1]]},
                       {**good, "ys": [[0, 128, 255]] * 3}, {**good, "xs": [[0]] * 3, "ys": [[0]] * 3},
                       {**good, "matrix": [[float("nan")] * 3] * 3}):
            with self.assertRaises(ValueError):
                ColorProfile.from_dict(broken)

    def test_broken_profile_in_config_is_ignored(self):
        for broken in ({"xs": "kaputt"}, {"xs": [], "ys": [], "matrix": []}):
            app = Ambilight(Config(color_profile=broken), None, SimulatedRoom(fps=30))
            self.assertIsNone(app.colors.profile)


class AdbColorTest(unittest.TestCase):
    def test_color_command_encodes_rgb_as_decimal_int(self):
        sent = []
        tv = AdbTv("192.168.1.77")
        tv.shell = sent.append
        tv.show_color((255, 128, 0))
        tv.show_color((1, 2, 3))
        self.assertTrue(sent[0].endswith("--ei color 16744448"))  # 0xFF8000
        self.assertTrue(sent[1].endswith("--ei color 66051"))  # 0x010203


class FullFlowTest(unittest.TestCase):
    def run_flow(self, matrix=CAM_MATRIX, gamma=CAM_GAMMA):
        room = SimulatedRoom(fps=60, wall=150, distractors=True)
        room.set_response(matrix, gamma)
        tv = FakeTv(room)
        app = Ambilight(Config(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6), None, room, send=False)
        app.start()
        try:
            result = run_color_calibration(app, tv, settle_s=0.1, wake_wait_s=0.0)
            calls = list(tv.calls)  # before the independent check below shows more colors
            # independent check: show colors that were NOT part of the calibration, read what the pipeline makes of them
            fresh = [(200, 100, 150), (60, 160, 90), (230, 190, 160), (250, 140, 40), (130, 130, 200)]
            before, after = [], []
            for rgb in fresh:
                tv.show_color(rgb)
                time.sleep(0.15)
                seen = calibration.measure_screen(app)
                after.append(float(delta_e(app.colors.correct(seen[None]), [rgb])[0]))
                before.append(float(delta_e(
                    np.clip((seen - SIM_BLACK) * 255.0 / (SIM_WHITE - SIM_BLACK), 0, 255)[None], [rgb])[0]))
        finally:
            app.stop()
            app.join(timeout=2)
        return app, calls, result, before, after

    def test_flow_builds_a_profile_that_fixes_a_wrongly_seeing_camera(self):
        app, calls, result, before, after = self.run_flow()
        self.assertTrue(result["applied"], result)
        self.assertLess(result["mean"]["after"], 0.5 * result["mean"]["before"])
        self.assertLess(result["groups"]["Haut"]["after"], 4.0)
        self.assertTrue(app.cfg.color_profile and app.cfg.color_profile_enabled)
        self.assertIsNotNone(app.colors.profile)
        self.assertEqual(1.0, app.cfg.saturation)  # the default boost of 1.25 is switched off with a profile
        self.assertEqual(1.25, result["saturation_reset"])
        self.assertLess(np.mean(after), 0.5 * np.mean(before), (before, after))
        shown = [c for c in calls if c.startswith("color")]
        self.assertEqual(len(PATCHES) + 1, len(shown))  # every reference color + the final white check
        self.assertEqual(["home", "sleep"], calls[-2:])  # TV was off before: back to the home screen, then standby

    def test_background_start_and_double_start(self):
        room = SimulatedRoom(fps=60, wall=150)
        room.set_response(CAM_MATRIX, CAM_GAMMA)
        app = Ambilight(Config(calibration_settle_s=0.1), None, room, send=False)
        tv = FakeTv(room)
        app.start()
        try:
            calibration.start(app, tv, kind="colors")
            with self.assertRaises(CalibrationError):
                calibration.start(app, tv, kind="colors")
            deadline = time.monotonic() + 40
            while app.calibration.get("running") and time.monotonic() < deadline:
                time.sleep(0.1)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertEqual("colors", app.calibration["kind"])
        self.assertTrue(app.calibration["result"]["applied"], app.calibration)

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            calibration.start(Ambilight(Config(), None, SimulatedRoom(fps=30)), FakeTv(SimulatedRoom(fps=30)), kind="x")


# the simulated camera's own black and white (what the pipeline would see without a profile)
SIM_BLACK = camera([[0, 0, 0]])[0]
SIM_WHITE = camera([[255, 255, 255]])[0]


if __name__ == "__main__":
    unittest.main()
