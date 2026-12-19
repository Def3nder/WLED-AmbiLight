"""The color profile and the camera settings: remembering them, warning about a difference, taking off the black of the screen
before the profile, evening out a different exposure, and gain that fades out in the dark."""

import json
import os
import sys
import unittest
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402
from test_colorprofile import CAM_GAMMA, CAM_MATRIX  # noqa: E402

from ambicam.calibration import run_color_calibration  # noqa: E402
from ambicam.colorprofile import ColorProfile, make_stored  # noqa: E402
from ambicam.colors import LUMA, ColorPipeline  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.profilecheck import (EXPOSURE_TOLERANCE, GAMMA, capture_conditions, check_profile,  # noqa: E402
                                  exposure_scale, profile_black)
from ambicam.sources import SimulatedRoom, StillSource  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
LAYOUT = dict(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)

# the gray ramp of the real profile of the user: what the camera saw of the TV's gray 0, 16, 32 … 255 (camera values)
GRAY_SENT = [0, 16, 32, 48, 64, 96, 128, 160, 192, 224, 255]
GRAY_G = [0.0, 1.7, 8.2, 17.6, 28.5, 51.3, 75.6, 102.0, 129.4, 153.4, 165.9]


def ramp_profile():
    """A profile that only follows these gray curves in all three channels (identity matrix)."""
    xs = [GRAY_G] * 3
    return ColorProfile(np.array(xs) + np.arange(len(GRAY_G)) * 1e-3, np.array([GRAY_SENT] * 3, float), np.eye(3))


def stored_with(conditions=None, black=(0.0, 0.0, 0.5)):
    profile = ramp_profile()
    stored = {"version": 1, "created": 1, **profile.to_dict(), "summary": {},
              "patches": [{"name": "Schwarz", "measured": list(black)}, {"name": "Weiß", "measured": [80.7, 165.9, 245.8]}]}
    if conditions is not None:
        stored["conditions"] = conditions
    return stored


def cfg_with(conditions, **kw):
    return Config(color_profile=stored_with(conditions), **kw)


NOW = dict(camera="picamera", exposure_us=4000, analogue_gain=1.123, colour_gains=[1.531, 2.801])
THEN = dict(camera="picamera", exposure_us=1429, analogue_gain=1.123, colour_gains=[1.531, 2.801])


