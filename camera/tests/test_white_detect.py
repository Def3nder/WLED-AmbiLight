"""Corner detection with the TV showing 100 % white and a short exposure."""

import json
import os
import sys
import time
import unittest
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import BLACK, WHITE, FakeTv  # noqa: E402

from ambicam import geometry  # noqa: E402
from ambicam.calibration import CalibrationError  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom, render_room  # noqa: E402
from ambicam.web import serve  # noqa: E402

NORMAL = 8333   # 1/120 s
WALL = 150.0    # a lit room at the normal exposure
HDR = 8.0       # a bright HDR panel shows white this many times brighter than the linear scale says


class HdrRoom(SimulatedRoom):
    """A lit room with a very bright TV: shortening the exposure darkens the room long before the screen."""

    supports_controls = True
    kind = "usb"

    def __init__(self):
        super().__init__(fps=60, wall=WALL, distractors=True)
        self.exposure_us = NORMAL
        self.history = []

    def apply_controls(self, cfg):
        self.exposure_us = cfg.exposure_us
        self.history.append(cfg.exposure_us)

    def read(self):
        delay = self._next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next = max(self._next + self.period, time.monotonic())
        k = self.exposure_us / NORMAL
        level = float(self.still.mean()) if (self.screen_on and self.still is not None) else 0.0
        screen = np.full((54, 96, 3), min(255.0, level * HDR * k), np.uint8)
        return render_room(screen, wall=min(255.0, WALL * k), distractors=True, noise=2.0, seed=1)


def err(a, b):
    return float(np.abs(np.asarray(a, float) - np.asarray(b, float)).max())


class GeometryTest(unittest.TestCase):
    def test_white_screen_in_a_dark_room_with_furniture(self):
        found = geometry.detect_white_screen(render_room(WHITE, wall=12, distractors=True, seed=3))
        self.assertIsNotNone(found)
        corners, inside, around = found
        self.assertLess(err(corners, SIM_CORNERS), 3.0)
        self.assertGreater(inside - around, 150)

    def test_still_found_when_the_wall_is_fairly_bright(self):
        found = geometry.detect_white_screen(render_room(WHITE, wall=110, distractors=True, seed=4))
        self.assertIsNotNone(found)
        self.assertLess(err(found[0], SIM_CORNERS), 3.0)

    def test_switched_off_or_dark_tv_is_not_a_white_screen(self):
        self.assertIsNone(geometry.detect_white_screen(render_room(BLACK, wall=12, distractors=True, seed=5)))
        self.assertIsNone(geometry.detect_white_screen(render_room(BLACK, wall=150, distractors=True, seed=6)))

    def test_a_dim_gray_picture_is_not_enough(self):
        dim = np.full((540, 960, 3), 40, np.uint8)  # about 43 on the camera: too dark to count
        self.assertIsNone(geometry.detect_white_screen(render_room(dim, wall=5, distractors=False, seed=7)))

    def test_noise_and_uniform_frames_are_no_screen(self):
        rng = np.random.default_rng(1)
        self.assertIsNone(geometry.detect_white_screen(rng.integers(0, 12, (864, 1536, 3), dtype=np.uint8)))
        self.assertIsNone(geometry.detect_white_screen(np.full((864, 1536, 3), 200, np.uint8)))

    def test_a_bright_window_is_not_mistaken_for_the_tv(self):
        frame = render_room(BLACK, wall=10, distractors=False, seed=8)
        frame[150:420, 1000:1100] = 250  # tall narrow window: not 16:9
        self.assertIsNone(geometry.detect_white_screen(frame))


class LadderTest(unittest.TestCase):
    def ladder(self, **kw):
        return Ambilight(Config(**kw), None, SimulatedRoom(), send=False).white_exposure_ladder()

    def test_shortest_first_in_steps_the_camera_can_set(self):
        self.assertEqual([100, 500, 2000, 8000], self.ladder(corner_white_exposure_us=500))
        self.assertEqual([100, 400, 1600], self.ladder(corner_white_exposure_us=100))

    def test_never_much_longer_than_the_normal_exposure(self):
        self.assertTrue(all(e <= 4 * NORMAL for e in self.ladder(corner_white_exposure_us=20000, exposure_us=NORMAL)))


