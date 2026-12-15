"""Sensor HDR of the Camera Module 3: switched before the camera opens, switched back after it closes, and never an error."""

import os
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam import sources  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.profilecheck import capture_conditions, check_profile  # noqa: E402
from ambicam.sensorhdr import CONTROL, SensorHdr  # noqa: E402
from ambicam.sources import FrameSource, SimulatedRoom  # noqa: E402

LAYOUT = dict(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2)
STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")


class FakeV4l2:
    """A stand-in for `v4l2-ctl` and the device files: which sub-device has the control, what value it has, what goes wrong."""

    def __init__(self, devices=("/dev/v4l-subdev0", "/dev/v4l-subdev1", "/dev/v4l-subdev2"), hdr_device="/dev/v4l-subdev2",
                 value=0, tool=True, set_error=None, ignore_set=False, timeout=False, list_returncode=0, grabbed=False):
        self.devices, self.hdr_device, self.value = list(devices), hdr_device, value
        self.tool, self.set_error, self.ignore_set, self.timeout = tool, set_error, ignore_set, timeout
        self.list_returncode = list_returncode
        self.grabbed = grabbed  # the camera is open in some program: the control is locked
        self.calls: list[list[str]] = []

    def which(self, name):
        return "/usr/bin/v4l2-ctl" if self.tool and name == "v4l2-ctl" else None

    def find_devices(self, pattern):
        return list(self.devices)

    def run(self, cmd, **kw):
        self.calls.append(list(cmd))
        if self.timeout:
            raise subprocess.TimeoutExpired(cmd, 5)
        dev = cmd[cmd.index("-d") + 1]
        if "-l" in cmd:
            text = "User Controls\n\n      brightness 0x00980900 (int)    : min=0 max=255 value=128\n"
            if dev == self.hdr_device:
                flags = ("grabbed, " if self.grabbed else "") + "modify-layout, has-min-max"
                text += f"      wide_dynamic_range 0x009a0915 (bool)   : default=0 value={self.value} flags={flags}\n"
            return subprocess.CompletedProcess(cmd, self.list_returncode, text, "")
        if "-C" in cmd:
            return subprocess.CompletedProcess(cmd, 0, f"wide_dynamic_range: {self.value}\n", "")
        if "--set-ctrl" in cmd:
            if self.grabbed:  # what the real tool says for a locked control
                return subprocess.CompletedProcess(cmd, 1, "", "VIDIOC_S_EXT_CTRLS: failed: Device or resource busy")
            if self.set_error:
                return subprocess.CompletedProcess(cmd, 1, "", self.set_error)
            if not self.ignore_set:
                self.value = int(cmd[cmd.index("--set-ctrl") + 1].split("=")[1])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)

    def hdr(self, **kw) -> SensorHdr:
        return SensorHdr(run=self.run, find_devices=self.find_devices, which=self.which, **kw)

    def sets(self):
        return [c[c.index("--set-ctrl") + 1] for c in self.calls if "--set-ctrl" in c]


