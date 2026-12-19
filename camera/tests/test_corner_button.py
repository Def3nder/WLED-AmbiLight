"""The "Ecken automatisch erkennen" button in Home Assistant: a background run next to the other controls."""

import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
from test_calibration import FakeTv  # noqa: E402
from test_white_detect import NORMAL, HdrRoom, err  # noqa: E402

from ambicam import calibration  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, StillSource  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")


class SlowTv(FakeTv):
    """A TV whose white picture only appears when the test lets it: shows that the run does not block anything."""

    def __init__(self, room):
        super().__init__(room)
        self.release = threading.Event()
        self.asked = threading.Event()

    def show(self, pattern, overlay=False):
        self.asked.set()
        if not self.release.wait(10):
            raise AssertionError("the test never released the TV")
        super().show(pattern, overlay=overlay)


class TextsTest(unittest.TestCase):
    """The words are shared between the web page and this button: one place, same text."""

    def test_how_the_screen_was_found(self):
        self.assertEqual("TV zeigt Weiß, kurze Belichtung 1/2000 s", calibration.describe_detect_method("weiß@500"))
        self.assertEqual("TV zeigt Weiß, kurze Belichtung 1/10000 s", calibration.describe_detect_method("weiß@100"))
        self.assertEqual("TV aus, dunkel vor heller Wand", calibration.describe_detect_method("dunkel"))
        self.assertEqual("TV aus, mit verlängerter Belichtung", calibration.describe_detect_method("dunkel+lang"))
        self.assertEqual("heller Bildschirm", calibration.describe_detect_method("hell"))
        self.assertEqual("neu", calibration.describe_detect_method("neu"))  # an unknown way passes through
        self.assertIsNone(calibration.describe_detect_method(None))

    def test_not_found_says_what_to_check_and_keeps_the_note(self):
        plain = calibration.detect_not_found_text()
        self.assertTrue(plain.startswith("Bildschirm nicht gefunden – Sieht die Kamera den ganzen TV"))
        self.assertIn("weiße Testbild", plain)
        self.assertNotIn("ausschalten", plain)  # the old advice (switch the TV off) does not apply any more
        noted = calibration.detect_not_found_text("Weiße Fläche nicht gefunden – suche ohne TV-Testbild.")
        self.assertIn("Bildschirm nicht gefunden – Weiße Fläche nicht gefunden – suche ohne TV-Testbild. Sieht die Kamera", noted)

    def test_web_page_knows_the_run(self):
        html = open(STATIC, encoding="utf-8").read()
        self.assertIn('corners: "Ecken erkennen"', html)  # label of a run started from Home Assistant
        self.assertIn('c.kind === "corners"', html)  # and its result is shown, not swallowed as "Einmessen"
        self.assertIn('"#autodetect"]', html)  # the page's own button is locked while the run is going


