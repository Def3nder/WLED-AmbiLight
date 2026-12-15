"""The "AmbiCam" switch: off = the camera is switched off completely; measurements switch it on for as long as they run."""

import json
import os
import sys
import threading
import time
import types
import unittest
import urllib.request
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_flip import STANDARD  # noqa: E402
from test_smoothing_mqtt import HAVE_PAHO  # noqa: E402
from test_usbcam import FakeCam, FakeCapture  # noqa: E402

from ambicam import pipeline, sources, usbcam  # noqa: E402
from ambicam.config import CALIBRATION_KEYS, Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, FrameSource, SimulatedRoom, render_room  # noqa: E402
from ambicam.web import serve  # noqa: E402

DELAY = 0.4  # the grace time before the camera really goes off, shortened for the tests


class PowerSource(FrameSource):
    """A camera that can be switched off completely, and notes everything that happens to it."""

    can_power_down = True
    supports_controls = False
    supports_colour_gains = True  # the white balance is mocked in the tests that need it (it needs a screen to measure)

    def __init__(self, frame=STANDARD, fps=60.0):
        self.frame, self.period = frame, 1.0 / fps
        self.powered = True
        self.events: list[str] = []
        self.reads = 0
        self.cfgs: list[Config] = []
        self.fail_power_up = 0
        self._next = time.monotonic()

    def read(self):
        if not self.powered:
            return None
        delay = self._next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next = max(self._next + self.period, time.monotonic())
        self.reads += 1
        return self.frame.copy()

    def power_down(self):
        self.events.append("down")
        self.powered = False

    def power_up(self, cfg):
        if self.fail_power_up > 0:
            self.fail_power_up -= 1
            raise RuntimeError("Kamera belegt")
        self.events.append("up")
        self.cfgs.append(cfg)
        self.powered = True

    def close(self):
        self.events.append("close")
        self.powered = False


