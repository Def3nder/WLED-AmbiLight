"""The LED calibration end to end on a simulated room: a strip that is bluish and non-linear lights the wall around the TV,
the camera measures it, the correction makes white white."""

import os
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402

from ambicam import calibration, ledcal  # noqa: E402
from ambicam.calibration import CalibrationError  # noqa: E402
from ambicam.colorprofile import ColorProfile  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.ledcal import LedModel, chroma_error  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402

LAYOUT = dict(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
# the strip as the wall shows it: bluish white, mixing colours, a curve far from linear
TRUE = LedModel(2.6, np.array([[0.055, 0.011, 0.002],
                               [0.018, 0.090, 0.011],
                               [0.007, 0.022, 0.080]]) * 2.0, np.zeros(3))


class LedWallCamera(SimulatedRoom):
    """A camera that sees the room, and the wall around the TV lit by the strip (the strip's colour as the last WLED packet said)."""

    kind = "sim"

    def __init__(self, model=TRUE, lit=True, **kw):
        super().__init__(fps=60, **kw)
        self.model, self.lit = model, lit
        self.rgb = np.zeros(3)
        tv = np.zeros((864, 1536), np.uint8)
        cv2.fillConvexPoly(tv, SIM_CORNERS.astype(np.int32), 1)
        dist = cv2.distanceTransform(1 - tv, cv2.DIST_L2, 3)
        glow = np.exp(-dist / 90.0) * (1 - tv)  # the light falls off with the distance from the TV
        glow[dist > 240] = 0.0
        ys, xs = np.nonzero(glow)
        self.box = (slice(int(ys.min()), int(ys.max()) + 1), slice(int(xs.min()), int(xs.max()) + 1))  # only this part is recomputed
        self.glow = glow[self.box].astype(np.float32)
        self._lin = ((np.arange(256) / 255.0) ** 2.2).astype(np.float32)
        self._enc_f = (255.0 * (np.arange(8193) / 8192.0) ** (1 / 2.2)).astype(np.float32)
        self._rng = np.random.default_rng(5)

    def read(self):
        frame = super().read()
        if not self.lit or not self.rgb.any():
            return frame
        add = self.model.appearance(self.rgb[None, :])[0].astype(np.float32)  # RGB, linear
        part = self._lin[frame[self.box]] + self.glow[..., None] * add[::-1]  # the frame is BGR
        coded = self._enc_f[np.clip(part * 8192.0 + 0.5, 0, 8192).astype(np.int32)]
        coded += self._rng.normal(0.0, 1.2, coded.shape).astype(np.float32)  # camera noise: it dithers the quantisation, as on a real sensor
        frame[self.box] = np.clip(coded + 0.5, 0, 255).astype(np.uint8)
        return frame


def identity_profile():
    ramp = np.linspace(0.0, 255.0, 18) + np.arange(18) * 1e-3
    d = ColorProfile(np.array([ramp] * 3), np.array([np.linspace(0.0, 255.0, 18)] * 3), np.eye(3)).to_dict()
    return {**d, "conditions": {"camera": "picamera", "exposure_us": 8333, "analogue_gain": 1.0}}


def setup(room=None, profile=True, **cfg_kw):
    room = room or LedWallCamera()
    tv = FakeTv(room)
    kw = dict(corners=SIM_CORNERS.tolist(), tv_adb_host="192.168.1.77", wled_host="192.168.1.50", calibration_settle_s=0.05,
              tv_wake_wait_s=0.0, exposure_settle_s=0.05, exposure_us=8333, color_profile=identity_profile() if profile else {}, **LAYOUT)
    kw.update(cfg_kw)
    app = Ambilight(Config(**kw), None, room, send=True)
    app.tv_factory = lambda: tv
    sent = []

    def fake_send(host, colors, timeout_s=2):
        sent.append(np.array(colors))
        room.rgb = np.array(colors[0], dtype=float)

    app.sender.send = fake_send
    app.start()
    return app, tv, room, sent


class LedCalibrationTest(unittest.TestCase):
    """One calibration run (about 40 s on the simulated room) that all of these look at."""

    @classmethod
    def setUpClass(cls):
        cls._settle = ledcal.LED_SETTLE_S
        ledcal.LED_SETTLE_S = 0.15
        cls.app, cls.tv, cls.room, cls.sent = setup()
        try:
            cls.result = ledcal.run_led_calibration(cls.app, cls.tv, 0.05, 0.0)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        cls.app.join(timeout=2)
        ledcal.LED_SETTLE_S = cls._settle

    def test_it_measures_the_strip_and_makes_white_white(self):
        result = self.result
        self.assertTrue(result["applied"], result)
        self.assertAlmostEqual(TRUE.gamma, result["gamma"], delta=0.35)
        self.assertLess(result["white_cast"][0], 0.8)  # the strip's own white is bluish: red is the weakest channel
        self.assertLess(result["mean"]["after"], 0.3 * result["mean"]["before"])  # of the colours the strip can show
        self.assertLess(result["mean"]["after"], 3.0, result)
        self.assertGreater(result["mean"]["before"], 8.0)
        self.assertTrue(result["outside"], "pure red/green/blue are more saturated than this strip can show")
        # the stored correction, applied to what the strip does: a neutral white, where the strip alone is not
        corr = self.app.led_correction
        self.assertIsNotNone(corr)
        raw = TRUE.appearance(np.array([[255.0, 255.0, 255.0]]))[0]
        shown = TRUE.appearance(corr.apply(np.array([[255.0, 255.0, 255.0]])))[0]
        self.assertGreater(raw.max() / raw.min(), 1.5)
        self.assertLess(shown.max() / shown.min(), 1.08, f"{shown}")
        # skin and gray too
        wanted = np.array([[224.0, 172.0, 105.0], [128.0, 128.0, 128.0], [60.0, 60.0, 60.0]])
        err_before = chroma_error(TRUE.appearance(wanted), corr.target(wanted), corr.scale)
        err_after = chroma_error(TRUE.appearance(corr.apply(wanted)), corr.target(wanted), corr.scale)
        self.assertLess(err_after.mean(), 0.35 * err_before.mean())

    def test_the_tv_was_black_during_the_measurement_and_is_back_afterwards(self):
        calls = self.tv.calls
        self.assertIn(f"show{calibration.PATTERN_BLACK}", calls)  # black on the whole screen, so that it adds no light to the wall
        self.assertNotIn(f"show{calibration.PATTERN_WHITE}", calls)
        self.assertEqual("sleep", calls[-1] if calls[-1] != "hide_overlay" else calls[-2])  # the TV was asleep before: asleep again

    def test_the_strip_showed_only_the_test_colors_meanwhile_and_the_normal_output_is_back_afterwards(self):
        self.assertIsNone(self.app._led_hold)
        self.assertGreater(len(self.sent), 60)
        self.assertTrue(all(p.shape == (self.app.layout.count, 3) for p in self.sent[:20]))
        self.assertTrue(all((p == p[0]).all() for p in self.sent[:20]))  # one colour on all LEDs in every test packet
        # a colour the camera calibration has no business with: all 62 colours (46 + 16 checks) really went out
        distinct = {tuple(int(v) for v in p[0]) for p in self.sent}
        self.assertGreater(len(distinct), 50)

    def test_the_correction_is_part_of_the_output_afterwards(self):
        self.assertIsNotNone(self.app.output.correction)
        out = self.app.output.apply(np.full((self.app.layout.count, 3), 255.0), True)
        self.assertLess(int(out.min()), 250)  # white is no longer three full channels: the strip's blue is held back
        self.assertEqual(round(255 * self.app.output.brightness), int(out.max()))  # the strongest channel is at the full brightness setting

    def test_the_report_has_what_the_page_shows(self):
        result = self.result
        for key in ("gamma", "white_cast", "white_loss", "mean", "max", "exposure_us", "halo_pixels", "warnings", "patches", "outside"):
            self.assertIn(key, result)
        self.assertGreaterEqual(result["white_loss"], 0.0)
        self.assertGreater(len(result["patches"]), 8)
        p = result["patches"][0]
        for key in ("name", "sent", "wall", "corrected_sent", "wall_corrected", "target", "error_before", "error_after", "reachable"):
            self.assertIn(key, p)
        stored = self.app.cfg.led_profile
        self.assertEqual(result["patches"], stored["patches"])
        self.assertIn("matrix", stored)
        self.assertEqual([], result["warnings"][:0] or [w for w in result["warnings"] if "Raumlicht" in w])  # no drift in a still room


class JudgeTest(unittest.TestCase):
    def test_a_correction_that_is_not_better_is_not_taken_over(self):
        b, a, ok = ledcal.judge([10.0, 12.0, 30.0], [11.0, 12.0, 28.0], [True, True, False])
        self.assertFalse(ok)  # 11.5 against 11.0 is no gain
        self.assertEqual([10.0, 12.0], list(b))
        self.assertEqual([11.0, 12.0], list(a))

    def test_a_clearly_better_one_is_taken_over_and_colors_out_of_reach_do_not_count(self):
        _, _, ok = ledcal.judge([10.0, 12.0, 80.0], [2.0, 3.0, 90.0], [True, True, False])
        self.assertTrue(ok)  # the unreachable third one is worse, but nothing can be done about it

    def test_nothing_reachable_means_the_measurement_is_useless(self):
        with self.assertRaises(ledcal.LedFitError):
            ledcal.judge([10.0], [2.0], [False])


class RefusalTest(unittest.TestCase):
    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def attempt(self, **kw):
        room = kw.pop("room", None)
        self.app, tv, _, _ = setup(room=room, **kw)
        with self.assertRaises(CalibrationError) as cm:
            ledcal.run_led_calibration(self.app, tv, 0.05, 0.0)
        self.assertIsNone(self.app._led_hold, "the strip must not stay in test mode")
        return str(cm.exception)

    def test_without_a_wled_address(self):
        self.assertIn("WLED-Adresse", self.attempt(wled_host=""))

    def test_without_corners(self):
        self.assertIn("ecken", self.attempt(corners=[]))

    def test_without_a_colour_profile_the_camera_is_not_trusted(self):
        self.assertIn("Farben automatisch kalibrieren", self.attempt(profile=False))

    def test_a_broken_colour_profile_says_so(self):
        self.assertIn("Farbprofil", self.attempt(color_profile={"xs": [1]}))

    def test_when_the_wall_does_not_light_up(self):
        old = ledcal.LED_SETTLE_S
        ledcal.LED_SETTLE_S = 0.05
        try:
            msg = self.attempt(room=LedWallCamera(lit=False))
        finally:
            ledcal.LED_SETTLE_S = old
        self.assertIn("nicht zu sehen", msg)


if __name__ == "__main__":
    unittest.main()