class DarkReferenceTest(unittest.TestCase):
    """The reference colors for dark scenes: the dark end of the profile is measured, not guessed."""

    def test_the_gray_ramp_is_dense_in_the_dark(self):
        from ambicam.colorprofile import GRAY, PATCHES

        steps = [PATCHES[i].rgb[0] for i in GRAY]
        self.assertEqual(steps, sorted(steps), "the ramp runs from dark to bright")
        self.assertEqual(0, steps[0])
        self.assertEqual(255, steps[-1])
        for dark in (8, 16, 24, 32):
            self.assertIn(dark, steps)
        self.assertGreaterEqual(sum(1 for s in steps if 0 < s <= 32), 4)

    def test_the_night_colors(self):
        from ambicam.colorprofile import PATCHES

        night = [p for p in PATCHES if p.group == "Nacht"]
        self.assertGreaterEqual(len(night), 8)
        names = {p.name for p in night}
        for name in ("Glut hell", "Glut", "Glut dunkel", "Nachtblau"):
            self.assertIn(name, names)
        self.assertTrue(all(max(p.rgb) <= 160 for p in night), "all of them dark")
        self.assertTrue(all(p.weight > 1.0 for p in night), "weighted up: this is the weak end of the profile")
        glow = [p for p in night if p.name.startswith("Glut")]
        self.assertTrue(all(p.rgb[0] > p.rgb[1] > p.rgb[2] for p in glow), "fire colors: red > green > blue")
        self.assertEqual(len(PATCHES), len({p.rgb for p in PATCHES}), "no color twice")
        self.assertEqual(len(PATCHES), len({p.name for p in PATCHES}), "no name twice (the table is shown by name)")

    def test_the_report_has_a_group_for_them_and_the_fit_predicts_unseen_dark_colors(self):
        from ambicam.colorprofile import GRAY, PATCHES, build_profile, delta_e

        floor = np.array([3.0, 5.0, 14.0])  # a camera whose dark screen carries a blue cast

        def cam(rgb):
            x = (np.asarray(rgb, float) / 255.0) ** CAM_GAMMA
            return np.clip(x @ CAM_MATRIX.T * 255.0 * 0.92 + floor, 0, 255)

        sent = np.array([p.rgb for p in PATCHES], float)
        profile, report = build_profile(cam(sent))
        self.assertIsNotNone(profile)
        self.assertIn("Nacht", report["groups"])
        self.assertLess(report["groups"]["Nacht"]["after"], 0.5 * report["groups"]["Nacht"]["before"])
        unseen = np.array([(110, 50, 12), (70, 32, 8), (40, 18, 4), (50, 30, 20), (30, 20, 40), (84, 60, 40), (24, 36, 20)], float)
        error = delta_e(profile.apply(cam(unseen)), unseen)
        self.assertLess(error.mean(), 2.0, error)  # the colors were not among the reference colors
        black, white = cam(sent)[GRAY[0]], cam(sent)[GRAY[-1]]
        simple = delta_e(np.clip((cam(unseen) - black) * 255.0 / (white - black), 0, 255), unseen)
        self.assertLess(error.mean(), 0.5 * simple.mean())

    def test_the_page_shows_the_group_in_its_summaries(self):
        with open(STATIC, encoding="utf-8") as f:
            html = f.read()
        self.assertEqual(2, html.count('(g["Nacht"] ?'), "in the summary of the profile and in the result of a calibration")
        self.assertIn("dunkle Szenen", html)


class ConditionsTest(unittest.TestCase):
    def test_what_is_remembered_for_the_pi_camera_and_for_a_webcam(self):
        pi = capture_conditions(Config(camera="picamera", exposure_us=4000, analogue_gain=1.5, colour_gains=[1.8, 1.6]))
        self.assertEqual({"camera": "picamera", "exposure_us": 4000, "analogue_gain": 1.5, "colour_gains": [1.8, 1.6],
                          "sensor_hdr": False}, pi)
        usb = capture_conditions(Config(camera="usb", exposure_us=8333, usb_gain=64, usb_white_balance_k=3200))
        self.assertEqual({"camera": "usb", "exposure_us": 8333, "usb_gain": 64, "usb_white_balance_k": 3200}, usb)
        json.dumps(pi), json.dumps(usb)  # it goes into config.calibration.json

    def test_make_stored_keeps_them_and_works_without(self):
        class P:
            def to_dict(self):
                return {"xs": [], "ys": [], "matrix": []}

        report = {"mean": 1, "max": 2, "groups": {}, "worst": [], "warnings": [], "patches": []}
        self.assertEqual(THEN, make_stored(P(), report, THEN)["conditions"])
        self.assertNotIn("conditions", make_stored(P(), report))

    def test_a_color_calibration_stamps_the_settings_it_ran_with(self):
        room = SimulatedRoom(fps=60, wall=150, distractors=True)
        room.set_response(CAM_MATRIX, CAM_GAMMA)
        app = Ambilight(Config(exposure_us=4000, analogue_gain=1.2, colour_gains=[1.6, 2.0], **LAYOUT), None, room, send=False)
        app.start()
        try:
            result = run_color_calibration(app, FakeTv(room), settle_s=0.1, wake_wait_s=0.0)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertTrue(result["applied"], result)
        self.assertEqual({"camera": "picamera", "exposure_us": 4000, "analogue_gain": 1.2, "colour_gains": [1.6, 2.0],
                          "sensor_hdr": False}, app.cfg.color_profile["conditions"])
        self.assertEqual("ok", app.profile_check["state"])  # and so it fits right after the calibration
        app.update_config({"exposure_us": 12000})
        self.assertEqual("mismatch", app.profile_check["state"])  # but not after the exposure was changed