def wait_until(predicate, timeout=6.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def make_app(source=None, **cfg_kw):
    cfg_kw.setdefault("corners", SIM_CORNERS.tolist())
    cfg_kw.setdefault("letterbox", False)
    cfg = Config(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6, smoothing_mode="off", **cfg_kw)
    return Ambilight(cfg, None, source or PowerSource(), send=False)


class CameraPowerBase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(pipeline, "CAMERA_OFF_DELAY", DELAY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = None

    def start(self, source=None, **cfg_kw):
        self.app = make_app(source, **cfg_kw)
        self.src = self.app.source
        self.app.start()
        self.addCleanup(self.stop)
        return self.app

    def stop(self):
        if self.app is not None:
            self.app.stop()
            self.app.join(timeout=3)


class SwitchTest(CameraPowerBase):
    def test_default_is_on_and_belongs_to_the_settings(self):
        self.assertTrue(Config().camera_enabled)
        self.assertTrue(Config().enabled)
        self.assertNotIn("camera_enabled", CALIBRATION_KEYS)
        self.assertIn("camera_enabled", Config().settings_dict())

    def test_running_camera_delivers_frames(self):
        app = self.start()
        self.assertTrue(wait_until(lambda: self.src.reads > 5))
        self.assertTrue(app.camera_on)

    def test_switching_off_stops_the_camera_completely(self):
        app = self.start()
        self.assertTrue(wait_until(lambda: self.src.reads > 5))
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.src.powered), "the camera was not switched off")
        self.assertEqual(["down"], self.src.events)
        self.assertFalse(app.camera_on)
        reads = self.src.reads
        time.sleep(0.5)
        self.assertEqual(reads, self.src.reads, "frames were still read from a switched-off camera")
        self.assertEqual(0.0, app.stats["fps"])
        self.assertEqual(0.0, app.stats["process_ms"])
        self.assertFalse(app.status()["camera_on"])

    def test_switching_on_again_starts_it_with_the_current_settings(self):
        app = self.start()
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.src.powered))
        app.update_config({"camera_enabled": True, "exposure_us": 4166})  # changed while the camera was off
        self.assertTrue(wait_until(lambda: self.src.powered and app.camera_on), "the camera did not come back")
        self.assertEqual(["down", "up"], self.src.events)
        self.assertEqual(4166, self.src.cfgs[-1].exposure_us)
        before = self.src.reads
        self.assertTrue(wait_until(lambda: self.src.reads > before + 5), "no frames after switching on")
        self.assertTrue(app.status()["camera_on"])

    def test_a_quick_off_and_on_does_not_restart_the_camera(self):
        app = self.start()
        app.update_config({"camera_enabled": False})
        time.sleep(DELAY / 4)
        app.update_config({"camera_enabled": True})
        time.sleep(DELAY * 2)
        self.assertEqual([], self.src.events)
        self.assertTrue(self.src.powered)

    def test_starting_with_the_switch_off_switches_the_camera_off(self):
        app = self.start(camera_enabled=False)
        self.assertTrue(wait_until(lambda: not self.src.powered))
        self.assertFalse(app.camera_on)

    def test_the_ambilight_switch_does_not_touch_the_camera(self):
        app = self.start()
        app.update_config({"enabled": False})  # "Ambilight" = the WLED output, not the camera
        time.sleep(DELAY * 3)
        self.assertEqual([], self.src.events)
        self.assertTrue(app.camera_on)
        reads = self.src.reads
        time.sleep(0.3)
        self.assertGreater(self.src.reads, reads)

    def test_nothing_is_sent_to_the_leds_without_a_camera(self):
        app = self.start()
        self.assertTrue(wait_until(lambda: app.smoother.current is not None))
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.src.powered))
        self.assertTrue(wait_until(lambda: app.output_tick(time.monotonic()) is None if hasattr(app, "output_tick") else True))

    def test_a_failing_start_is_reported_and_tried_again(self):
        app = self.start()
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.src.powered))
        self.src.fail_power_up = 1
        app.update_config({"camera_enabled": True})
        self.assertTrue(wait_until(lambda: "Kamera belegt" in str(app.stats["error"])), app.stats)
        self.assertFalse(app.camera_on)
        app._wake.set()  # do not wait for the retry pause
        self.assertTrue(wait_until(lambda: app.camera_on and self.src.powered))
        self.assertIsNone(app.stats["error"])

    def test_closing_the_program_with_the_camera_off_is_fine(self):
        app = self.start()
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.src.powered))
        self.stop()
        self.assertIn("close", self.src.events)

    def test_switching_on_wakes_the_idle_camera_loop_at_once(self):
        with mock.patch.object(pipeline, "CAMERA_IDLE_POLL", 5.0):  # without the wake-up it would take up to 5 s
            app = self.start()
            time.sleep(0.2)
            app.update_config({"camera_enabled": False})
            self.assertTrue(wait_until(lambda: not self.src.powered))
            time.sleep(0.6)  # now the loop sits in its long wait
            started = time.monotonic()
            app.update_config({"camera_enabled": True})
            self.assertTrue(wait_until(lambda: app.camera_on, timeout=2.0), "the loop did not wake up")
            self.assertLess(time.monotonic() - started, 2.0)

    def test_the_letterbox_detector_starts_fresh_when_the_camera_comes_back(self):
        app = self.start(letterbox=True)  # (with the detector off it is reset by every settings change anyway)
        app.letterbox._current = (14, 0)
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.src.powered))
        app.update_config({"camera_enabled": True})
        self.assertTrue(wait_until(lambda: app.camera_on))
        self.assertEqual((0, 0), app.letterbox._current)