class SensorHdrTest(unittest.TestCase):
    def test_it_finds_the_sub_device_with_the_control_among_several(self):
        v = FakeV4l2()
        h = v.hdr()
        self.assertEqual("/dev/v4l-subdev2", h.find())
        self.assertEqual("/dev/v4l-subdev2", h.device)

    def test_switching_on_sets_it_verifies_it_and_remembers_that_it_was_us(self):
        v = FakeV4l2()
        h = v.hdr()
        state = h.apply(True)
        self.assertEqual({"requested": True, "active": True, "device": "/dev/v4l-subdev2", "note": ""}, state)
        self.assertEqual(["wide_dynamic_range=1"], v.sets())
        self.assertEqual(1, v.value)
        self.assertTrue(h.enabled_by_us)

    def test_release_switches_back_only_when_it_was_us(self):
        v = FakeV4l2()
        h = v.hdr()
        h.apply(True)
        h.release()
        self.assertEqual(["wide_dynamic_range=1", "wide_dynamic_range=0"], v.sets())
        self.assertEqual(0, v.value)
        h.release()  # twice: nothing more happens
        self.assertEqual(2, len(v.sets()))
        already = FakeV4l2(value=1)  # somebody else switched it on: we want it, it is on, we leave it as we found it
        h2 = already.hdr()
        self.assertTrue(h2.apply(True)["active"])
        h2.release()
        self.assertEqual([], already.sets())
        self.assertEqual(1, already.value)

    def test_not_wanted_and_off_does_not_touch_anything(self):
        v = FakeV4l2(value=0)
        state = v.hdr().apply(False)
        self.assertEqual({"requested": False, "active": False, "device": "/dev/v4l-subdev2", "note": ""}, state)
        self.assertEqual([], v.sets())

    def test_not_wanted_but_left_on_by_a_crash_is_switched_off(self):
        v = FakeV4l2(value=1)
        state = v.hdr().apply(False)
        self.assertFalse(state["active"])
        self.assertEqual(["wide_dynamic_range=0"], v.sets())
        self.assertEqual(0, v.value)

    def test_without_the_tool_it_says_so_and_does_not_fail(self):
        v = FakeV4l2(tool=False)
        state = v.hdr().apply(True)
        self.assertFalse(state["active"])
        self.assertIn("v4l-utils", state["note"])
        self.assertEqual([], v.calls)
        quiet = v.hdr().apply(False)  # nothing wanted: silent
        self.assertEqual("", quiet["note"])

    def test_a_camera_without_the_control_says_so(self):
        v = FakeV4l2(hdr_device=None)
        state = v.hdr().apply(True)
        self.assertFalse(state["active"])
        self.assertIn("keinen Sensor-HDR-Modus", state["note"])
        self.assertEqual("", v.hdr().apply(False)["note"])
        self.assertEqual([], v.sets())

    def test_no_sensor_devices_at_all(self):
        v = FakeV4l2(devices=())
        self.assertIn("Keine Sensor-Geräte", v.hdr().apply(True)["note"])

    def test_a_refused_set_is_reported_with_the_reason_and_it_does_not_count_as_ours(self):
        v = FakeV4l2(set_error="VIDIOC_S_EXT_CTRLS: Permission denied")
        h = v.hdr()
        state = h.apply(True)
        self.assertFalse(state["active"])
        self.assertIn("Permission denied", state["note"])
        self.assertFalse(h.enabled_by_us)
        h.release()
        self.assertEqual(["wide_dynamic_range=1"], v.sets())  # no attempt to "switch it back"

    def test_a_sensor_that_does_not_take_it(self):
        v = FakeV4l2(ignore_set=True)
        state = v.hdr().apply(True)
        self.assertFalse(state["active"])
        self.assertIn("nicht übernommen", state["note"])

    def test_a_tool_that_hangs(self):
        state = FakeV4l2(timeout=True).hdr().apply(True)
        self.assertFalse(state["active"])
        self.assertIn("Zeitüberschreitung", state["note"])

    def test_a_listing_that_fails_means_no_control_found(self):
        state = FakeV4l2(list_returncode=1).hdr().apply(True)
        self.assertFalse(state["active"])
        self.assertTrue(state["note"])

    def test_a_locked_control_is_not_touched_and_the_note_says_the_camera_is_in_use(self):
        """As on the Pi while the service has the camera open: flags=grabbed, modify-layout, has-min-max."""
        v = FakeV4l2(grabbed=True)
        h = v.hdr()
        state = h.apply(True)
        self.assertFalse(state["active"])
        self.assertIn("gesperrt", state["note"])
        self.assertIn("geöffnet", state["note"])
        self.assertEqual([], v.sets(), "no attempt: it would only fail")
        self.assertFalse(h.enabled_by_us)
        h.release()
        self.assertEqual([], v.sets())

    def test_a_locked_control_that_is_already_as_wanted_is_fine(self):
        on = FakeV4l2(grabbed=True, value=1)
        state_on = on.hdr().apply(True)                          # on, wanted on: nothing to change
        self.assertTrue(state_on["active"])
        self.assertEqual("", state_on["note"], "no complaint about the lock when nothing has to change")
        off = FakeV4l2(grabbed=True, value=0)
        state = off.hdr().apply(False)                           # off, wanted off
        self.assertEqual("", state["note"])
        self.assertEqual([], on.sets() + off.sets())

    def test_a_locked_control_that_is_on_but_not_wanted_is_left_alone_without_an_error(self):
        v = FakeV4l2(grabbed=True, value=1)
        state = v.hdr().apply(False)
        self.assertEqual("", state["note"])  # not wanted: no complaint
        self.assertEqual([], v.sets())

    def test_the_lock_is_asked_every_time(self):
        v = FakeV4l2(grabbed=True)
        h = v.hdr()
        self.assertIn("gesperrt", h.apply(True)["note"])
        v.grabbed = False  # the other program closed the camera
        self.assertTrue(h.apply(True)["active"])
        self.assertEqual(["wide_dynamic_range=1"], v.sets())

    def test_the_real_listing_of_the_users_pi(self):
        """The text `v4l2-ctl -l` printed on his Pi: found, and read as locked."""
        line = "             wide_dynamic_range 0x009a0915 (bool)   : default=0 value=0 flags=grabbed, modify-layout, has-min-max"

        def run(cmd, **kw):
            dev = cmd[cmd.index("-d") + 1]
            return subprocess.CompletedProcess(cmd, 0, line + "\n" if dev == "/dev/v4l-subdev0" else "", "")
        h = SensorHdr(run=run, find_devices=lambda p: ["/dev/v4l-subdev1", "/dev/v4l-subdev0"], which=lambda n: "/usr/bin/v4l2-ctl")
        self.assertEqual("/dev/v4l-subdev0", h.find())
        self.assertTrue(h.is_grabbed())

    def test_the_value_is_read_back_whatever_the_format(self):
        for text in ("wide_dynamic_range: 1\n", "wide_dynamic_range=1", "wide_dynamic_range : 1  \n"):
            v = FakeV4l2()
            h = v.hdr()
            h.find()
            with mock.patch.object(h, "_v4l2", return_value=subprocess.CompletedProcess([], 0, text, "")):
                self.assertEqual(1, h.read(), text)