class WhiteDetectionTest(unittest.TestCase):
    def setUp(self):
        self.room = HdrRoom()
        self.tv = FakeTv(self.room)
        self.cfg = Config(exposure_us=NORMAL, exposure_settle_s=0.05, calibration_settle_s=0.05, tv_wake_wait_s=0.0,
                          tv_adb_host="192.168.1.77", leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        self.app = Ambilight(self.cfg, None, self.room, send=False)
        self.app.tv_factory = lambda: self.tv
        self.app.start()

    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def test_tv_shows_white_and_the_shortest_working_exposure_finds_it(self):
        corners, method = self.app.autodetect_corners()
        self.assertEqual("weiß@500", method)
        self.assertLess(err(corners, SIM_CORNERS), 4.0)
        self.assertLess(err(self.app.cfg.corners, SIM_CORNERS), 4.0)  # stored
        self.assertEqual("", self.app.detect_note)
        self.assertIn("show0", self.tv.calls)  # pattern 0 = 100 % white
        # 100 µs is too dark to see the screen, 500 µs works; the normal exposure is put back each time
        self.assertEqual([100, NORMAL, 500, NORMAL], self.room.history)
        self.assertEqual(NORMAL, self.room.exposure_us)
        self.assertFalse(self.app._exposure_boost)

    def test_tv_wakes_for_it_and_goes_back_to_sleep(self):
        self.app.autodetect_corners()
        self.assertEqual(["connect", "wake", "show0", "home", "sleep"], self.tv.calls)

    def test_without_a_tv_address_it_refuses_and_touches_nothing(self):
        self.app.update_config({"tv_adb_host": ""})
        before = [list(p) for p in self.app.cfg.corners]
        with self.assertRaises(CalibrationError) as ctx:
            self.app.autodetect_corners()  # even though the room is bright and the TV off: no white picture, no detection
        self.assertIn("TV-Adresse (adb) fehlt", str(ctx.exception))
        self.assertEqual(before, self.app.cfg.corners)
        self.assertEqual([], self.tv.calls)
        self.assertEqual([], self.room.history)

    def test_unreachable_tv_falls_back_and_says_why(self):
        class Broken:
            def connect(self):
                raise CalibrationError("TV per adb nicht erreichbar")

        self.app.tv_factory = lambda: Broken()
        corners, method = self.app.autodetect_corners()
        self.assertEqual("dunkel", method)
        self.assertIn("nicht erreichbar", self.app.detect_note)
        self.assertIn("Weißes Testbild nicht möglich", self.app.detect_note)

    def test_tv_that_ignores_the_white_picture_falls_back_and_says_so(self):
        self.tv.show = lambda pattern, overlay=False: self.tv.calls.append(f"show{pattern}")  # app on the TV missing: nothing changes
        corners, method = self.app.autodetect_corners()
        self.assertEqual("dunkel", method)
        self.assertEqual("Weiße Fläche nicht gefunden – suche ohne TV-Testbild.", self.app.detect_note)
        self.assertEqual(NORMAL, self.room.exposure_us)  # and the exposure is back to normal

    def test_exposure_is_restored_when_the_detection_blows_up(self):
        from unittest import mock

        with mock.patch("ambicam.pipeline.geometry.detect_white_screen", side_effect=RuntimeError("kaputt")):
            with self.assertRaises(RuntimeError):
                self.app.autodetect_corners()
        self.assertEqual(NORMAL, self.room.exposure_us)
        self.assertFalse(self.app._exposure_boost)
        self.assertIn("home", self.tv.calls)  # the TV is sent back to its home screen too

    def test_camera_without_controls_cannot_shorten_the_exposure(self):
        self.room.supports_controls = False
        with self.app.exposure_override(100) as applied:
            self.assertFalse(applied)
        self.assertEqual([], self.room.history)


class WebTest(unittest.TestCase):
    def post(self, server):
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/autodetect", b"{}",
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)

    def run_case(self, break_tv):
        room = HdrRoom()
        tv = FakeTv(room)
        cfg = Config(exposure_us=NORMAL, exposure_settle_s=0.05, calibration_settle_s=0.05, tv_wake_wait_s=0.0,
                     tv_adb_host="192.168.1.77")
        app = Ambilight(cfg, None, room, send=False)

        class Broken:
            def connect(self):
                raise CalibrationError("adb antwortet nicht")

        app.tv_factory = (lambda: Broken()) if break_tv else (lambda: tv)
        app.start()
        server = serve(app, "127.0.0.1", 0)
        try:
            return self.post(server)
        finally:
            server.shutdown()
            server.server_close()
            app.stop()
            app.join(timeout=2)

    def test_button_says_it_used_the_white_picture(self):
        body = self.run_case(break_tv=False)
        self.assertEqual("TV zeigt Weiß, kurze Belichtung 1/2000 s", body["method"])
        self.assertEqual("", body["note"])

    def test_button_tells_why_it_fell_back(self):
        body = self.run_case(break_tv=True)
        self.assertEqual("TV aus, dunkel vor heller Wand", body["method"])
        self.assertIn("adb antwortet nicht", body["note"])

    def test_page_has_the_new_field_and_shows_the_note(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('name="corner_white_exposure_us"', html)
        self.assertIn("r.note", html)


if __name__ == "__main__":
    unittest.main()