class MeasurementsTest(CameraPowerBase):
    def off(self, app):
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.src.powered))

    def test_a_measurement_switches_the_camera_on_and_it_goes_off_again(self):
        app = self.start()
        self.off(app)
        with app.camera_needed():
            self.assertTrue(self.src.powered and app.camera_on)
            seq = app.frame_seq
            self.assertTrue(wait_until(lambda: app.frame_seq > seq))  # real frames are arriving
        self.assertTrue(wait_until(lambda: not self.src.powered), "the camera stayed on after the measurement")
        self.assertEqual(["down", "up", "down"], self.src.events)

    def test_capture_average_works_with_the_camera_off(self):
        app = self.start()
        self.off(app)
        reads, events = self.src.reads, list(self.src.events)
        image = app.capture_average(3)
        self.assertEqual(STANDARD.shape, image.shape)
        self.assertEqual(events + ["up"], self.src.events, "the camera was not switched on for the picture")
        self.assertGreaterEqual(self.src.reads, reads + 3, "a stale picture was returned instead of fresh frames")
        self.assertTrue(wait_until(lambda: not self.src.powered))

    def test_what_needs_a_picture_holds_the_camera_for_its_whole_run(self):
        app = self.start()
        self.off(app)
        seen = []
        app._autodetect_corners = lambda progress: seen.append(("autodetect", app._holds)) or (None, None)
        app.autodetect_corners()
        app._balance_on_screen = lambda: seen.append(("awb", app._holds)) or [1.8, 1.6]
        app.camera_auto_white()
        self.assertEqual([("autodetect", 1), ("awb", 1)], seen)  # one hold each, covering several captures and settings
        self.assertEqual(0, app._holds)

    def test_the_camera_is_not_switched_off_while_a_measurement_holds_it(self):
        app = self.start()
        self.off(app)
        with app.camera_needed():
            app._power_down_camera()  # e.g. the loop decided just before the measurement asked
            self.assertTrue(self.src.powered and app.camera_on)

    def test_overlapping_measurements_keep_the_camera_on_until_the_last_one_ends(self):
        app = self.start()
        self.off(app)
        with app.camera_needed():
            with app.camera_needed():
                pass
            time.sleep(DELAY * 2)
            self.assertTrue(self.src.powered, "the camera went off while a measurement was still running")
        self.assertTrue(wait_until(lambda: not self.src.powered))

    def test_the_hold_is_released_when_a_measurement_fails(self):
        app = self.start()
        self.off(app)
        with self.assertRaises(ValueError):
            with app.camera_needed():
                raise ValueError("kaputt")
        self.assertEqual(0, app._holds)
        self.assertTrue(wait_until(lambda: not self.src.powered))

    def test_a_camera_that_cannot_be_started_makes_the_measurement_fail_with_the_reason(self):
        app = self.start()
        self.off(app)
        self.src.fail_power_up = 1000
        with self.assertRaises(RuntimeError) as ctx:
            with app.camera_needed(timeout=0.8):
                pass
        self.assertIn("Kamera", str(ctx.exception))
        self.assertEqual(0, app._holds)

    def test_camera_white_balance_works_with_the_camera_off(self):
        app = self.start()
        self.off(app)
        seen = []
        app._balance_on_screen = lambda: seen.append((self.src.powered, app.camera_on)) or [1.8, 1.6]
        self.assertEqual([1.8, 1.6], app.camera_auto_white())
        self.assertEqual([(True, True)], seen)  # switched on for it, and off again afterwards
        self.assertTrue(wait_until(lambda: not self.src.powered))

    def test_corner_detection_works_with_the_camera_off(self):
        room = render_room(np.zeros((540, 960, 3), np.uint8), wall=160, distractors=True, seed=1)  # TV off, bright wall
        app = self.start(PowerSource(frame=room))
        from test_calibration import tv_that_cannot_be_reached

        tv_that_cannot_be_reached(app)  # the detection needs a TV address; the TV does not answer: fallback
        self.off(app)
        corners, method = app.autodetect_corners()
        self.assertEqual("dunkel", method)
        self.assertLess(float(np.abs(np.asarray(corners) - SIM_CORNERS).max()), 5.0)
        self.assertTrue(wait_until(lambda: not self.src.powered))

    def test_calibration_runs_with_the_camera_off(self):
        from ambicam import calibration

        app = self.start()
        self.off(app)
        seen = []

        def runner(app_, tv, settle, wake, progress=None):
            seen.append((self.src.powered, app_.camera_on))
            return {"ok": True}

        with mock.patch.dict(calibration.__dict__, {"run_calibration": runner}):
            calibration.start(app, tv=object())
            self.assertTrue(wait_until(lambda: not app.calibration.get("running", True) and seen))
        self.assertEqual([(True, True)], seen)
        self.assertTrue(wait_until(lambda: not self.src.powered))

    def test_no_drift_check_without_a_current_picture(self):
        room = render_room(np.zeros((540, 960, 3), np.uint8), wall=160, distractors=True, seed=1)  # TV off in daylight
        app = self.start(PowerSource(frame=room))
        self.assertTrue(wait_until(lambda: app.rect is not None))
        self.assertIsNotNone(app.check_drift(), "with a running camera this picture allows a drift check")
        self.off(app)
        self.assertIsNone(app.check_drift())  # the last picture is old: it must not be compared


