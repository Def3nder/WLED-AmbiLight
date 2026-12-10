"""Mirror options for a camera that hangs upside down (or is mirrored), and the Pi camera's white balance information."""

import json
import os
import sys
import tempfile
import time
import types
import unittest
import urllib.request
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_ambicam import dominant, edge_content, ideal_zone_colors  # noqa: E402

from ambicam import geometry, sources  # noqa: E402
from ambicam.config import CALIBRATION_KEYS, Config  # noqa: E402
from ambicam.layout import LedLayout  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom, render_room  # noqa: E402
from ambicam.web import serve  # noqa: E402

LAYOUT = LedLayout(20, 12, 20, 12)
CONTENT = edge_content()
STANDARD = render_room(CONTENT, seed=1)  # camera hanging the right way up: top red, right green, bottom blue, left yellow
H, W = STANDARD.shape[:2]


def make_app(**cfg_kw):
    cfg_kw.setdefault("corners", SIM_CORNERS.tolist())
    cfg = Config(leds_top=20, leds_right=12, leds_bottom=20, leds_left=12,
                 letterbox=False, smoothing_mode="off", flicker_threshold=0, **cfg_kw)
    return Ambilight(cfg, None, SimulatedRoom(fps=30), send=False)


def led_names(app, frame):
    """Process one frame and name the dominant color of every LED."""
    app.process(frame, now=1.0)
    return [dominant(c) for c in app.smoother.target]


def matches(app, frame):
    """Share of the unambiguous LEDs whose color is the one the TV sent."""
    expected = ideal_zone_colors(CONTENT, LAYOUT)
    got = led_names(app, frame)
    pairs = [(expected[LAYOUT.perimeter_index(i)], got[i]) for i in range(LAYOUT.count)
             if not expected[LAYOUT.perimeter_index(i)].startswith("other")]
    return sum(a == b for a, b in pairs) / len(pairs)


def side_of_led(led):
    return LAYOUT.side_of(LAYOUT.perimeter_index(led))


class OrientationTest(unittest.TestCase):
    def test_baseline(self):
        self.assertEqual(1.0, matches(make_app(), STANDARD))

    def test_camera_upside_down_needs_both_flips(self):
        upside_down = cv2.flip(STANDARD, -1)
        self.assertEqual(1.0, matches(make_app(flip_vertical=True, flip_horizontal=True), upside_down))

    def test_without_the_flips_an_upside_down_picture_is_wrong(self):
        self.assertLess(matches(make_app(), cv2.flip(STANDARD, -1)), 0.5)  # control: the flips really do the work

    def test_only_vertical_on_an_upside_down_camera_swaps_left_and_right(self):
        # exactly the mistake the options warn about: upright, but mirrored
        names = led_names(make_app(flip_vertical=True), cv2.flip(STANDARD, -1))
        sides = {}
        for led, name in enumerate(names):
            sides.setdefault(side_of_led(led), []).append(name)
        self.assertGreaterEqual(sides["left"].count("green"), 8)  # of 12: the left LEDs show the right side's color
        self.assertGreaterEqual(sides["right"].count("yellow"), 8)
        self.assertLess(matches(make_app(flip_vertical=True), cv2.flip(STANDARD, -1)), 0.8)

    def test_vertical_mirror_only(self):
        self.assertEqual(1.0, matches(make_app(flip_vertical=True), cv2.flip(STANDARD, 0)))

    def test_horizontal_mirror_only(self):
        self.assertEqual(1.0, matches(make_app(flip_horizontal=True), cv2.flip(STANDARD, 1)))

    def test_the_stored_frame_and_everything_built_on_it_is_flipped_too(self):
        marker = np.zeros((H, W, 3), np.uint8)
        marker[:60, :60] = (0, 255, 0)  # a green square in the top left
        app = make_app(flip_vertical=True)
        app.process(marker, now=1.0)
        self.assertEqual((0, 255, 0), tuple(app.frame[-30, 30]))  # now bottom left
        self.assertEqual((0, 0, 0), tuple(app.frame[30, 30]))
        jpeg = app.snapshot_jpeg(width=W)
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        self.assertGreater(img[-30, 30, 1], 200)  # the preview shows it flipped, too


