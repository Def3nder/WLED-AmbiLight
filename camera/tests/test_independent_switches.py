"""Ambilight (the output to WLED) and AmbiCam (the camera) are independent switches, and Home Assistant has only AmbiCam."""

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
from ambicam.pipeline import TARGET_TIMEOUT, Ambilight  # noqa: E402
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


class IndependentTest(unittest.TestCase):
    def test_switching_ambicam_off_leaves_ambilight_alone(self):
        app = make(enabled=True, camera_enabled=True)
        changed = app.update_config({"camera_enabled": False})
        self.assertEqual((False, True), (app.cfg.camera_enabled, app.cfg.enabled))
        self.assertEqual({"camera_enabled"}, changed)

    def test_listeners_hear_only_what_changed(self):
        app = make(enabled=True, camera_enabled=True)
        heard = []
        app.listeners.append(heard.append)
        app.update_config({"camera_enabled": False})
        self.assertEqual([{"camera_enabled"}], heard)

    def test_ambilight_on_does_not_bring_the_camera_on(self):
        app = make(enabled=False, camera_enabled=False)
        changed = app.update_config({"enabled": True})
        self.assertEqual((False, True), (app.cfg.camera_enabled, app.cfg.enabled))
        self.assertEqual({"enabled"}, changed)

    def test_ambilight_off_by_hand_leaves_the_camera_on(self):
        app = make(enabled=True, camera_enabled=True)
        app.update_config({"enabled": False})
        self.assertEqual((True, False), (app.cfg.camera_enabled, app.cfg.enabled))

    def test_ambicam_on_again_leaves_ambilight_as_it_was(self):
        for was in (True, False):
            app = make(enabled=was, camera_enabled=True)
            app.update_config({"camera_enabled": False})
            changed = app.update_config({"camera_enabled": True})
            self.assertEqual(was, app.cfg.enabled, f"Ambilight was {was}")
            self.assertEqual({"camera_enabled"}, changed)

    def test_a_stored_state_with_the_output_on_and_the_camera_off_is_kept(self):
        app = make(enabled=True, camera_enabled=False)
        self.assertEqual((False, True), (app.cfg.camera_enabled, app.cfg.enabled))

    def test_the_result_is_saved(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            app = Ambilight(Config(**LAYOUT, enabled=True, camera_enabled=True), path, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
            app.update_config({"camera_enabled": False})
            stored = Config.load(path)
            self.assertEqual((False, True), (stored.camera_enabled, stored.enabled))

    def test_without_a_camera_no_colors_arrive_and_the_output_stops_by_itself(self):
        app = make(enabled=True, camera_enabled=True)
        app.update_config({"camera_enabled": False})
        app.smoother.set_target(np.full((12, 3), 100.0), 100.0)
        app._last_target = 100.0  # the last colors the camera delivered
        self.assertIsNotNone(app.output_tick(100.05))
        self.assertIsNone(app.output_tick(100.0 + TARGET_TIMEOUT + 0.5))  # nothing new: WLED falls back to its own effect


class MigrationTest(unittest.TestCase):
    """Until 2026-12-19 Ambilight was tied to AmbiCam, so a stored "off" can be a leftover: it starts on, once."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "config.json")

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def stored(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_an_old_file_with_the_output_off_starts_with_it_on_and_remembers(self):
        self.write({"enabled": False, "camera_enabled": False, "brightness": 0.5})
        cfg = Config.load(self.path)
        self.assertIs(cfg.enabled, True)
        self.assertEqual(0.5, cfg.brightness)  # nothing else is touched
        self.assertIs(cfg.camera_enabled, False)
        self.assertIs(self.stored()["switches_decoupled"], True)  # written at once, not only with the next change

    def test_after_that_an_off_is_a_decision_and_stays(self):
        self.write({"enabled": False, "switches_decoupled": True})
        self.assertIs(Config.load(self.path).enabled, False)

    def test_it_happens_only_once(self):
        self.write({"enabled": False})
        Config.load(self.path)
        cfg = Config.load(self.path)
        cfg.enabled = False
        cfg.save(self.path)
        self.assertIs(Config.load(self.path).enabled, False)

    def test_an_old_file_with_the_output_on_and_the_camera_off_is_kept_as_it_is(self):
        self.write({"enabled": True, "camera_enabled": False})
        cfg = Config.load(self.path)
        self.assertEqual((False, True), (cfg.camera_enabled, cfg.enabled))

    def test_no_file_at_all_is_a_new_installation_and_creates_nothing(self):
        cfg = Config.load(self.path)
        self.assertEqual((True, True, True), (cfg.enabled, cfg.camera_enabled, cfg.switches_decoupled))
        self.assertFalse(os.path.exists(self.path))

    def test_the_old_one_file_format_is_migrated_too(self):
        self.write({"enabled": False, "corners": [[1, 1], [9, 1], [9, 9], [1, 9]]})  # calibration inside config.json
        cfg = Config.load(self.path)
        self.assertIs(cfg.enabled, True)
        self.assertIs(self.stored()["switches_decoupled"], True)
        self.assertEqual([[1, 1], [9, 1], [9, 9], [1, 9]], cfg.corners)


class WebTest(unittest.TestCase):
    def test_a_post_of_one_switch_changes_only_that_one(self):
        from ambicam.web import serve

        app = make(enabled=True, camera_enabled=True)
        server = serve(app, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            req = urllib.request.Request(base + "/api/config", json.dumps({"camera_enabled": False}).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertEqual(["camera_enabled"], json.load(r)["changed"])
            with urllib.request.urlopen(base + "/api/status", timeout=10) as r:
                cfg = json.load(r)["config"]
            self.assertEqual((False, True), (cfg["camera_enabled"], cfg["enabled"]))
        finally:
            server.shutdown()
            server.server_close()

    def test_the_page_still_reads_both_switches_back(self):
        with open(STATIC, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("const syncSwitches = (cfg) =>", html)
        self.assertIn("syncSwitches(status.config);", html)  # they follow the real state (Home Assistant may switch AmbiCam too)
        self.assertIn('await api("/api/config", {[key]: e.target.checked}); status = await api("/api/status"); }', html)
        self.assertIn('$("#enabled").onchange = flip("enabled");', html)
        self.assertIn('$("#cameraEnabled").onchange = flip("camera_enabled");', html)
        self.assertNotIn("Ambilight follows AmbiCam", html)  # the old description of the coupling is gone
        self.assertIn("Unabhängig vom Schalter AmbiCam", html)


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
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/availability") == "online"
                                             and "ambicam/state/letterbox" in b.retained), "keine Zustände angekommen")

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def test_there_is_only_the_ambicam_switch_and_the_old_ambilight_entity_is_removed(self):
        self.assertIn("homeassistant/switch/ambicam/camera_enabled/config", self.broker.retained)
        self.assertNotIn("homeassistant/switch/ambicam/enabled/config", self.broker.retained)
        self.assertNotIn("ambicam/state/enabled", self.broker.retained)
        # removed on purpose, not just never published: an empty retained message makes Home Assistant drop an old entity by itself
        self.assertIn(("homeassistant/switch/ambicam/enabled/config", "", True), self.broker.published)
        self.assertIn(("ambicam/state/enabled", "", True), self.broker.published)

    def test_ambicam_in_home_assistant_leaves_ambilight_alone(self):
        self.broker.inject("ambicam/set/camera_enabled", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "OFF"))
        self.assertTrue(self.app.cfg.enabled)
        self.broker.inject("ambicam/set/camera_enabled", "ON")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/camera_enabled") == "ON"))
        self.assertTrue(self.app.cfg.enabled)
        self.assertNotIn("ambicam/state/enabled", self.broker.retained)  # no state is published for the removed entity

    def test_the_old_command_still_works_for_anyone_who_sends_it(self):
        self.broker.inject("ambicam/set/enabled", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: self.app.cfg.enabled is False))
        self.assertTrue(self.app.cfg.camera_enabled)  # and it does not touch the camera
        self.broker.inject("ambicam/set/enabled", "ON")
        self.assertTrue(self.broker.wait_for(lambda b: self.app.cfg.enabled is True))
        self.assertTrue(self.app.cfg.camera_enabled)


if __name__ == "__main__":
    unittest.main()
