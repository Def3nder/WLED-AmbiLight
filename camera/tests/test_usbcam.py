"""USB webcam source. The control list is the real `v4l2-ctl --list-ctrls` output of a Logitech C310 on the Pi."""

import os
import sys
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam import sources, usbcam  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.usbcam import UsbCameraSource, find_usb_device, parse_controls, parse_devices  # noqa: E402

C310_CTRLS = """
User Controls

                     brightness 0x00980900 (int)    : min=0 max=255 step=1 default=128 value=128 flags=has-min-max
                       contrast 0x00980901 (int)    : min=0 max=255 step=1 default=32 value=32 flags=has-min-max
                     saturation 0x00980902 (int)    : min=0 max=255 step=1 default=32 value=32 flags=has-min-max
        white_balance_automatic 0x0098090c (bool)   : default=1 value=1
                           gain 0x00980913 (int)    : min=0 max=255 step=1 default=64 value=64 flags=has-min-max
           power_line_frequency 0x00980918 (menu)   : min=0 max=2 default=2 value=2 (60 Hz)
      white_balance_temperature 0x0098091a (int)    : min=0 max=10000 step=10 default=4000 value=4000 flags=inactive, has-min-max
                      sharpness 0x0098091b (int)    : min=0 max=255 step=1 default=24 value=24 flags=has-min-max
         backlight_compensation 0x0098091c (int)    : min=0 max=1 step=1 default=0 value=0 flags=has-min-max

Camera Controls

                  auto_exposure 0x009a0901 (menu)   : min=0 max=3 default=3 value=3 (Aperture Priority Mode)
         exposure_time_absolute 0x009a0902 (int)    : min=1 max=10000 step=1 default=166 value=166 flags=inactive, has-min-max
     exposure_dynamic_framerate 0x009a0903 (bool)   : default=0 value=1
"""

# The Pi's own devices as pasted by the user, plus the USB camera block that was cut off at the top
DEVICES = """HD Webcam C310 (usb-xhci-hcd.0-1):
\t/dev/video0
\t/dev/video1
\t/dev/media3

bcm2835-codec-decode (platform:bcm2835-codec):
\t/dev/video10
\t/dev/video11
\t/dev/video12
\t/dev/video18
\t/dev/video31

bcm2835-isp (platform:bcm2835-isp):
\t/dev/video13
\t/dev/video14
\t/dev/media1

rpi-hevc-dec (platform:rpi-hevc-dec):
\t/dev/video19
\t/dev/media0
"""


class FakeCam:
    """Behaves like the C310 behind v4l2-ctl: dependent controls are 'inactive' while an automatic is on."""

    def __init__(self, text=C310_CTRLS, exposure_quantum=1):
        self.ctrls = parse_controls(text)
        self.calls: list[list[str]] = []
        self.sets: list[tuple[str, int]] = []
        self.quantum = exposure_quantum

    def _inactive(self, name):
        if name == "exposure_time_absolute":
            return self.ctrls["auto_exposure"]["value"] != 1
        if name == "white_balance_temperature":
            return self.ctrls["white_balance_automatic"]["value"] == 1
        return False

    def _listing(self):
        lines = []
        for name, c in self.ctrls.items():
            flags = []
            if self._inactive(name):
                flags.append("inactive")
            if "min" in c:
                flags.append("has-min-max")
            fields = " ".join(f"{k}={c[k]}" for k in ("min", "max", "step", "default", "value") if k in c)
            lines.append(f"{name:>32} 0x00980900 ({c['type']}) : {fields} flags={', '.join(flags)}")
        return "\n".join(lines)

    def __call__(self, *args):
        self.calls.append(list(args))
        if args[0] == "--list-devices":
            return 0, DEVICES
        assert args[0] == "-d"
        if args[2] == "--list-ctrls":
            return 0, self._listing()
        name, value = args[2].removeprefix("--set-ctrl=").split("=")
        value = int(value)
        c = self.ctrls.get(name)
        if c is None:
            return 1, f"unknown control '{name}'"
        if self._inactive(name):
            return 1, "VIDIOC_S_EXT_CTRLS: failed: Permission denied"
        if "min" in c and not c["min"] <= value <= c["max"]:
            return 1, "value out of range"
        if name == "exposure_time_absolute":
            value = value // self.quantum * self.quantum
        c["value"] = value
        self.sets.append((name, value))
        return 0, ""

    @property
    def state(self):
        return {n: c["value"] for n, c in self.ctrls.items()}


