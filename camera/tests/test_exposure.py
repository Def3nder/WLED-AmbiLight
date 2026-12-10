"""Exposure/gain optimization, pastel check and the TV color rows, against a camera whose picture really depends on
exposure time and gain (and that rolls off highlights and clips at 255)."""

import json
import os
import sys
import unittest
import urllib.error
import urllib.request
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402

from ambicam import calibration, exposure  # noqa: E402
from ambicam.calibration import CalibrationError  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.exposure import PANEL_US, PASTELS, quantize_exposure  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402
from ambicam.web import serve  # noqa: E402


class ExposureCamera(SimulatedRoom):
    """picture = TV · brightness · (exposure / 1/120 s) · gain, with a highlight roll-off above `knee`, clipped at 255.

    kind "pi": gain 1..16 multiplies directly. kind "usb": gain 0..255 gives a factor of 1 + gain/64.
    """

    supports_controls = True

    def __init__(self, kind="pi", tv_brightness=4.0, knee=None, shoulder=False, **kw):
        super().__init__(**kw)
        self.kind = kind
        self.gain_key = "analogue_gain" if kind == "pi" else "usb_gain"
        self.tv_brightness = tv_brightness
        self.knee = knee
        self.shoulder = shoulder
        self.exposure_us = 8333
        self.gain = 1.0 if kind == "pi" else 0.0
        self.applied = []

    def gain_range(self):
        return (1.0, 16.0) if self.kind == "pi" else (0.0, 255.0)

    def apply_controls(self, cfg):
        self.exposure_us = cfg.exposure_us
        self.gain = getattr(cfg, self.gain_key)
        self.applied.append((cfg.exposure_us, self.gain))

    def read(self):
        frame = super().read().astype(np.float32)
        factor = self.gain if self.kind == "pi" else 1.0 + self.gain / 64.0
        x = frame * self.tv_brightness * (self.exposure_us / 8333.0) * factor
        if self.knee:
            over = x > self.knee
            x[over] = self.knee + (x[over] - self.knee) * 0.5
        if self.shoulder:
            x = 255.0 * np.tanh(x / 255.0)
        return np.clip(x, 0, 255).astype(np.uint8)


def setup(kind="pi", tv_brightness=4.0, knee=None, shoulder=False, exposure_us=8333, **cfg_kw):
    room = ExposureCamera(kind=kind, tv_brightness=tv_brightness, knee=knee, shoulder=shoulder, fps=60, wall=40)
    room.exposure_us = exposure_us
    tv = FakeTv(room)
    cfg = Config(corners=SIM_CORNERS.tolist(), tv_adb_host="192.168.1.77", exposure_us=exposure_us,
                 exposure_settle_s=0.05, calibration_settle_s=0.1, tv_wake_wait_s=0.0, fps=60, usb_fps=30,
                 leds_top=10, leds_right=6, leds_bottom=10, leds_left=6, **cfg_kw)
    app = Ambilight(cfg, None, room, send=False)
    app.tv_factory = lambda: tv
    app.start()
    return app, tv, room


class QuantizeTest(unittest.TestCase):
    def test_free_below_one_panel_refresh_whole_multiples_above(self):
        self.assertEqual(5000, quantize_exposure(5000, 33333))
        self.assertEqual(500, quantize_exposure(480, 33333))
        self.assertEqual(8300, quantize_exposure(9000, 33333))  # 1/120 s, in the camera's 100 µs unit
        self.assertEqual(16700, quantize_exposure(13000, 33333))  # 2/120 s
        self.assertEqual(25000, quantize_exposure(23000, 33333))  # 3/120 s

    def test_never_longer_than_a_frame_and_never_below_the_minimum(self):
        self.assertEqual(16600, quantize_exposure(60000, 1e6 / 60))
        self.assertEqual(33300, quantize_exposure(60000, 1e6 / 30))
        self.assertEqual(200, quantize_exposure(1, 33333))
        self.assertLessEqual(quantize_exposure(1e6, 1e6 / 60), 1e6 / 60)