class PiSourceTest(unittest.TestCase):
    """The order at the real camera: HDR on BEFORE the camera object exists, HDR off AFTER it was closed."""

    def make(self, v, cfg=None):
        events = []

        class Cam:
            camera_controls = {}

            def __init__(self):
                events.append("camera opened")

            def create_video_configuration(self, **kw):
                return kw

            def configure(self, conf):
                events.append("configure")

            def set_controls(self, controls):
                pass

            def start(self):
                events.append("start")

            def stop(self):
                events.append("stop")

            def close(self):
                events.append("camera closed")

        fake = types.ModuleType("picamera2")
        fake.Picamera2 = Cam
        hdr = v.hdr()
        real_set = hdr._set
        hdr._set = lambda value: (events.append(f"hdr={value}"), real_set(value))[1]
        with mock.patch.dict(sys.modules, {"picamera2": fake}):
            src = sources.PiCameraSource(cfg or Config(sensor_hdr=True), hdr=hdr)
        return src, events

    def test_hdr_is_on_before_the_camera_opens_and_off_after_it_closes(self):
        v = FakeV4l2()
        src, events = self.make(v)
        self.assertEqual(["hdr=1", "camera opened", "configure", "start"], events)
        self.assertTrue(src.hdr_state["active"])
        src.power_down()
        self.assertEqual(["hdr=1", "camera opened", "configure", "start", "stop", "camera closed", "hdr=0"], events)
        self.assertEqual(0, v.value)

    def test_power_up_applies_the_setting_of_the_moment(self):
        v = FakeV4l2()
        src, events = self.make(v)
        src.power_down()
        fake = types.ModuleType("picamera2")
        fake.Picamera2 = type("Cam", (), {
            "camera_controls": {}, "create_video_configuration": lambda self, **kw: kw, "configure": lambda self, c: None,
            "set_controls": lambda self, c: None, "start": lambda self: None, "stop": lambda self: None,
            "close": lambda self: None})
        with mock.patch.dict(sys.modules, {"picamera2": fake}):
            src.power_up(Config(sensor_hdr=False))  # switched off in the meantime
        self.assertEqual(0, v.value)
        self.assertFalse(src.hdr_state["active"])
        with mock.patch.dict(sys.modules, {"picamera2": fake}):
            src.power_down()
            src.power_up(Config(sensor_hdr=True))
        self.assertEqual(1, v.value)
        self.assertTrue(src.hdr_state["active"])

    def test_a_camera_that_does_not_open_does_not_leave_hdr_on(self):
        v = FakeV4l2()

        class Broken:
            def __init__(self):
                raise RuntimeError("keine Kamera")

        fake = types.ModuleType("picamera2")
        fake.Picamera2 = Broken
        with mock.patch.dict(sys.modules, {"picamera2": fake}):
            with self.assertRaises(RuntimeError):
                sources.PiCameraSource(Config(sensor_hdr=True), hdr=v.hdr())
        self.assertEqual(0, v.value)

    def test_the_camera_runs_in_its_normal_mode_when_hdr_is_not_possible_and_says_why(self):
        src, events = self.make(FakeV4l2(tool=False))
        self.assertEqual(["camera opened", "configure", "start"], events)  # it opened anyway
        self.assertFalse(src.hdr_state["active"])
        self.assertEqual(1, len(src.notes))
        self.assertIn("v4l-utils", src.notes[0])
        self.assertIn("normalen Modus", src.notes[0])

    def test_notes(self):
        src, _ = self.make(FakeV4l2())
        self.assertIn("Sensor-HDR ist an", src.notes[0])
        self.assertIn("2304", src.notes[0])
        off, _ = self.make(FakeV4l2(), cfg=Config(sensor_hdr=False))
        self.assertEqual([], off.notes)

    def test_hdr_left_on_is_switched_off_when_it_is_not_wanted(self):
        v = FakeV4l2(value=1)
        self.make(v, cfg=Config(sensor_hdr=False))
        self.assertEqual(0, v.value)

    def test_default_is_off(self):
        self.assertFalse(Config().sensor_hdr)
        self.assertIn("sensor_hdr", Config().settings_dict())
        self.assertNotIn("sensor_hdr", Config().calibration_dict())
        self.assertTrue(sources.PiCameraSource.supports_sensor_hdr)
        self.assertFalse(FrameSource.supports_sensor_hdr)
        self.assertFalse(SimulatedRoom().supports_sensor_hdr)