class FakeCapture:
    opened_with = None

    def __init__(self, target, backend=None):
        FakeCapture.opened_with = (target, backend)
        self.props = {}
        self.released = False

    def isOpened(self):
        return True

    def set(self, prop, value):
        self.props[prop] = value
        return True

    def get(self, prop):
        return {cv2.CAP_PROP_FRAME_WIDTH: 1280, cv2.CAP_PROP_FRAME_HEIGHT: 720}.get(prop, 0)

    def read(self):
        return True, np.zeros((720, 1280, 3), np.uint8)

    def release(self):
        self.released = True


class ParseTest(unittest.TestCase):
    def test_real_c310_controls(self):
        c = parse_controls(C310_CTRLS)
        self.assertEqual(12, len(c))
        self.assertEqual({"type": "int", "inactive": True, "min": 1, "max": 10000, "step": 1, "default": 166, "value": 166},
                         c["exposure_time_absolute"])
        self.assertTrue(c["white_balance_temperature"]["inactive"])
        self.assertEqual(10, c["white_balance_temperature"]["step"])
        self.assertFalse(c["gain"]["inactive"])
        self.assertEqual({"type": "bool", "inactive": False, "default": 1, "value": 1}, c["white_balance_automatic"])
        self.assertEqual(2, c["power_line_frequency"]["value"])
        self.assertNotIn("focus_absolute", c)  # fixed focus

    def test_devices_and_usb_choice(self):
        blocks = parse_devices(DEVICES)
        self.assertEqual(4, len(blocks))
        self.assertEqual(("HD Webcam C310", "usb-xhci-hcd.0-1", ["/dev/video0", "/dev/video1", "/dev/media3"]) [:2],
                         blocks[0][:2])
        self.assertEqual("/dev/video0", find_usb_device(FakeCam()))

    def test_exactly_the_pasted_list_without_usb_block(self):
        pasted = DEVICES[DEVICES.index("bcm2835-codec"):]
        with self.assertRaises(RuntimeError) as ctx:
            find_usb_device(lambda *a: (0, pasted))
        self.assertIn("usb:/dev/video0", str(ctx.exception))

    def test_missing_v4l2_ctl(self):
        with self.assertRaises(RuntimeError) as ctx:
            find_usb_device(lambda *a: (127, "v4l2-ctl nicht gefunden"))
        self.assertIn("v4l-utils", str(ctx.exception))


def make(cfg=None, cam=None, device="/dev/video0", linux=True):
    cam = cam or FakeCam()
    with mock.patch.object(usbcam, "IS_WINDOWS", not linux), mock.patch.object(usbcam.cv2, "VideoCapture", FakeCapture):
        return UsbCameraSource(cfg or Config(), device, run=cam, filter_stderr=False), cam