class OptimizeTest(unittest.TestCase):
    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def hold_flags_during_run(self):
        seen = []
        original = self.app.smoother.set_target.__func__
        app = self.app

        def spy(smoother, colors, now):
            seen.append(app._exposure_boost)
            return original(smoother, colors, now)

        return seen, mock.patch("ambicam.smoothing.Smoother.set_target", spy)

    def test_bright_hdr_tv_gets_a_short_exposure_and_minimum_gain(self):
        self.app, tv, room = setup(tv_brightness=4.0)  # at 1/120 s the white is far beyond 255
        before = self.app.cfg.exposure_us
        result = exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        chosen = result["chosen"]
        self.assertTrue(result["applied"])
        self.assertLess(chosen["exposure_us"], 3000)
        self.assertEqual(1.0, chosen["gain"])  # exposure alone was enough: the lowest gain, less noise than the 2.0 before
        self.assertLess(abs(max(chosen["white"]) - chosen["target"]), 9)
        self.assertEqual(chosen["exposure_us"], self.app.cfg.exposure_us)  # applied and saved
        self.assertEqual(before, result["previous"]["exposure_us"])
        self.assertEqual(3, len(result["candidates"]))
        self.assertFalse(any(c["clipped"] for c in result["candidates"]))

    def test_dim_tv_gets_the_longest_exposure_and_then_more_gain(self):
        self.app, tv, room = setup(kind="usb", tv_brightness=0.15, exposure_us=8333)
        result = exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        chosen = result["chosen"]
        self.assertGreaterEqual(chosen["exposure_us"], 25000)  # as long as a 30 fps frame allows
        self.assertLessEqual(chosen["exposure_us"], 33300)
        self.assertGreater(chosen["gain"], 0)  # exposure was not enough
        self.assertLess(abs(max(chosen["white"]) - chosen["target"]), 12)
        self.assertEqual(chosen["gain"], self.app.cfg.usb_gain)  # the right setting name for a webcam
        self.assertEqual(float(int(chosen["gain"])), chosen["gain"])  # a webcam takes whole numbers

    def test_a_tv_too_bright_for_the_camera_is_reported_and_nothing_is_changed(self):
        self.app, tv, room = setup(tv_brightness=800.0)
        with self.assertRaises(CalibrationError) as ctx:
            exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        self.assertIn("überstrahlt", str(ctx.exception))
        self.assertEqual(8333, self.app.cfg.exposure_us)
        self.assertEqual((8333, 2.0), room.applied[-1])  # the camera is back at its saved settings

    def choice_rule_holds(self, result):
        ratios = {c["target"]: c["pastel_ratio"] for c in result["candidates"]}
        best = max(ratios.values())
        self.assertEqual(min(t for t, r in ratios.items() if r >= best - 0.03), result["chosen"]["target"], ratios)
        self.assertEqual(result["pastel_ratio"], ratios[result["chosen"]["target"]])
        self.assertEqual(len(PASTELS), len(result["pastel"]))
        return ratios

    def test_pastels_decide_between_the_targets_when_a_brighter_white_separates_them_better(self):
        # compression above a fixed knee: relative to white the effect gets smaller the brighter white is
        self.app, tv, room = setup(tv_brightness=4.0, knee=120.0)
        result = exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        ratios = self.choice_rule_holds(result)
        self.assertGreater(ratios[230], ratios[190] + 0.03, ratios)
        self.assertGreater(result["chosen"]["target"], 190)  # not simply the lowest

    def test_pastels_decide_between_the_targets_when_a_brighter_white_flattens_them(self):
        # a soft shoulder towards 255: the brighter white, the closer together the bright channels get squeezed
        self.app, tv, room = setup(tv_brightness=4.0, shoulder=True)
        result = exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        ratios = self.choice_rule_holds(result)
        self.assertGreater(ratios[190], ratios[230] + 0.03, ratios)
        self.assertEqual(190, result["chosen"]["target"])

    def test_leds_do_not_follow_the_probing_and_the_tv_is_put_back(self):
        self.app, tv, room = setup(tv_brightness=4.0)
        spy, patched = self.hold_flags_during_run()
        with patched:
            exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        self.assertNotIn(True, spy)  # no over-bright frame ever reached the smoothing
        self.assertFalse(self.app._exposure_boost)
        self.assertEqual(["home", "sleep"], tv.calls[-2:])

    def test_previous_values_can_be_restored(self):
        self.app, tv, room = setup(tv_brightness=4.0)
        result = exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        self.assertNotEqual(8333, self.app.cfg.exposure_us)
        self.app.update_config(result["previous"])  # what the "restore" button sends
        self.assertEqual((8333, 2.0), (self.app.cfg.exposure_us, self.app.cfg.analogue_gain))
        self.assertEqual((8333, 2.0), room.applied[-1])

    def test_an_existing_color_profile_is_flagged_as_outdated(self):
        self.app, tv, room = setup(tv_brightness=4.0, color_profile={"xs": [[0, 255]] * 3, "ys": [[0, 255]] * 3, "matrix": np.eye(3).tolist()})
        result = exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        self.assertTrue(any("Farbprofil" in w for w in result["warnings"]))

    def test_needs_corners_and_a_camera_with_controls(self):
        self.app, tv, room = setup()
        self.app.update_config({"corners": []})
        with self.assertRaises(CalibrationError):
            exposure.run_exposure_optimization(self.app, tv, 0.1, 0.0)
        plain = Ambilight(Config(corners=SIM_CORNERS.tolist()), None, SimulatedRoom(fps=30), send=False)
        with self.assertRaises(CalibrationError):
            exposure.run_exposure_optimization(plain, tv, 0.1, 0.0)