class CheckTest(unittest.TestCase):
    def test_no_profile_nothing_to_check(self):
        self.assertEqual("none", check_profile(Config())["state"])

    def test_an_old_profile_without_the_settings_is_unknown_and_says_so(self):
        c = check_profile(cfg_with(None, **{k: v for k, v in NOW.items() if k != "camera"}))
        self.assertEqual("unknown", c["state"])
        self.assertIsNone(c["ratio"])
        self.assertIn("kennt seine Belichtung nicht", c["messages"][0])

    def test_the_exposure_can_be_entered_for_a_profile_that_does_not_know_it(self):
        c = check_profile(cfg_with(None, profile_exposure_us=1429, exposure_us=4000, analogue_gain=1.123))
        self.assertEqual("mismatch", c["state"])
        self.assertAlmostEqual(4000 / 1429, c["ratio"], places=2)
        self.assertIn("1/700 s", c["messages"][0])
        self.assertIn("1/250 s", c["messages"][0])
        self.assertIn("eingetragen", c["messages"][0])
        self.assertEqual("ok", check_profile(cfg_with(None, profile_exposure_us=4000, exposure_us=4000))["state"])

    def test_the_users_case_is_a_mismatch_with_the_numbers_in_the_message(self):
        c = check_profile(cfg_with(THEN, **NOW))
        self.assertEqual("mismatch", c["state"])
        self.assertAlmostEqual(2.8, c["ratio"], places=1)
        text = " ".join(c["messages"])
        self.assertIn("1/700 s", text)
        self.assertIn("1/250 s", text)
        self.assertIn("2.8× so viel Licht", text)

    def test_the_same_settings_are_fine(self):
        self.assertEqual("ok", check_profile(cfg_with(NOW, **NOW))["state"])

    def test_small_differences_are_tolerated_big_ones_are_not(self):
        base = dict(NOW)
        ok = check_profile(cfg_with(dict(base, exposure_us=int(4000 / (EXPOSURE_TOLERANCE - 0.02))), **base))
        bad = check_profile(cfg_with(dict(base, exposure_us=int(4000 / (EXPOSURE_TOLERANCE + 0.05))), **base))
        self.assertEqual(("ok", "mismatch"), (ok["state"], bad["state"]))

    def test_less_light_now_is_reported_too(self):
        c = check_profile(cfg_with(dict(NOW, exposure_us=12000), **NOW))
        self.assertEqual("mismatch", c["state"])
        self.assertIn("weniger Licht", c["messages"][0])

    def test_the_analogue_gain_counts_with_the_exposure(self):
        """Twice the exposure at half the gain is the same sensitivity: no warning."""
        c = check_profile(cfg_with(dict(NOW, exposure_us=2000, analogue_gain=2.246), **NOW))
        self.assertEqual("ok", c["state"], c)

    def test_a_changed_white_balance_of_the_camera_is_reported(self):
        c = check_profile(cfg_with(dict(NOW, colour_gains=[3.1, 1.9]), **NOW))
        self.assertEqual("mismatch", c["state"])
        self.assertTrue(any("Weißabgleich" in m for m in c["messages"]), c["messages"])

    def test_another_camera_is_reported(self):
        c = check_profile(cfg_with(dict(NOW, camera="usb"), **NOW))
        self.assertEqual("mismatch", c["state"])
        self.assertTrue(any("anderen Kamera" in m for m in c["messages"]))

    def test_webcam_gain_and_temperature(self):
        cond = dict(camera="usb", exposure_us=8333, usb_gain=64, usb_white_balance_k=3200)
        same = check_profile(cfg_with(cond, camera="usb", exposure_us=8333, usb_gain=64, usb_white_balance_k=3200))
        gain = check_profile(cfg_with(cond, camera="usb", exposure_us=8333, usb_gain=128, usb_white_balance_k=3200))
        self.assertEqual(("ok", "mismatch"), (same["state"], gain["state"]))
        self.assertTrue(any("USB-Verstärkung" in m for m in gain["messages"]))