def in_raw_picture(corners, flip_h, flip_v):
    """Where the screen's corners are in the raw frame of a camera that is mounted flipped like that."""
    pts = np.asarray(corners, dtype=np.float64).copy()
    if flip_h:
        pts[:, 0] = W - pts[:, 0]
    if flip_v:
        pts[:, 1] = H - pts[:, 1]
    return geometry.order_corners(pts).tolist()


class TurningCornersTest(unittest.TestCase):
    """The camera hangs as it hangs: the raw frame never changes, only the setting does. The corners the user
    set in the raw picture have to move with the correction."""

    def hanging(self, flip_h, flip_v):
        code = -1 if (flip_h and flip_v) else (1 if flip_h else 0)
        raw = cv2.flip(STANDARD, code)
        app = make_app(corners=in_raw_picture(SIM_CORNERS, flip_h, flip_v))
        app.process(raw, now=1.0)
        return app, raw

    def test_the_raw_picture_is_wrong_before_and_right_after_switching_the_flip_on(self):
        app, raw = self.hanging(False, True)
        self.assertLess(matches(app, raw), 0.5)
        app.update_config({"flip_vertical": True})
        np.testing.assert_allclose(app.cfg.corners, SIM_CORNERS, atol=1e-6)  # the screen's corners in the corrected picture
        self.assertEqual(1.0, matches(app, raw))  # the same raw frame, no new corners needed

    def test_flip_horizontal(self):
        app, raw = self.hanging(True, False)
        app.update_config({"flip_horizontal": True})
        self.assertEqual(1.0, matches(app, raw))

    def test_both_at_once_for_a_camera_hanging_upside_down(self):
        app, raw = self.hanging(True, True)
        self.assertLess(matches(app, raw), 0.5)
        app.update_config({"flip_vertical": True, "flip_horizontal": True})
        np.testing.assert_allclose(app.cfg.corners, SIM_CORNERS, atol=1e-6)
        self.assertEqual(1.0, matches(app, raw))

    def test_corners_that_an_earlier_version_rolled_by_180_degrees_are_put_in_order(self):
        # the one-button calibration used to rotate the corner order for an upside-down camera; with the flip
        # switched on the order is simply the geometric one again
        app, raw = self.hanging(True, True)
        app.cfg.corners = np.roll(np.asarray(app.cfg.corners), 2, axis=0).tolist()
        app.update_config({"flip_vertical": True, "flip_horizontal": True})
        np.testing.assert_allclose(app.cfg.corners, SIM_CORNERS, atol=1e-6)
        self.assertEqual(1.0, matches(app, raw))

    def test_turning_back_restores_the_corners_in_the_raw_picture(self):
        app, raw = self.hanging(True, True)
        before = np.array(app.cfg.corners)
        app.update_config({"flip_vertical": True, "flip_horizontal": True})
        app.update_config({"flip_vertical": False, "flip_horizontal": False})
        np.testing.assert_allclose(app.cfg.corners, before, atol=1e-6)

    def test_an_unchanged_flip_leaves_the_corners_alone(self):
        app, _ = self.hanging(False, False)
        before = list(map(list, app.cfg.corners))
        app.update_config({"flip_vertical": False, "brightness": 0.5})
        self.assertEqual(before, [list(c) for c in app.cfg.corners])

    def test_corners_given_in_the_same_update_are_taken_as_they_are(self):
        app, _ = self.hanging(False, False)
        given = [[10, 10], [100, 10], [100, 60], [10, 60]]
        app.update_config({"flip_vertical": True, "corners": given})
        self.assertEqual([[float(v) for v in c] for c in given], app.cfg.corners)

    def test_no_corners_yet_or_no_frame_yet_is_fine(self):
        app = make_app()
        app.update_config({"corners": []})
        app.update_config({"flip_vertical": True})
        self.assertEqual([], app.cfg.corners)
        fresh = make_app()  # corners set, but no frame seen: the size is unknown, so they stay
        fresh.update_config({"flip_vertical": True})
        np.testing.assert_allclose(fresh.cfg.corners, SIM_CORNERS)