class PastelCheckTest(unittest.TestCase):
    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def test_a_faithful_camera_sees_pastels_at_about_the_sent_chroma(self):
        self.app, tv, room = setup(tv_brightness=1.0)
        result = exposure.run_pastel_check(self.app, tv, 0.1, 0.0)
        self.assertGreater(result["pastel_ratio"], 0.9)
        self.assertLess(result["pastel_ratio"], 1.1)
        self.assertIn("gut getrennt", result["advice"])
        self.assertEqual(len(PASTELS), len(result["pastel"]))

    def test_a_washed_out_camera_is_recognised_and_nothing_is_changed(self):
        self.app, tv, room = setup(tv_brightness=1.0)
        mix = 0.5 * np.eye(3) + 0.5 * np.full((3, 3), 1 / 3)  # half of every color leaks into gray
        room.set_response(mix, 1.0)
        before = (self.app.cfg.exposure_us, self.app.cfg.analogue_gain)
        result = exposure.run_pastel_check(self.app, tv, 0.1, 0.0)
        self.assertLess(result["pastel_ratio"], 0.65)
        self.assertIn("blass", result["advice"])
        self.assertEqual(before, (self.app.cfg.exposure_us, self.app.cfg.analogue_gain))  # measuring only

    def test_an_overexposed_picture_is_reported(self):
        self.app, tv, room = setup(tv_brightness=6.0)
        result = exposure.run_pastel_check(self.app, tv, 0.1, 0.0)
        self.assertTrue(any("überstrahlt" in w for w in result["warnings"]), result["warnings"])
        self.assertTrue(result["clipped"])
        self.assertNotIn("blass", result["advice"])  # not a verdict on the pastels: the measurement is void
        self.assertIn("nichts aus", result["advice"])


class TvRowsTest(unittest.TestCase):
    """Clicking a row of the color table shows that color on the TV."""

    def setUp(self):
        self.app, self.tv, _ = setup()
        self.server = serve(self.app, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.stop()
        self.app.join(timeout=2)

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_click_shows_the_color_and_reuses_the_connection(self):
        self.assertEqual(200, self.post("/api/tv-color", {"rgb": [224, 172, 105]})[0])
        self.assertEqual(200, self.post("/api/tv-color", {"rgb": [255, 182, 193]})[0])
        self.assertEqual(["connect", "wake", "color(224, 172, 105)", "color(255, 182, 193)"], self.tv.calls)

    def test_values_are_clamped_and_bad_requests_rejected(self):
        self.assertEqual(200, self.post("/api/tv-color", {"rgb": [300, -5, 12.7]})[0])
        self.assertEqual("color(255, 0, 12)", self.tv.calls[-1])
        self.assertEqual(400, self.post("/api/tv-color", {"rgb": [1, 2]})[0])
        self.assertEqual(400, self.post("/api/tv-color", {"rgb": "rot"})[0])

    def test_home_ends_the_color_and_the_next_click_checks_the_tv_again(self):
        self.post("/api/tv-color", {"rgb": [1, 2, 3]})
        self.assertEqual(200, self.post("/api/tv-color", {"home": True})[0])
        self.assertEqual("home", self.tv.calls[-1])
        self.post("/api/tv-color", {"rgb": [4, 5, 6]})
        self.assertEqual(2, self.tv.calls.count("connect"))

    def test_without_a_tv_address_there_is_a_readable_error(self):
        self.app.update_config({"tv_adb_host": ""})
        status, body = self.post("/api/tv-color", {"rgb": [1, 2, 3]})
        self.assertEqual(400, status)
        self.assertIn("TV-Adresse", body["error"])

    def test_a_stale_connection_is_retried_once(self):
        self.post("/api/tv-color", {"rgb": [1, 2, 3]})
        real = self.tv.show_color
        state = {"failed": False}

        def flaky(rgb):
            if not state["failed"]:
                state["failed"] = True
                raise CalibrationError("adb: device offline")
            return real(rgb)

        self.tv.show_color = flaky
        self.assertEqual(200, self.post("/api/tv-color", {"rgb": [7, 8, 9]})[0])
        self.assertEqual("color(7, 8, 9)", self.tv.calls[-1])


class BackgroundTest(unittest.TestCase):
    def test_buttons_start_the_right_runs(self):
        app, tv, room = setup(tv_brightness=1.0)
        try:
            calibration.start(app, tv, kind="pastel")
            with self.assertRaises(CalibrationError):
                calibration.start(app, tv, kind="exposure")  # one at a time
            import time

            end = time.monotonic() + 40
            while app.calibration.get("running") and time.monotonic() < end:
                time.sleep(0.1)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertEqual("pastel", app.calibration["kind"])
        self.assertIn("pastel_ratio", app.calibration["result"])

    def test_unknown_kind(self):
        app = Ambilight(Config(), None, SimulatedRoom(fps=30), send=False)
        with self.assertRaises(ValueError):
            calibration.start(app, mock.Mock(), kind="rot")


if __name__ == "__main__":
    unittest.main()