class ScaleAndBlackTest(unittest.TestCase):
    def test_the_scale_that_evens_out_the_exposure(self):
        self.assertAlmostEqual((1 / 2.8) ** (1 / GAMMA), exposure_scale({"ratio": 2.8}), places=6)
        self.assertAlmostEqual(0.63, exposure_scale({"ratio": 2.8}), places=2)
        self.assertEqual(1.0, exposure_scale({"ratio": 1.0}))
        self.assertGreater(exposure_scale({"ratio": 0.5}), 1.0)
        self.assertEqual(1.0, exposure_scale({"ratio": None}))
        self.assertEqual(1.0, exposure_scale({}))
        self.assertLessEqual(exposure_scale({"ratio": 1e9}), 1.0)
        self.assertGreaterEqual(exposure_scale({"ratio": 1e9}), 0.1)  # limited

    def test_the_black_patch_of_the_profile(self):
        np.testing.assert_array_equal([0.0, 0.0, 0.5], profile_black(stored_with(black=(0.0, 0.0, 0.5))))
        np.testing.assert_array_equal([0, 0, 0], profile_black({"patches": [{"name": "Rot", "measured": [1, 2, 3]}]}))
        np.testing.assert_array_equal([0, 0, 0], profile_black({}))

    def test_the_floor_of_the_users_dark_scene_is_the_black_the_profile_did_not_subtract(self):
        """The real case: the measured black of the camera is G 1.5 (it was 0 when the profile was made). The profile's gray
        curve turns raw G 1.5 into TV gray 14, and the color gain 3 makes 43 of it: the olive floor in the dark parts."""
        profile = ramp_profile()
        black_now = (0.0, 1.5, 0.0)
        without = ColorPipeline(black_now, profile=profile, saturation=1.0, black_threshold=0, gain=3.0,
                                profile_black=(0, 0, 0.5), subtract_black=False).correct(np.array([black_now]))[0]
        with_ = ColorPipeline(black_now, profile=profile, saturation=1.0, black_threshold=0, gain=3.0,
                              profile_black=(0, 0, 0.5), subtract_black=True).correct(np.array([black_now]))[0]
        self.assertAlmostEqual(43.0, without[1], delta=3.0)  # the floor of the example
        np.testing.assert_allclose(with_, [0, 0, 0], atol=1e-6)  # gone

    def test_only_the_excess_over_the_black_of_the_profile_is_taken_off(self):
        profile = ramp_profile()
        pipe = ColorPipeline((0.0, 1.5, 0.0), profile=profile, black_threshold=0, saturation=1.0,
                             profile_black=(0.0, 0.4, 0.0), subtract_black=True)
        np.testing.assert_allclose(pipe.black_excess, [0.0, 1.1, 0.0])
        same = ColorPipeline((0.0, 0.4, 0.0), profile=profile, profile_black=(0.0, 0.4, 0.0), subtract_black=True)
        np.testing.assert_array_equal(same.black_excess, [0, 0, 0])  # measured under the conditions of the profile: nothing
        less = ColorPipeline((0.0, 0.1, 0.0), profile=profile, profile_black=(0.0, 0.4, 0.0), subtract_black=True)
        np.testing.assert_array_equal(less.black_excess, [0, 0, 0])  # never negative

    def test_bright_colors_barely_change_and_nothing_goes_negative(self):
        profile = ramp_profile()
        raw = np.array([[10.0, 100.0, 5.0], [0.0, 0.0, 0.0], [40.0, 160.0, 150.0]])
        a = ColorPipeline((0, 1.5, 0), profile=profile, saturation=1.0, black_threshold=0, profile_black=(0, 0, 0.5),
                          subtract_black=False).correct(raw)
        b = ColorPipeline((0, 1.5, 0), profile=profile, saturation=1.0, black_threshold=0, profile_black=(0, 0, 0.5),
                          subtract_black=True).correct(raw)
        self.assertTrue(np.all(b >= 0))
        np.testing.assert_allclose(b[2], a[2], atol=18.0)   # a bright color moves by the amount of the black only
        np.testing.assert_allclose(b[1], [0, 0, 0], atol=1e-9)

    def test_off_means_off_and_no_profile_means_no_effect(self):
        raw = np.array([[10.0, 1.5, 5.0]])
        self.assertTrue(np.array_equal(
            ColorPipeline((0, 1.5, 0), profile=ramp_profile(), subtract_black=False).correct(raw),
            ColorPipeline((0, 1.5, 0), profile=ramp_profile()).correct(raw)))
        no_profile = ColorPipeline((0, 1.5, 0), subtract_black=True)
        np.testing.assert_array_equal(no_profile.black_excess, [0, 0, 0])

    def test_the_exposure_scale_is_applied_to_the_values_and_to_the_black(self):
        profile = ramp_profile()
        pipe = ColorPipeline((0.0, 3.0, 0.0), profile=profile, black_threshold=0, saturation=1.0, input_scale=0.5,
                             profile_black=(0, 0, 0), subtract_black=True)
        np.testing.assert_allclose(pipe.black_excess, [0, 1.5, 0])  # black x scale
        plain = ColorPipeline(profile=profile, black_threshold=0, saturation=1.0).correct(np.array([[20.0, 30.0, 40.0]]))
        halved = ColorPipeline(profile=profile, black_threshold=0, saturation=1.0, input_scale=0.5).correct(
            np.array([[40.0, 60.0, 80.0]]))
        np.testing.assert_allclose(halved, plain)