class ControlsTest(unittest.TestCase):
    def test_all_automatics_off_and_values_pinned(self):
        src, cam = make()
        s = cam.state
        self.assertEqual(1, s["auto_exposure"])  # manual
        self.assertEqual(0, s["white_balance_automatic"])
        self.assertEqual(0, s["exposure_dynamic_framerate"])
        self.assertEqual(1, s["power_line_frequency"])  # 50 Hz, the camera's default is 60
        self.assertEqual(83, s["exposure_time_absolute"])  # 8333 µs in units of 100 µs: 1/120 s
        self.assertEqual(64, s["gain"])
        self.assertEqual(4500, s["white_balance_temperature"])
        self.assertEqual({"brightness": 128, "contrast": 32, "saturation": 32, "sharpness": 24,
                          "backlight_compensation": 0}, {k: s[k] for k in
                          ("brightness", "contrast", "saturation", "sharpness", "backlight_compensation")})
        self.assertFalse(any("ließ sich nicht" in n for n in src.notes), src.notes)

    def test_image_processing_set_by_something_else_is_reset_to_the_cameras_defaults(self):
        cam = FakeCam()
        for name, value in (("contrast", 90), ("saturation", 200), ("sharpness", 255),
                            ("brightness", 40), ("backlight_compensation", 1)):
            cam.ctrls[name]["value"] = value  # e.g. a desktop app changed them earlier
        make(cam=cam)
        s = cam.state
        self.assertEqual((32, 32, 24, 128, 0), (s["contrast"], s["saturation"], s["sharpness"],
                                                s["brightness"], s["backlight_compensation"]))

    def test_automatics_are_switched_off_before_their_values_are_set(self):
        _, cam = make()
        order = [n for n, _ in cam.sets]
        self.assertLess(order.index("auto_exposure"), order.index("exposure_time_absolute"))
        self.assertLess(order.index("white_balance_automatic"), order.index("white_balance_temperature"))

    def test_fixed_focus_is_reported_and_never_set(self):
        src, cam = make()
        self.assertTrue(any("Fixfokus" in n for n in src.notes), src.notes)
        self.assertFalse(any("focus" in c for call in cam.calls for c in call))

    def test_changed_settings_are_applied_and_snapped_to_the_cameras_steps(self):
        src, cam = make()
        src.apply_controls(Config(exposure_us=16_666, usb_gain=130, usb_white_balance_k=5007, mains_hz=60))
        s = cam.state
        self.assertEqual((167, 130, 5010, 2), (s["exposure_time_absolute"], s["gain"], s["white_balance_temperature"],
                                               s["power_line_frequency"]))

    def test_short_exposures_for_bright_tvs_reach_the_camera_in_its_100_microsecond_unit(self):
        src, cam = make()
        for micro, unit in ((4000, 40), (2000, 20), (1000, 10), (500, 5)):  # 1/250 s … 1/2000 s
            src.apply_controls(Config(exposure_us=micro))
            self.assertEqual(unit, cam.state["exposure_time_absolute"], micro)
        src.apply_controls(Config(exposure_us=10))  # shorter than the camera can: its minimum (100 µs)
        self.assertEqual(1, cam.state["exposure_time_absolute"])

    def test_values_outside_the_range_are_clamped(self):
        src, cam = make()
        src.apply_controls(Config(exposure_us=5_000_000, usb_gain=999, usb_white_balance_k=99999))
        s = cam.state
        self.assertEqual((10000, 255, 10000), (s["exposure_time_absolute"], s["gain"], s["white_balance_temperature"]))

    def test_camera_that_rounds_the_exposure_is_reported(self):
        src, cam = make(cam=FakeCam(exposure_quantum=4))
        self.assertTrue(any("exposure_time_absolute" in n and "übernommen" in n for n in src.notes), src.notes)

    def test_camera_without_some_controls_skips_them_and_says_so(self):
        reduced = "\n".join(l for l in C310_CTRLS.splitlines() if "white_balance" not in l and "sharpness" not in l)
        src, cam = make(cam=FakeCam(reduced))
        self.assertEqual(1, cam.state["auto_exposure"])
        self.assertTrue(any("Weißabgleich" in n and "nicht einstellbar" in n for n in src.notes), src.notes)

    def test_no_v4l2_ctl_still_delivers_frames_and_warns(self):
        src, _ = make(cam=lambda *a: (127, "v4l2-ctl nicht gefunden"))
        self.assertIn("Automatik", src.notes[0])
        self.assertEqual((720, 1280, 3), src.read().shape)