class HdrSource(SimulatedRoom):
    """A camera that has the setting, and notes when it is closed and opened."""

    supports_sensor_hdr = True
    can_power_down = True

    def __init__(self):
        super().__init__(fps=60)
        self.events = []

    def power_down(self):
        self.events.append("down")

    def power_up(self, cfg):
        self.events.append(("up", cfg.sensor_hdr))


class ReopenTest(unittest.TestCase):
    def app(self, source):
        app = Ambilight(Config(**LAYOUT), None, source, send=False)
        app.start()
        self.addCleanup(lambda: (app.stop(), app.join(timeout=2)))
        return app

    def wait(self, predicate, timeout=6.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def test_changing_the_setting_closes_and_opens_the_camera_with_the_new_value(self):
        src = HdrSource()
        app = self.app(src)
        app.update_config({"sensor_hdr": True})
        self.assertTrue(self.wait(lambda: ("up", True) in src.events), src.events)
        self.assertEqual(["down", ("up", True)], src.events)
        app.update_config({"sensor_hdr": False})
        self.assertTrue(self.wait(lambda: ("up", False) in src.events), src.events)
        self.assertEqual(["down", ("up", True), "down", ("up", False)], src.events)

    def test_an_unrelated_change_does_not_touch_the_camera(self):
        src = HdrSource()
        app = self.app(src)
        app.update_config({"brightness": 0.3})
        app.update_config({"sensor_hdr": False})  # not a change
        time.sleep(0.4)
        self.assertEqual([], src.events)

    def test_a_camera_without_the_option_is_not_reopened(self):
        room = SimulatedRoom(fps=60)
        events = []
        room.power_down = lambda: events.append("down")
        app = self.app(room)
        app.update_config({"sensor_hdr": True})
        time.sleep(0.4)
        self.assertEqual([], events)

    def test_with_ambicam_off_the_camera_opens_with_the_new_value_when_it_goes_on(self):
        src = HdrSource()
        app = self.app(src)
        app.update_config({"camera_enabled": False})
        self.assertTrue(self.wait(lambda: "down" in src.events), src.events)
        src.events.clear()
        app.update_config({"sensor_hdr": True})
        time.sleep(0.5)
        self.assertEqual([], src.events, "it is off: nothing to reopen")
        app.update_config({"camera_enabled": True})
        self.assertTrue(self.wait(lambda: ("up", True) in src.events), src.events)


class ProfileTest(unittest.TestCase):
    def cfg(self, hdr_now, stored):
        profile = {"conditions": stored, "patches": [], "xs": [], "ys": [], "matrix": []}
        return Config(color_profile=profile, exposure_us=700, analogue_gain=1.1, colour_gains=[2.2, 1.5], sensor_hdr=hdr_now)

    BASE = dict(camera="picamera", exposure_us=700, analogue_gain=1.1, colour_gains=[2.2, 1.5])

    def test_it_is_part_of_what_the_profile_remembers(self):
        self.assertTrue(capture_conditions(Config(sensor_hdr=True))["sensor_hdr"])
        self.assertFalse(capture_conditions(Config())["sensor_hdr"])
        self.assertNotIn("sensor_hdr", capture_conditions(Config(camera="usb")))

    def test_a_profile_made_without_hdr_does_not_fit_with_it(self):
        c = check_profile(self.cfg(True, dict(self.BASE, sensor_hdr=False)))
        self.assertEqual("mismatch", c["state"])
        self.assertTrue(any("Sensor-HDR war beim Profil aus, jetzt ist er an" in m for m in c["messages"]), c["messages"])

    def test_and_the_other_way_round(self):
        c = check_profile(self.cfg(False, dict(self.BASE, sensor_hdr=True)))
        self.assertTrue(any("beim Profil an, jetzt ist er aus" in m for m in c["messages"]), c["messages"])

    def test_the_same_is_fine_and_an_old_profile_without_the_key_counts_as_off(self):
        self.assertEqual("ok", check_profile(self.cfg(True, dict(self.BASE, sensor_hdr=True)))["state"])
        self.assertEqual("ok", check_profile(self.cfg(False, dict(self.BASE)))["state"])  # no key: was off
        self.assertEqual("mismatch", check_profile(self.cfg(True, dict(self.BASE)))["state"])


class CalibrationWarningTest(unittest.TestCase):
    """Measured on his camera: with sensor HDR on (and 1/60 s) the mean error was 20.0 instead of 3.3; the camera lifts dark colors
    and squeezes the bright ones (white 203, gray 192 -> 198), which a profile cannot undo. The calibration says so."""

    def test_the_warning_only_for_hdr_and_only_when_the_error_is_high(self):
        from ambicam.calibration import HDR_ERROR_LIMIT, hdr_warning

        self.assertIsNone(hdr_warning(False, 20.0), "without HDR the warning would be a lie")
        self.assertIsNone(hdr_warning(True, 3.3))
        self.assertIsNone(hdr_warning(True, HDR_ERROR_LIMIT))
        text = hdr_warning(True, 19.98)
        self.assertIn("ΔE 20.0", text)
        self.assertIn("ohne Sensor-HDR", text)

    def test_the_result_of_a_calibration_carries_it(self):
        from test_calibration import FakeTv
        from test_colorprofile import CAM_GAMMA, CAM_MATRIX

        from ambicam import calibration
        from ambicam.calibration import run_color_calibration

        real = calibration.build_profile

        def worse(measured):
            profile, report = real(measured)
            report["mean"]["after"] = 19.98  # as measured on the real camera with HDR on
            return profile, report

        for hdr, expected in ((True, True), (False, False)):
            room = SimulatedRoom(fps=60, wall=150, distractors=True)
            room.set_response(CAM_MATRIX, CAM_GAMMA)
            app = Ambilight(Config(sensor_hdr=hdr, **LAYOUT), None, room, send=False)
            app.start()
            try:
                with mock.patch.object(calibration, "build_profile", side_effect=worse):
                    result = run_color_calibration(app, FakeTv(room), settle_s=0.1, wake_wait_s=0.0)
            finally:
                app.stop()
                app.join(timeout=2)
            self.assertEqual(expected, any("Sensor-HDR ist an" in w for w in result["warnings"]), (hdr, result["warnings"]))


class PageAndStatusTest(unittest.TestCase):
    def test_the_status_tells_the_state(self):
        src = HdrSource()
        src.hdr_state = {"requested": True, "active": False, "device": None, "note": "v4l2-ctl fehlt"}
        app = Ambilight(Config(**LAYOUT), None, src, send=False)
        cam = app.status()["camera"]
        self.assertTrue(cam["supports_sensor_hdr"])
        self.assertEqual("v4l2-ctl fehlt", cam["sensor_hdr"]["note"])
        plain = Ambilight(Config(**LAYOUT), None, SimulatedRoom(), send=False).status()["camera"]
        self.assertFalse(plain["supports_sensor_hdr"])
        self.assertIsNone(plain["sensor_hdr"])

    def test_the_page_has_the_checkbox_for_the_pi_camera_only_and_shows_the_state(self):
        with open(STATIC, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('data-cam="pi" title=', html)
        self.assertIn('<input type="checkbox" name="sensor_hdr"> Sensor-HDR (Camera Module 3, Test)', html)
        self.assertIn('id="hdrNote"', html)
        self.assertIn("Sensor-HDR angefordert, aber nicht aktiv", html)
        self.assertNotIn("nennt die Farbtemperatur", html)  # the old text of the white balance button is gone


if __name__ == "__main__":
    unittest.main()