class WebTest(CameraPowerBase):
    def post(self, server, path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def get(self, server, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}{path}", timeout=30) as r:
            return json.load(r)

    def test_the_page_switch_turns_the_camera_off_and_the_status_says_so(self):
        app = self.start()
        server = serve(app, "127.0.0.1", 0)
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        self.assertTrue(self.get(server, "/api/status")["camera_on"])
        self.post(server, "/api/config", {"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not self.get(server, "/api/status")["camera_on"]))
        status = self.get(server, "/api/status")
        self.assertFalse(status["config"]["camera_enabled"])
        self.assertFalse(status["config"]["enabled"])  # the Ambilight switch follows (see test_switch_coupling)
        self.assertFalse(self.src.powered)

    def test_page_has_the_switch_and_the_chip(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="cameraEnabled"', html)
        self.assertIn('$("#cameraEnabled").onchange = flip("camera_enabled");', html)
        self.assertIn("[key]: e.target.checked", html)
        self.assertIn("Kamera aus (AmbiCam aus)", html)
        self.assertIn("cfg.camera_enabled", html)


class SourcesTest(unittest.TestCase):
    def test_pi_camera_is_released_and_opened_again(self):
        made = []

        class Cam:
            camera_controls = {}

            def __init__(self):
                self.calls = []
                made.append(self)

            def create_video_configuration(self, **kw):
                return kw

            def configure(self, conf):
                self.calls.append("configure")

            def set_controls(self, controls):
                self.calls.append(("controls", controls.get("ExposureTime")))

            def start(self):
                self.calls.append("start")

            def stop(self):
                self.calls.append("stop")

            def close(self):
                self.calls.append("close")

            def capture_array(self, name):
                return np.zeros((8, 8, 3), np.uint8)

        fake = types.ModuleType("picamera2")
        fake.Picamera2 = Cam
        with mock.patch.dict(sys.modules, {"picamera2": fake}):
            src = sources.PiCameraSource(Config(exposure_us=4000))
            self.assertTrue(src.can_power_down)
            self.assertIsNotNone(src.read())
            src.power_down()
            self.assertEqual(["configure", ("controls", 4000), "start", "stop", "close"], made[0].calls)  # released
            self.assertIsNone(src.cam)
            self.assertIsNone(src.read())
            src.apply_controls(Config(exposure_us=8000))  # no crash, nothing set
            src.power_down()  # twice is fine
            src.power_up(Config(exposure_us=2000))
            self.assertEqual(2, len(made))  # a new camera object
            self.assertIn(("controls", 2000), made[1].calls)  # with the settings of the moment
            self.assertEqual("start", made[1].calls[-1])
            self.assertIsNotNone(src.read())
            src.power_up(Config())  # already on: nothing happens
            self.assertEqual(2, len(made))
            src.close()
            self.assertEqual("close", made[1].calls[-1])

    def test_usb_camera_is_released_and_opened_again_with_the_settings(self):
        cam = FakeCam()
        opened = []

        class Capture(FakeCapture):
            def __init__(self, target, backend=None):
                super().__init__(target, backend)
                opened.append(self)

        with mock.patch.object(usbcam, "IS_WINDOWS", False), mock.patch.object(usbcam.cv2, "VideoCapture", Capture):
            src = usbcam.UsbCameraSource(Config(usb_gain=64), "/dev/video0", run=cam, filter_stderr=False)
            self.assertTrue(src.can_power_down)
            self.assertIsNotNone(src.read())
            src.power_down()
            self.assertTrue(opened[0].released)
            self.assertIsNone(src.read())
            sets_before = len(cam.sets)
            src.apply_controls(Config(usb_gain=10))  # off: nothing is sent to the device
            self.assertEqual(sets_before, len(cam.sets))
            src.power_down()
            src.power_up(Config(usb_gain=90))
            self.assertEqual(2, len(opened))
            self.assertEqual(90, cam.state["gain"])  # the settings of the moment are applied again
            self.assertIsNotNone(src.read())
            src.close()
            self.assertTrue(opened[1].released)

    def test_a_video_file_cannot_be_switched_off_only_a_camera_index_can(self):
        class Cap:
            def __init__(self, target):
                self.target, self.released = target, False

            def isOpened(self):
                return True

            def set(self, *a):
                return True

            def get(self, prop):
                return 25.0

            def read(self):
                return True, np.zeros((4, 4, 3), np.uint8)

            def release(self):
                self.released = True

        with mock.patch.object(sources.cv2, "VideoCapture", Cap):
            video = sources.OpenCvSource("film.mp4", Config())
            device = sources.OpenCvSource("0", Config())
            self.assertFalse(video.can_power_down)
            self.assertTrue(device.can_power_down)
            video.power_down()
            self.assertIsNotNone(video.cap)  # a file just goes on
            first = device.cap
            device.power_down()
            self.assertTrue(first.released)
            self.assertIsNone(device.read())
            device.power_up(Config())
            self.assertIsNotNone(device.read())

    def test_sources_that_cannot_power_down_are_just_not_read_while_off(self):
        room = SimulatedRoom(fps=60)
        self.assertFalse(room.can_power_down)
        room.power_down()
        room.power_up(Config())  # harmless no-ops
        self.assertIsNotNone(room.read())


class LoopWithoutPowerSupportTest(CameraPowerBase):
    def test_a_simulated_camera_is_paused_while_off(self):
        room = SimulatedRoom(fps=60)
        counter = {"n": 0}
        original = room.read

        def counting():
            counter["n"] += 1
            return original()

        room.read = counting
        app = self.start(room)
        self.assertTrue(wait_until(lambda: counter["n"] > 5))
        app.update_config({"camera_enabled": False})
        self.assertTrue(wait_until(lambda: not app.camera_on))
        n = counter["n"]
        time.sleep(0.5)
        self.assertEqual(n, counter["n"])
        app.update_config({"camera_enabled": True})
        self.assertTrue(wait_until(lambda: counter["n"] > n + 5))


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(CameraPowerBase):
    def setUp(self):
        super().setUp()
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, leds_top=10, leds_right=6,
                     leds_bottom=10, leds_left=6, corners=SIM_CORNERS.tolist())
        self.src = PowerSource()
        self.app = Ambilight(cfg, None, self.src, send=False)
        self.app.start()
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/camera_enabled" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()
        self.app.stop()
        self.app.join(timeout=3)

    def cfg_of(self, obj, comp="switch"):
        return json.loads(self.broker.retained[f"homeassistant/{comp}/ambicam/{obj}/config"])

    def test_an_extra_switch_named_ambicam_next_to_the_ambilight_switch(self):
        camera, ambilight = self.cfg_of("camera_enabled"), self.cfg_of("enabled")
        self.assertIsNone(camera["name"])  # takes the device's name: shown as "AmbiCam"
        self.assertEqual("AmbiCam", camera["device"]["name"])
        self.assertEqual("Ambilight", ambilight["name"])
        self.assertEqual("ambicam/set/camera_enabled", camera["command_topic"])
        self.assertEqual("ambicam/set/enabled", ambilight["command_topic"])
        self.assertNotEqual(camera["unique_id"], ambilight["unique_id"])
        self.assertNotIn("entity_category", camera)  # under "Controls"
        self.assertEqual("ON", self.broker.retained["ambicam/state/camera_enabled"])
        self.assertEqual("ON", self.broker.retained["ambicam/state/enabled"])

    def test_the_switch_controls_the_camera_and_is_echoed(self):
        self.broker.inject("ambicam/set/camera_enabled", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "OFF"))
        self.assertFalse(self.app.cfg.camera_enabled)
        self.assertFalse(self.app.cfg.enabled)  # Ambilight follows AmbiCam (see test_switch_coupling)
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "OFF"))
        self.assertTrue(wait_until(lambda: not self.src.powered), "the camera did not go off")
        self.broker.inject("ambicam/set/camera_enabled", "ON")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "ON"))
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "ON"))  # and comes back with it
        self.assertTrue(wait_until(lambda: self.src.powered and self.app.camera_on))

    def test_the_ambilight_switch_leaves_the_camera_alone(self):
        self.broker.inject("ambicam/set/enabled", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "OFF"))
        self.assertEqual("ON", self.broker.retained["ambicam/state/camera_enabled"])
        time.sleep(pipeline.CAMERA_OFF_DELAY * 3)
        self.assertTrue(self.src.powered)

    def test_a_sensor_shows_whether_the_camera_really_runs(self):
        sensor = self.cfg_of("camera_on", "binary_sensor")
        self.assertEqual("Kamera aktiv", sensor["name"])
        self.assertEqual("diagnostic", sensor["entity_category"])
        self.assertTrue(wait_until(lambda: self.broker.last("ambicam/state/camera_on") == "ON"))  # sensors are not retained
        self.broker.inject("ambicam/set/camera_enabled", "OFF")
        self.assertTrue(wait_until(lambda: not self.src.powered))
        self.bridge.publish_sensors()
        self.assertTrue(wait_until(lambda: self.broker.last("ambicam/state/camera_on") == "OFF"))

    def test_a_change_on_the_web_page_reaches_home_assistant(self):
        self.app.update_config({"camera_enabled": False})
        self.bridge.publish_state()
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "OFF"))


if __name__ == "__main__":
    unittest.main()