class DarkFadeTest(unittest.TestCase):
    @staticmethod
    def out(*colors, **kw):
        kw.setdefault("saturation", 1.0)
        return ColorPipeline(black_threshold=0, **kw).correct(np.array(colors, dtype=float))

    def test_knee_zero_is_exactly_the_old_behaviour(self):
        rng = np.random.default_rng(5)
        x = rng.uniform(0, 255, (80, 3))
        for kw in (dict(gain=3.0), dict(gain=2.0, saturation=1.4), dict(gain=1.5, saturation=1.2, vibrance=1.6)):
            np.testing.assert_array_equal(self.out(*x, gain_knee=0.0, **kw), self.out(*x, **kw))

    def test_bright_colors_get_the_full_gain_dark_ones_hardly_any(self):
        bright = np.array([60.0, 36.0, 12.0])    # largest channel 60 = the knee
        dark = np.array([12.0, 7.0, 2.0])        # largest channel 12: far below
        out_bright, out_dark = self.out(bright, dark, gain=3.0, gain_knee=60.0)
        np.testing.assert_allclose(out_bright, bright * 3.0, atol=1e-9)
        factor = out_dark[0] / dark[0]
        self.assertLess(factor, 1.1, "a dark color is hardly amplified")
        self.assertGreater(factor, 0.99)

    def test_the_hue_of_the_amplified_color_is_kept(self):
        color = np.array([40.0, 22.0, 6.0])
        out = self.out(color, gain=3.0, gain_knee=60.0)[0]
        np.testing.assert_allclose(out / out.max(), color / color.max(), atol=1e-9)

    def test_the_brighter_the_more_it_is_amplified_and_the_result_never_gets_darker(self):
        peaks = np.arange(1, 256, dtype=float)
        base = np.array([1.0, 0.55, 0.15])
        colors = peaks[:, None] * base
        out = self.out(*colors, gain=3.0, gain_knee=80.0)
        factor = out.max(axis=1) / peaks
        self.assertTrue(np.all(np.diff(factor[:80]) >= -1e-9), "the factor rises up to the knee (80), and is 3 from there")
        np.testing.assert_allclose(factor[79:84], 3.0, atol=1e-9)
        self.assertTrue(np.all(np.diff(out.max(axis=1)) >= -1e-9), "a brighter input is never shown darker")
        self.assertTrue(np.all(out >= colors - 1e-9))

    def test_saturation_and_vibrance_fade_out_in_the_dark_too(self):
        dark = np.array([14.0, 9.0, 5.0])
        bright = np.array([140.0, 90.0, 50.0])
        plain = self.out(dark, bright, saturation=2.0, vibrance=2.0)
        faded = self.out(dark, bright, saturation=2.0, vibrance=2.0, gain_knee=60.0)
        np.testing.assert_allclose(faded[1], plain[1], atol=1e-9)  # bright: the same
        chroma = lambda v: np.ptp(v - (v @ LUMA))  # noqa: E731
        added_plain, added_faded = chroma(plain[0]) - chroma(dark), chroma(faded[0]) - chroma(dark)
        self.assertGreater(added_plain, 5.0, "setup: without the fade-out the dark color gets a lot more chroma")
        self.assertLess(added_faded, 0.1 * added_plain)  # with it hardly any

    def test_the_noise_of_a_blue_cast_in_the_dark_is_not_made_bigger(self):
        """The reason for it all: a plain gain of 3 makes 4 counts of blue noise 12, which is above the black threshold."""
        noisy = np.array([[0.0, 0.0, 4.0]])
        plain = ColorPipeline(saturation=1.0, black_threshold=12.0, gain=3.0).correct(noisy)
        faded = ColorPipeline(saturation=1.0, black_threshold=12.0, gain=3.0, gain_knee=60.0).correct(noisy)
        self.assertGreater(plain[0, 2], 11.9)   # 12 survives the threshold ... (>= 12)
        self.assertLess(faded[0, 2], 5.0)       # ... but now it is 4 and goes dark
        self.assertEqual(0.0, faded[0, 2] if faded[0, 2] < 12.0 else -1)

    def test_no_leds_and_tiny_knees_do_not_crash(self):
        self.assertEqual((0, 3), ColorPipeline(gain=2.0, gain_knee=60.0).correct(np.zeros((0, 3))).shape)
        out = self.out([5.0, 5.0, 5.0], gain=3.0, gain_knee=0.5)
        self.assertTrue(np.all(np.isfinite(out)))


