"""Corner detection with a longer exposure when the TV is off in a dim room and the exposure is short for a bright HDR TV."""

import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import tv_that_cannot_be_reached  # noqa: E402
from test_usbcam import FakeCam, FakeCapture  # noqa: E402

from ambicam import sources, usbcam  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import MAX_BOOSTED_EXPOSURE_US, Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402

NORMAL = 4000  # 1/250 s: set for a bright HDR TV


class ExposureAwareRoom(SimulatedRoom):
    """A dim room whose picture gets brighter in proportion to the exposure (like a real camera)."""

    supports_controls = True
    kind = "usb"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.exposure_us = NORMAL
        self.history = []

    def apply_controls(self, cfg):
        self.exposure_us = cfg.exposure_us
        self.history.append(cfg.exposure_us)

    def read(self):
        frame = super().read()
        return np.clip(frame.astype(np.float32) * self.exposure_us / NORMAL, 0, 255).astype(np.uint8)


def dim_dark_room(**cfg_kw):
    """TV switched off, wall almost black at the normal exposure: wall 7, black glass 2 (see SimulatedRoom)."""
    room = ExposureAwareRoom(fps=60, wall=7, distractors=False)
    room.set_content(None, screen_on=False)
    cfg = Config(exposure_us=NORMAL, exposure_settle_s=0.05, leds_top=10, leds_right=6, leds_bottom=10, leds_left=6,
                 **cfg_kw)
    app = Ambilight(cfg, None, room, send=False)
    tv_that_cannot_be_reached(app)  # the fallback without the white picture is what these tests are about
    app.start()
    return app, room


def err(a, b):
    return float(np.abs(np.asarray(a, float) - np.asarray(b, float)).max())


class CornerExposureTest(unittest.TestCase):
    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def test_dim_room_needs_the_longer_exposure_and_gets_it_only_for_the_detection(self):
        self.app, room = dim_dark_room()
        corners, method = self.app.autodetect_corners()
        self.assertIsNotNone(corners, "nothing found even with the longer exposure")
        self.assertEqual("dunkel+lang", method)
        self.assertLess(err(corners, SIM_CORNERS), 5.0)
        self.assertEqual([NORMAL * 16, NORMAL], room.history)  # lengthened once, then put back
        self.assertEqual(NORMAL, room.exposure_us)
        self.assertFalse(self.app._exposure_boost)
        self.assertLess(err(self.app.cfg.corners, SIM_CORNERS), 5.0)  # and stored

    def test_without_the_factor_the_same_room_finds_nothing(self):
        self.app, room = dim_dark_room(corner_exposure_factor=1.0)
        corners, method = self.app.autodetect_corners()
        self.assertIsNone(corners)
        self.assertEqual([], room.history)  # exposure never touched

    def test_normal_exposure_is_enough_in_a_bright_room_and_stays_untouched(self):
        room = ExposureAwareRoom(fps=60, wall=160, distractors=True)
        room.set_content(None, screen_on=False)
        self.app = Ambilight(Config(exposure_us=NORMAL, exposure_settle_s=0.05), None, room, send=False)
        tv_that_cannot_be_reached(self.app)
        self.app.start()
        corners, method = self.app.autodetect_corners()
        self.assertEqual("dunkel", method)
        self.assertEqual([], room.history)

    def test_boost_is_limited_to_a_quarter_second(self):
        self.app, room = dim_dark_room(corner_exposure_factor=1000.0)
        self.app.autodetect_corners()
        self.assertEqual(MAX_BOOSTED_EXPOSURE_US, max(room.history))

    def test_camera_without_controls_cannot_boost(self):
        room = SimulatedRoom(fps=60, wall=7)  # supports_controls is False
        room.set_content(None, screen_on=False)
        self.app = Ambilight(Config(exposure_us=NORMAL), None, room, send=False)
        self.app.start()
        with self.app.long_exposure() as boosted:
            self.assertFalse(boosted)

    def test_leds_keep_their_colors_during_the_boost(self):
        self.app, room = dim_dark_room()
        frame = room.read()
        self.app.set_corners(SIM_CORNERS)
        self.app.process(frame, now=100.0)
        target = self.app.smoother.target.copy()
        last = self.app._last_target
        self.app._exposure_boost = True
        self.app.process(np.full_like(frame, 255), now=101.0)  # an over-bright frame while boosted
        self.assertEqual(last, self.app._last_target)
        np.testing.assert_array_equal(target, self.app.smoother.target)
        self.app._exposure_boost = False
        self.app.process(np.full_like(frame, 255), now=102.0)
        self.assertEqual(102.0, self.app._last_target)  # normal again

    def test_boost_is_undone_even_if_the_detection_fails(self):
        self.app, room = dim_dark_room()
        with mock.patch("ambicam.pipeline.geometry.detect_screen_auto", side_effect=RuntimeError("kaputt")):
            with self.assertRaises(RuntimeError):
                self.app.autodetect_corners()
        self.assertEqual(NORMAL, room.exposure_us)
        self.assertFalse(self.app._exposure_boost)


class CameraLimitsTest(unittest.TestCase):
    def test_pi_camera_stretches_the_frame_for_a_long_exposure(self):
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

        fake = types.ModuleType("picamera2")
        fake.Picamera2 = Cam
        with mock.patch.dict(sys.modules, {"picamera2": fake}):
            src = sources.PiCameraSource(Config(fps=60, exposure_us=4000))
            src.apply_controls(Config(fps=60, exposure_us=100_000))
        normal, long = calls[0], calls[-1]
        period = int(1e6 / 60)
        self.assertEqual((period, period), normal["FrameDurationLimits"])
        self.assertEqual((100_000, 100_000), long["FrameDurationLimits"])  # otherwise libcamera cuts the exposure
        self.assertEqual(100_000, long["ExposureTime"])

    def test_usb_camera_may_slow_down_only_while_the_exposure_is_longer_than_a_frame(self):
        with mock.patch.object(usbcam, "IS_WINDOWS", False), mock.patch.object(usbcam.cv2, "VideoCapture", FakeCapture):
            cam = FakeCam()
            src = usbcam.UsbCameraSource(Config(exposure_us=4000, usb_fps=30), "/dev/video0", run=cam, filter_stderr=False)
            self.assertEqual(0, cam.state["exposure_dynamic_framerate"])
            src.apply_controls(Config(exposure_us=64_000, usb_fps=30))  # 2 frames long
            self.assertEqual((1, 640), (cam.state["exposure_dynamic_framerate"], cam.state["exposure_time_absolute"]))
            src.apply_controls(Config(exposure_us=4000, usb_fps=30))
            self.assertEqual((0, 40), (cam.state["exposure_dynamic_framerate"], cam.state["exposure_time_absolute"]))


class WebTest(unittest.TestCase):
    def test_button_reports_how_the_screen_was_found(self):
        import json
        import urllib.request

        from ambicam.web import serve

        app, room = dim_dark_room()
        server = serve(app, "127.0.0.1", 0)
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/autodetect", b"{}",
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                body = json.load(r)
        finally:
            server.shutdown()
            server.server_close()
            app.stop()
            app.join(timeout=2)
        self.assertEqual("TV aus, mit verlängerter Belichtung", body["method"])


if __name__ == "__main__":
    unittest.main()