class OpenTest(unittest.TestCase):
    def test_capture_is_opened_for_720p_mjpeg_with_a_short_queue(self):
        src, _ = make(device="/dev/video2")
        self.assertEqual(("/dev/video2", cv2.CAP_V4L2), FakeCapture.opened_with)
        p = src.cap.props
        self.assertEqual(cv2.VideoWriter_fourcc(*"MJPG"), p[cv2.CAP_PROP_FOURCC])
        self.assertEqual((1280, 720, 30, 1), (p[cv2.CAP_PROP_FRAME_WIDTH], p[cv2.CAP_PROP_FRAME_HEIGHT],
                                              p[cv2.CAP_PROP_FPS], p[cv2.CAP_PROP_BUFFERSIZE]))

    def test_uncompressed_format_can_be_chosen_against_corrupt_jpeg_warnings(self):
        src, _ = make(cfg=Config(usb_format="YUYV", usb_width=640, usb_height=480, usb_fps=30))
        self.assertEqual(cv2.VideoWriter_fourcc(*"YUYV"), src.cap.props[cv2.CAP_PROP_FOURCC])
        cfg = Config()
        cfg.update({"usb_format": "yuyv"})
        self.assertEqual("YUYV", cfg.usb_format)
        with self.assertRaises(ValueError):
            cfg.update({"usb_format": "H264"})

    def test_other_picture_size_is_reported(self):
        src, _ = make(cfg=Config(usb_width=1920, usb_height=1080))
        self.assertTrue(any("1280×720 statt 1920×1080" in n for n in src.notes), src.notes)

    def test_low_frame_rate_is_reported(self):
        class Slow(FakeCapture):
            def get(self, prop):
                return 7.5 if prop == cv2.CAP_PROP_FPS else super().get(prop)

        with mock.patch.object(usbcam, "IS_WINDOWS", False), mock.patch.object(usbcam.cv2, "VideoCapture", Slow):
            src = UsbCameraSource(Config(usb_format="YUYV"), "/dev/video0", run=FakeCam(), filter_stderr=False)
        self.assertTrue(any("nur 7.5 statt 30 Bildern" in n for n in src.notes), src.notes)
        src, _ = make()  # FakeCapture reports no frame rate: nothing to complain about
        self.assertFalse(any("Bildern pro Sekunde" in n for n in src.notes))

    def test_windows_opens_by_index_and_cannot_set_controls(self):
        src, _ = make(device=None, linux=False, cam=lambda *a: (127, "v4l2-ctl nicht gefunden"))
        self.assertEqual((0, cv2.CAP_DSHOW), FakeCapture.opened_with)
        self.assertIn("Automatik", src.notes[0])

    def test_unopenable_camera_gives_a_readable_error(self):
        class Closed(FakeCapture):
            def isOpened(self):
                return False

        with mock.patch.object(usbcam.cv2, "VideoCapture", Closed), mock.patch.object(usbcam, "IS_WINDOWS", False):
            with self.assertRaises(RuntimeError) as ctx:
                UsbCameraSource(Config(), "/dev/video0", run=FakeCam(), filter_stderr=False)
        self.assertIn("Gruppe „video“", str(ctx.exception))

    def test_source_spec_dispatch(self):
        with mock.patch("ambicam.usbcam.UsbCameraSource") as cls:
            sources.open_source("usb", Config())
            sources.open_source("usb:/dev/video3", Config())
        self.assertEqual([mock.call(mock.ANY, None), mock.call(mock.ANY, "/dev/video3")], cls.call_args_list)


class StatusTest(unittest.TestCase):
    def test_web_status_names_camera_kind_and_notes(self):
        src, _ = make()
        app = Ambilight(Config(), None, src, send=False)
        cam = app.status()["camera"]
        self.assertEqual("usb", cam["kind"])
        self.assertFalse(cam["auto_white_balance"])  # no Pi-style one-shot AWB on a webcam
        self.assertTrue(any("Fixfokus" in n for n in cam["notes"]))

    def test_changing_a_usb_setting_in_the_web_reaches_the_camera(self):
        src, cam = make()
        app = Ambilight(Config(), None, src, send=False)
        app.update_config({"usb_gain": "90", "mains_hz": "60"})
        self.assertEqual((90, 2), (cam.state["gain"], cam.state["power_line_frequency"]))


if __name__ == "__main__":
    unittest.main()