class PipelineTest(unittest.TestCase):
    def make(self, conditions, **kw):
        cfg = Config(color_profile=stored_with(conditions), **{**NOW, **kw}, **LAYOUT)
        return Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)

    def test_defaults(self):
        c = Config()
        self.assertEqual((0.0, True, False, 0), (c.gain_knee, c.profile_black_subtract, c.exposure_compensation,
                                                  c.profile_exposure_us))
        self.assertIn("gain_knee", c.settings_dict())
        self.assertNotIn("gain_knee", c.calibration_dict())

    def test_status_tells_the_check_and_follows_changes_of_the_camera_settings(self):
        app = self.make(THEN)
        pc = app.status()["profile_check"]
        self.assertEqual("mismatch", pc["state"])
        self.assertAlmostEqual(2.8, pc["ratio"], places=1)
        self.assertEqual(1.0, pc["scale"])  # compensation is off
        app.update_config({"exposure_us": 1429})
        self.assertEqual("ok", app.status()["profile_check"]["state"])
        app.update_config({"colour_gains": [3.1, 1.9]})  # the white balance of the camera was done again
        self.assertEqual("mismatch", app.status()["profile_check"]["state"])

    def test_the_compensation_is_off_by_default_and_works_when_switched_on(self):
        app = self.make(THEN)
        self.assertEqual(1.0, app.colors.input_scale)
        app.update_config({"exposure_compensation": True})
        self.assertAlmostEqual(exposure_scale({"ratio": 4000 / 1429}), app.colors.input_scale, places=6)
        self.assertAlmostEqual(app.colors.input_scale, app.status()["profile_check"]["scale"], places=3)  # shown rounded
        app.update_config({"exposure_us": 1429})
        self.assertAlmostEqual(1.0, app.colors.input_scale, places=6)  # nothing to even out any more

    def test_black_is_taken_off_before_the_profile_when_there_is_a_profile(self):
        app = self.make(NOW, black_level_rgb=[0.0, 1.5, 0.0])
        self.assertEqual([0.0, 1.5, 0.0], app.status()["profile_check"]["black_excess"])
        app.update_config({"profile_black_subtract": False})
        self.assertEqual([0.0, 0.0, 0.0], app.status()["profile_check"]["black_excess"])

    def test_the_knee_reaches_the_color_pipeline(self):
        app = self.make(NOW, gain_knee=60.0)
        self.assertEqual(60.0, app.colors.gain_knee)

    def test_the_profile_endpoint_tells_the_settings_and_the_check(self):
        from ambicam.web import serve

        app = self.make(THEN)
        server = serve(app, "127.0.0.1", 0)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/color-profile", timeout=10) as r:
                body = json.load(r)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(THEN, body["conditions"])
        self.assertEqual("mismatch", body["check"]["state"])


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, color_profile=stored_with(THEN),
                     **NOW, **LAYOUT)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/camera_enabled" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def test_the_slider(self):
        e = json.loads(self.broker.retained["homeassistant/number/ambicam/gain_knee/config"])
        self.assertEqual("Verstärkung ab Helligkeit", e["name"])
        self.assertEqual((0, 100.0, 5.0, "slider"), (e["min"], e["max"], e["step"], e["mode"]))
        self.assertNotIn("entity_category", e)  # under "Steuerung"
        self.assertEqual("0", self.broker.retained["ambicam/state/gain_knee"])

    def test_commands_snap_to_steps_and_clamp(self):
        for sent, stored in [("60", 60.0), ("62", 60.0), ("63", 65.0), ("250", 100.0), ("-9", 0.0), ("0", 0.0)]:
            self.broker.inject("ambicam/set/gain_knee", sent)
            self.assertTrue(self.broker.wait_for(lambda b: abs(self.app.cfg.gain_knee - stored) < 1e-9),
                            f"{sent} → {self.app.cfg.gain_knee}, expected {stored}")
            self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/gain_knee") == str(int(stored))))

    def test_the_sensor_says_when_the_profile_does_not_fit(self):
        e = json.loads(self.broker.retained["homeassistant/binary_sensor/ambicam/profile_mismatch/config"])
        self.assertEqual(("Farbprofil passt nicht", "problem", "diagnostic"),
                         (e["name"], e["device_class"], e["entity_category"]))
        self.bridge.publish_sensors()
        self.assertTrue(self.broker.wait_for(lambda b: any(
            t == "ambicam/state/profile_mismatch" and p == "ON" for t, p, _ in b.published)))
        self.app.update_config({"exposure_us": 1429})
        self.bridge.publish_sensors()
        self.assertTrue(self.broker.wait_for(lambda b: [p for t, p, _ in b.published
                                                        if t == "ambicam/state/profile_mismatch"][-1] == "OFF"))


class PageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(STATIC, encoding="utf-8") as f:
            cls.html = f.read()

    def test_the_fields(self):
        for needle in ('name="gain_knee" type="number" step="5" min="0" max="100"', 'name="profile_black_subtract"',
                       'name="exposure_compensation"', 'name="profile_exposure_us" type="number"'):
            self.assertIn(needle, self.html)

    def test_the_warning_chip_and_the_text_at_the_profile(self):
        self.assertIn('id="profileChip"', self.html)
        self.assertIn('chip.hidden = pc.state !== "mismatch"', self.html)
        self.assertIn("ACHTUNG", self.html)  # in the summary of the profile
        self.assertIn("status.profile_check", self.html)


if __name__ == "__main__":
    unittest.main()
