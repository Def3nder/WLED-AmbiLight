"""'Schwarzwert messen', 'Weißabgleich messen' and 'Kamera-Weißabgleich': with a TV address they show the picture themselves."""

import json
import os
import sys
import unittest
import urllib.error
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402

from ambicam.calibration import CalibrationError  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402
from ambicam.web import serve  # noqa: E402


class RoomWithAwb(SimulatedRoom):
    """A camera that has a one-shot white balance, like the Pi camera."""

    def __init__(self, tv_calls, **kw):
        super().__init__(**kw)
        self.tv_calls = tv_calls
        self.seen_when_called = None

    def auto_white_balance(self, seconds=0.0):
        self.seen_when_called = list(self.tv_calls)
        return [1.7, 1.5]


def setup(tv_host="192.168.1.77", awb=False):
    kw = dict(fps=60, wall=150, distractors=True)
    room = RoomWithAwb([], **kw) if awb else SimulatedRoom(**kw)
    tv = FakeTv(room)
    if awb:
        room.tv_calls = tv.calls
    cfg = Config(corners=SIM_CORNERS.tolist(), tv_adb_host=tv_host, calibration_settle_s=0.15, tv_wake_wait_s=0.0,
                 leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
    app = Ambilight(cfg, None, room, send=False)
    app.tv_factory = lambda: tv
    app.start()
    return app, tv, room


class MeasureButtonsTest(unittest.TestCase):
    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def test_black_is_shown_by_the_pi_and_measured(self):
        self.app, tv, _ = setup()
        value, shown = self.app.calibrate_black()
        self.assertTrue(shown)
        self.assertEqual(["connect", "wake", "show1", "home", "sleep"], tv.calls)  # was off: woken, then sent back
        self.assertTrue(all(4 < v < 9 for v in value), value)  # the simulated camera's black is about 6
        self.assertEqual(value, self.app.cfg.black_level_rgb)

    def test_white_is_shown_and_gains_use_the_black_level(self):
        self.app, tv, _ = setup()
        self.app.update_config({"black_level_rgb": [6.0, 6.0, 6.0]})
        gains, shown = self.app.calibrate_white()
        self.assertTrue(shown)
        self.assertEqual("show0", tv.calls[2])
        self.assertTrue(all(1.0 < g < 1.12 for g in gains), gains)  # 250 / (240.6 - 6)

    def test_tv_that_was_already_on_is_left_on(self):
        self.app, tv, _ = setup()
        tv.awake = True
        self.app.calibrate_black()
        self.assertEqual(["connect", "show1", "home"], tv.calls)

    def test_without_tv_address_nothing_is_sent_and_it_says_so(self):
        self.app, tv, _ = setup(tv_host="")
        value, shown = self.app.calibrate_black()
        self.assertFalse(shown)
        self.assertEqual([], tv.calls)
        self.assertEqual(3, len(value))

    def test_camera_white_balance_runs_while_the_tv_shows_white(self):
        self.app, tv, room = setup(awb=True)
        gains = self.app.camera_auto_white(show_white=True)
        self.assertEqual([1.7, 1.5], gains)
        self.assertIn("show0", room.seen_when_called)  # the picture was up before the camera settled
        self.assertEqual([1.7, 1.5], self.app.cfg.colour_gains)
        self.assertEqual(["home", "sleep"], tv.calls[-2:])

    def test_adb_problem_reaches_the_caller_and_the_tv_is_not_left_on_a_test_picture(self):
        self.app, tv, _ = setup()

        def refuse():
            raise CalibrationError("Am TV die Abfrage „USB-Debugging zulassen?“ bestätigen")

        tv.connect = refuse
        with self.assertRaises(CalibrationError):
            self.app.calibrate_black()
        self.assertNotIn("show1", tv.calls)
        self.assertEqual([0.0, 0.0, 0.0], self.app.cfg.black_level_rgb)  # nothing half-saved

    def test_corners_are_required(self):
        self.app, _, _ = setup()
        self.app.update_config({"corners": []})
        with self.assertRaises(RuntimeError):
            self.app.calibrate_black()


class WebTest(unittest.TestCase):
    """The same through the real HTTP interface, as the buttons call it."""

    def setUp(self):
        self.app, self.tv, _ = setup()
        self.server = serve(self.app, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.stop()
        self.app.join(timeout=2)

    def post(self, what):
        req = urllib.request.Request(self.base + "/api/calibrate", json.dumps({"what": what}).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_buttons(self):
        status, black = self.post("black")
        self.assertEqual(200, status)
        self.assertTrue(black["shown"])
        self.assertEqual(3, len(black["black_level_rgb"]))
        status, white = self.post("white")
        self.assertTrue(white["shown"] and len(white["white_gains_rgb"]) == 3)
        self.assertIn("show1", self.tv.calls)
        self.assertIn("show0", self.tv.calls)

    def test_adb_error_becomes_a_readable_message(self):
        def refuse():
            raise CalibrationError("TV per adb nicht erreichbar")

        self.tv.connect = refuse
        status, body = self.post("black")
        self.assertEqual(400, status)
        self.assertIn("adb", body["error"])

    def test_camera_without_awb_says_so(self):
        status, body = self.post("camera-awb")
        self.assertEqual(422, status)

    def test_unknown_button(self):
        status, _ = self.post("rot")
        self.assertEqual(400, status)


if __name__ == "__main__":
    unittest.main()
