"""Ambilight (output to WLED) follows AmbiCam (the camera): without a camera there is nothing to send."""

import json
import os
import sys
import tempfile
import unittest
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False

LAYOUT = dict(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2)
STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")


def make(**kw):
    return Ambilight(Config(**LAYOUT, **kw), None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)


class FollowTest(unittest.TestCase):
    def test_switching_ambicam_off_switches_ambilight_off_too(self):
        app = make(enabled=True, camera_enabled=True)
        changed = app.update_config({"camera_enabled": False})
        self.assertFalse(app.cfg.camera_enabled)
        self.assertFalse(app.cfg.enabled)
        self.assertEqual({"camera_enabled", "enabled"}, changed)  # the caller (and Home Assistant) hears about both

    def test_listeners_are_told_about_both(self):
        app = make(enabled=True, camera_enabled=True)
        heard = []
        app.listeners.append(heard.append)
        app.update_config({"camera_enabled": False})
        self.assertEqual([{"camera_enabled", "enabled"}], heard)

    def test_and_it_comes_back_with_ambicam(self):
        app = make(enabled=True, camera_enabled=True)
        app.update_config({"camera_enabled": False})
        changed = app.update_config({"camera_enabled": True})
        self.assertTrue(app.cfg.enabled)
        self.assertEqual({"camera_enabled", "enabled"}, changed)

    def test_an_ambilight_that_was_off_stays_off(self):
        app = make(enabled=False, camera_enabled=True)
        app.update_config({"camera_enabled": False})
        changed = app.update_config({"camera_enabled": True})
        self.assertFalse(app.cfg.enabled)
        self.assertEqual({"camera_enabled"}, changed)

    def test_what_the_user_switched_off_by_hand_is_not_taken_back(self):
        app = make(enabled=True, camera_enabled=True)
        app.update_config({"enabled": False})            # by hand
        app.update_config({"camera_enabled": False})
        app.update_config({"camera_enabled": True})
        self.assertFalse(app.cfg.enabled)

    def test_the_wish_to_have_it_back_is_forgotten_when_ambilight_is_switched_on_by_hand(self):
        app = make(enabled=True, camera_enabled=True)
        app.update_config({"camera_enabled": False})     # Ambilight off, remembered as "was on"
        app.update_config({"enabled": True})             # by hand: AmbiCam goes on with it
        self.assertTrue(app.cfg.camera_enabled and app.cfg.enabled)
        app.update_config({"enabled": False})            # by hand again
        app.update_config({"camera_enabled": False})
        app.update_config({"camera_enabled": True})
        self.assertFalse(app.cfg.enabled, "it was off before AmbiCam went off the second time")

    def test_ambilight_on_while_ambicam_is_off_switches_the_camera_on(self):
        app = make(enabled=False, camera_enabled=False)
        changed = app.update_config({"enabled": True})
        self.assertTrue(app.cfg.camera_enabled)
        self.assertTrue(app.cfg.enabled)
        self.assertEqual({"enabled", "camera_enabled"}, changed)

    def test_both_in_one_request_the_camera_wins(self):
        app = make(enabled=False, camera_enabled=True)
        app.update_config({"camera_enabled": False, "enabled": True})
        self.assertEqual((False, False), (app.cfg.camera_enabled, app.cfg.enabled))

    def test_unrelated_changes_leave_the_switches_alone(self):
        app = make(enabled=True, camera_enabled=True)
        app.update_config({"brightness": 0.3})
        app.update_config({"letterbox": False})
        self.assertEqual((True, True), (app.cfg.camera_enabled, app.cfg.enabled))
        off = make(enabled=False, camera_enabled=False)
        off.update_config({"brightness": 0.3})
        self.assertEqual((False, False), (off.cfg.camera_enabled, off.cfg.enabled))

    def test_a_stored_state_that_makes_no_sense_is_repaired_at_the_start(self):
        app = make(enabled=True, camera_enabled=False)
        self.assertFalse(app.cfg.enabled)
        self.assertFalse(app.cfg.camera_enabled)

    def test_the_result_is_saved(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            app = Ambilight(Config(**LAYOUT, enabled=True, camera_enabled=True), path, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
            app.update_config({"camera_enabled": False})
            stored = Config.load(path)
            self.assertEqual((False, False), (stored.camera_enabled, stored.enabled))

    def test_nothing_is_sent_to_wled_while_the_camera_is_off(self):
        app = make(enabled=True, camera_enabled=True)
        app.update_config({"camera_enabled": False})
        app.smoother.set_target(np.full((12, 3), 100.0), 100.0)
        app._last_target = 100.0
        self.assertIsNone(app.output_tick(100.05))


class WebTest(unittest.TestCase):
    def test_the_status_shows_both_after_a_post(self):
        from ambicam.web import serve

        app = make(enabled=True, camera_enabled=True)
        server = serve(app, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            req = urllib.request.Request(base + "/api/config", json.dumps({"camera_enabled": False}).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertEqual(["camera_enabled", "enabled"], json.load(r)["changed"])
            with urllib.request.urlopen(base + "/api/status", timeout=10) as r:
                cfg = json.load(r)["config"]
            self.assertEqual((False, False), (cfg["camera_enabled"], cfg["enabled"]))
        finally:
            server.shutdown()
            server.server_close()

    def test_the_page_reads_both_switches_back(self):
        with open(STATIC, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("const syncSwitches = (cfg) =>", html)
        self.assertIn("syncSwitches(status.config);", html)  # they follow the real state (Home Assistant may switch too)
        # and right after a click (this exact place: the poll reads the status too, so look at the handler itself)
        self.assertIn('await api("/api/config", {[key]: e.target.checked}); status = await api("/api/status"); }', html)
        self.assertIn('$("#enabled").onchange = flip("enabled");', html)
        self.assertIn('$("#cameraEnabled").onchange = flip("camera_enabled");', html)


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, enabled=True, camera_enabled=True, **LAYOUT)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "ON"))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def test_both_switches_follow_in_home_assistant(self):
        self.broker.inject("ambicam/set/camera_enabled", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "OFF"))
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "OFF"),
                        "the Ambilight switch must go off with AmbiCam")
        self.broker.inject("ambicam/set/camera_enabled", "ON")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "ON"))
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "ON"), "and come back with it")

    def test_ambilight_on_brings_the_camera_on(self):
        self.broker.inject("ambicam/set/camera_enabled", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "OFF"))
        self.broker.inject("ambicam/set/enabled", "OFF")      # explicitly off now
        self.broker.inject("ambicam/set/enabled", "ON")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "ON"))
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/enabled") == "ON"))


if __name__ == "__main__":
    unittest.main()