class PersistenceAndWebTest(unittest.TestCase):
    def test_the_flips_are_settings_not_calibration(self):
        self.assertFalse({"flip_vertical", "flip_horizontal"} & set(CALIBRATION_KEYS))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            Config(flip_vertical=True, flip_horizontal=True).save(path)
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertTrue(saved["flip_vertical"] and saved["flip_horizontal"])
            again = Config.load(path)
            self.assertTrue(again.flip_vertical and again.flip_horizontal)

    def test_web_form_values_as_strings(self):
        cfg = Config()
        cfg.update({"flip_vertical": "true", "flip_horizontal": "false"})
        self.assertEqual((True, False), (cfg.flip_vertical, cfg.flip_horizontal))

    def test_upside_down_button_through_http(self):
        app = make_app()
        app.process(STANDARD, now=1.0)
        app.start()
        server = serve(app, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            req = urllib.request.Request(base + "/api/config", json.dumps({"flip_vertical": True, "flip_horizontal": True}).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertIn("corners", json.load(r)["changed"])  # the corners moved with the picture
            with urllib.request.urlopen(base + "/api/status", timeout=10) as r:
                config = json.load(r)["config"]
            self.assertTrue(config["flip_vertical"] and config["flip_horizontal"])
        finally:
            server.shutdown()
            server.server_close()
            app.stop()
            app.join(timeout=2)


class PiWhiteBalanceTest(unittest.TestCase):
    def pi(self, metadata):
        calls = []

        class Cam:
            camera_controls = {}

            def create_video_configuration(self, **kw):
                return kw

            def configure(self, conf):
                pass

            def set_controls(self, controls):
                calls.append(controls)

            def start(self):
                pass

            def capture_metadata(self):
                return metadata

        fake = types.ModuleType("picamera2")
        fake.Picamera2 = Cam
        with mock.patch.dict(sys.modules, {"picamera2": fake}):
            return sources.PiCameraSource(Config()), calls

    def test_one_shot_white_balance_reports_the_cameras_color_temperature(self):
        src, calls = self.pi({"ColourGains": (1.91, 1.42), "ColourTemperature": 4321})
        gains = src.auto_white_balance(seconds=0)
        self.assertEqual([1.91, 1.42], gains)
        self.assertEqual(4321, src.last_colour_temperature)
        self.assertEqual({"AwbEnable": False, "ColourGains": (1.91, 1.42)}, calls[-1])  # fixed again, with the result

    def test_without_a_temperature_in_the_metadata(self):
        src, _ = self.pi({"ColourGains": (1.8, 1.6)})
        src.auto_white_balance(seconds=0)
        self.assertIsNone(src.last_colour_temperature)

    def test_the_web_button_returns_the_temperature(self):
        class Room(SimulatedRoom):
            last_colour_temperature = 5150

            def auto_white_balance(self, seconds=0.0):
                return [1.7, 1.5]

        app = Ambilight(Config(corners=SIM_CORNERS.tolist()), None, Room(fps=30), send=False)
        app.start()
        server = serve(app, "127.0.0.1", 0)
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/calibrate",
                                         json.dumps({"what": "camera-awb"}).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                body = json.load(r)
        finally:
            server.shutdown()
            server.server_close()
            app.stop()
            app.join(timeout=2)
        self.assertEqual(5150, body["colour_temperature"])
        self.assertEqual([1.7, 1.5], body["colour_gains"])


if __name__ == "__main__":
    unittest.main()