class CornerRunTest(unittest.TestCase):
    """calibration.start(kind="corners") without Home Assistant."""

    def setUp(self):
        self.room = HdrRoom()
        self.tv = FakeTv(self.room)
        cfg = Config(exposure_us=NORMAL, exposure_settle_s=0.05, calibration_settle_s=0.05, tv_wake_wait_s=0.0,
                     tv_adb_host="192.168.1.77", leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        self.app = Ambilight(cfg, None, self.room, send=False)
        self.app.tv_factory = lambda: self.tv
        self.app.start()

    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def finished(self, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.app.calibration.get("running") is False and ("result" in self.app.calibration or "error" in self.app.calibration):
                return self.app.calibration
            time.sleep(0.02)
        self.fail(f"the run did not finish: {self.app.calibration}")

    def test_finds_the_screen_in_the_background_and_reports_how(self):
        calibration.start(self.app, kind="corners")
        c = self.finished()
        self.assertEqual("corners", c["kind"])
        self.assertNotIn("error", c)
        self.assertEqual("TV zeigt Weiß, kurze Belichtung 1/2000 s", c["result"]["method"])
        self.assertLess(err(c["result"]["corners"], SIM_CORNERS), 4.0)
        self.assertLess(err(self.app.cfg.corners, SIM_CORNERS), 4.0)  # stored, like the web page's button
        self.assertEqual(["connect", "wake", "show0", "home", "sleep"], self.tv.calls)  # white picture, then the TV as before

    def test_without_a_tv_address_it_does_not_run(self):
        """The detection rests on a full-screen white picture on the TV: no address, no detection (even in a bright room)."""
        self.app.update_config({"tv_adb_host": ""})
        before = [list(p) for p in self.app.cfg.corners]
        calibration.start(self.app, kind="corners")
        c = self.finished()
        self.assertTrue(c["error"].startswith("TV-Adresse (adb) fehlt"), c)
        self.assertIn("vollflächig weißen Bild", c["error"])
        self.assertNotIn("result", c)
        self.assertEqual(before, self.app.cfg.corners)  # nothing was guessed
        self.assertEqual([], self.tv.calls)  # no TV was touched
        self.assertEqual([], self.room.history)  # and the camera exposure was not touched either

    def test_the_page_button_refuses_too(self):
        from ambicam.web import serve

        self.app.update_config({"tv_adb_host": ""})
        server = serve(self.app, "127.0.0.1", 0)
        try:
            import urllib.error
            import urllib.request

            req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/autodetect", b"{}",
                                         {"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=10)
            self.assertEqual(400, ctx.exception.code)
            self.assertIn("TV-Adresse (adb) fehlt", json.loads(ctx.exception.read())["error"])
        finally:
            server.shutdown()
            server.server_close()

    def test_a_second_start_while_it_runs_is_refused(self):
        slow = SlowTv(self.room)
        self.app.tv_factory = lambda: slow
        calibration.start(self.app, kind="corners")
        self.assertTrue(slow.asked.wait(5))
        self.assertTrue(self.app.calibration["running"])
        self.assertEqual("corners", self.app.calibration["kind"])
        with self.assertRaises(calibration.CalibrationError):
            calibration.start(self.app, kind="corners")
        with self.assertRaises(calibration.CalibrationError):
            calibration.start(self.app, kind="colors")  # not next to any other measurement either
        slow.release.set()
        self.assertNotIn("error", self.finished())

    def test_nothing_found_is_an_error_with_advice(self):
        class NoRoom:  # a TV that shows its picture, but the camera only sees black
            def set_content(self, *args, **kwargs):
                pass

        app = Ambilight(Config(tv_adb_host="192.168.1.77", calibration_settle_s=0.05, tv_wake_wait_s=0.0,
                               leds_top=10, leds_right=6, leds_bottom=10, leds_left=6), None,
                        StillSource(np.zeros((864, 1536, 3), np.uint8)), send=False)
        app.tv_factory = lambda: FakeTv(NoRoom())
        app.start()
        try:
            calibration.start(app, kind="corners")
            end = time.monotonic() + 15
            while time.monotonic() < end and (app.calibration.get("running") or "error" not in app.calibration):
                time.sleep(0.02)
            self.assertFalse(app.calibration["running"])
            self.assertTrue(app.calibration["error"].startswith("Bildschirm nicht gefunden"), app.calibration)
            self.assertIn("Sieht die Kamera den ganzen TV", app.calibration["error"])
            self.assertNotIn("result", app.calibration)
        finally:
            app.stop()
            app.join(timeout=2)


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantButtonTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.room = HdrRoom()
        self.tv = SlowTv(self.room)
        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, exposure_us=NORMAL,
                     exposure_settle_s=0.05, calibration_settle_s=0.05, tv_wake_wait_s=0.0, tv_adb_host="192.168.1.77",
                     leds_top=10, leds_right=6, leds_bottom=10, leds_left=6, brightness=0.8)
        self.app = Ambilight(cfg, None, self.room, send=False)
        self.app.tv_factory = lambda: self.tv
        self.app.start()
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/camera_enabled" in b.retained), "keine Zustände angekommen")

    def tearDown(self):
        self.tv.release.set()
        self.bridge.stop()
        self.broker.close()
        self.app.stop()
        self.app.join(timeout=2)

    def test_the_button_is_under_configuration_with_the_other_setup_buttons(self):
        config = json.loads(self.broker.retained["homeassistant/button/ambicam/calibrate_corners/config"])
        self.assertEqual("Ecken automatisch erkennen", config["name"])
        self.assertEqual("ambicam/set/calibrate_corners", config["command_topic"])
        self.assertEqual("PRESS", config["payload_press"])
        self.assertEqual("ambicam_calibrate_corners", config["unique_id"])
        self.assertEqual("config", config["entity_category"])  # "Configuration", like "Automatisch einmessen"
        other = json.loads(self.broker.retained["homeassistant/button/ambicam/calibrate/config"])
        self.assertEqual(other["entity_category"], config["entity_category"])

    def test_pressing_it_runs_in_the_background_and_commands_still_work_meanwhile(self):
        self.broker.inject("ambicam/set/calibrate_corners", "PRESS")
        self.assertTrue(self.tv.asked.wait(5), "the run did not start")
        self.assertTrue(self.app.calibration["running"])
        self.assertEqual("corners", self.app.calibration["kind"])
        # the run waits for the TV; the MQTT thread must not: another command goes through at once
        self.broker.inject("ambicam/set/brightness", "40")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/brightness") == "40"))
        self.assertAlmostEqual(0.4, self.app.cfg.brightness)
        self.assertTrue(self.app.calibration["running"])  # and it is still going
        self.tv.release.set()
        end = time.monotonic() + 15
        while time.monotonic() < end and self.app.calibration.get("running"):
            time.sleep(0.02)
        c = self.app.calibration
        self.assertNotIn("error", c)
        self.assertEqual("TV zeigt Weiß, kurze Belichtung 1/2000 s", c["result"]["method"])
        self.assertLess(err(self.app.cfg.corners, SIM_CORNERS), 4.0)

    def test_pressing_it_twice_does_not_start_a_second_run(self):
        self.broker.inject("ambicam/set/calibrate_corners", "PRESS")
        self.assertTrue(self.tv.asked.wait(5))
        self.broker.inject("ambicam/set/calibrate_corners", "PRESS")
        self.assertTrue(self.broker.wait_for(lambda b: self.bridge.error is not None))
        self.assertIn("läuft bereits", self.bridge.error)
        self.tv.release.set()
        end = time.monotonic() + 15
        while time.monotonic() < end and self.app.calibration.get("running"):
            time.sleep(0.02)
        self.assertEqual(1, self.tv.calls.count("show0"))  # one white picture, one run


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantFailureTest(unittest.TestCase):
    """No TV address: the detection does not run. Home Assistant should be told why."""

    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, tv_adb_host="",
                     leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((864, 1536, 3), np.uint8)), send=False)
        self.app.start()
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/camera_enabled" in b.retained), "keine Zustände angekommen")

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()
        self.app.stop()
        self.app.join(timeout=2)

    def test_a_failure_shows_up_in_the_error_sensor(self):
        self.broker.inject("ambicam/set/calibrate_corners", "PRESS")
        end = time.monotonic() + 15
        while time.monotonic() < end and (self.app.calibration.get("running") or "error" not in self.app.calibration):
            time.sleep(0.02)
        self.assertIn("TV-Adresse (adb) fehlt", self.app.calibration.get("error", ""))
        self.bridge.publish_sensors()
        # sensor values are not retained: look at what was sent
        self.assertTrue(self.broker.wait_for(lambda b: any(
            t == "ambicam/state/error" and p.startswith("TV-Adresse (adb) fehlt") for t, p, _ in b.published)),
            [p for t, p, _ in self.broker.published if t == "ambicam/state/error"])


if __name__ == "__main__":
    unittest.main()
