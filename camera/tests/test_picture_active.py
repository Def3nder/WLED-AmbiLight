"""The binary sensor "TV Bild aktiv": on while the screen shows something, off only after the screen stayed dark for the delay."""

import json
import os
import sys
import time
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
CORNERS = [[0, 0], [99, 0], [99, 99], [0, 99]]


def frame(value, size=100):
    return np.full((size, size, 3), value, np.uint8)


def make(**kw):
    kw.setdefault("corners", CORNERS)
    return Ambilight(Config(**LAYOUT, **kw), None, StillSource(frame(0)), send=False)


def show(app, value):
    app.process(frame(value), now=time.monotonic())


def last_of(broker, topic):
    """The newest message on a topic. (broker.last() takes the lock that wait_for already holds while it asks.)"""
    return next((payload for t, payload, _ in reversed(broker.published) if t == topic), None)


class LevelTest(unittest.TestCase):
    def test_a_black_screen_is_not_active_and_a_bright_one_is_at_once(self):
        app = make()
        show(app, 0)
        self.assertFalse(app.picture_active)
        show(app, 120)
        self.assertTrue(app.picture_active)  # no delay on the way in

    def test_it_stays_on_through_a_dark_stretch_and_goes_off_after_the_delay(self):
        app = make(picture_off_delay_s=120.0)
        show(app, 120)
        show(app, 0)
        self.assertTrue(app.picture_active)  # a pause or a black scene is not "off" yet
        app._picture_seen -= 100  # 100 s of darkness: still inside the 120 s
        self.assertTrue(app.picture_active)
        app._picture_seen -= 30  # 130 s: over
        self.assertFalse(app.picture_active)

    def test_a_delay_of_zero_goes_off_with_the_first_dark_picture(self):
        app = make(picture_off_delay_s=0.0)
        show(app, 120)
        self.assertTrue(app.picture_active)
        show(app, 0)
        self.assertFalse(app.picture_active)

    def test_a_dark_scene_above_the_threshold_keeps_it_on_without_any_delay(self):
        app = make(picture_off_delay_s=0.0, picture_threshold=3.0)
        show(app, 8)  # a dark film scene, not a dark screen
        self.assertTrue(app.picture_active)

    def test_the_threshold_decides(self):
        app = make(picture_off_delay_s=0.0, picture_threshold=10.0)
        show(app, 9)
        self.assertFalse(app.picture_active)
        show(app, 11)
        self.assertTrue(app.picture_active)

    def test_the_black_level_of_the_screen_is_taken_off(self):
        app = make(picture_off_delay_s=0.0, picture_threshold=3.0, black_level_rgb=[10.0, 10.0, 10.0])
        show(app, 10)  # what the camera sees of a black screen
        self.assertFalse(app.picture_active)
        self.assertAlmostEqual(0.0, app._picture_level, places=1)
        show(app, 20)
        self.assertTrue(app.picture_active)
        self.assertAlmostEqual(10.0, app._picture_level, places=1)

    def test_a_camera_that_is_switched_off_shows_off_at_once_whatever_the_delay(self):
        app = make(picture_off_delay_s=3600.0)
        show(app, 120)
        self.assertTrue(app.picture_active)
        app._camera_off = True
        self.assertFalse(app.picture_active)  # no waiting for the delay: an automation wants a plain "off"

    def test_a_camera_that_delivers_no_frames_because_of_an_error_shows_off_too(self):
        app = make(picture_off_delay_s=3600.0)
        show(app, 120)
        self.assertTrue(app.picture_active)
        app._picture_frame_at -= 2.0  # a short gap between two frames is nothing
        self.assertTrue(app.picture_active)
        app._picture_frame_at -= 5.0  # no frame for 7 s: the last bright picture says nothing any more
        self.assertFalse(app.picture_active)
        show(app, 120)  # the camera is back
        self.assertTrue(app.picture_active)

    def test_frames_that_are_not_analysed_still_show_that_the_camera_lives(self):
        app = make(corners=[])  # no corners: the picture is not judged, but the camera is delivering
        app.process(frame(200), now=time.monotonic())
        self.assertLess(time.monotonic() - app._picture_frame_at, 1.0)

    def test_nothing_is_active_before_the_first_picture(self):
        self.assertFalse(make().picture_active)

    def test_without_corners_there_is_no_picture_to_judge(self):
        app = make(corners=[])
        app.process(frame(200), now=time.monotonic())
        self.assertFalse(app.picture_active)


class SettingsTest(unittest.TestCase):
    def test_the_values_are_kept_in_their_range(self):
        app = make()
        app.update_config({"picture_off_delay_s": 99999, "picture_threshold": 999})
        self.assertEqual((3600.0, 255.0), (app.cfg.picture_off_delay_s, app.cfg.picture_threshold))
        app.update_config({"picture_off_delay_s": -5, "picture_threshold": -1})
        self.assertEqual((0.0, 0.0), (app.cfg.picture_off_delay_s, app.cfg.picture_threshold))

    def test_the_defaults(self):
        cfg = Config()
        self.assertEqual((120.0, 3.0), (cfg.picture_off_delay_s, cfg.picture_threshold))

    def test_the_status_shows_the_state_and_the_level(self):
        from ambicam.web import serve

        app = make()
        show(app, 120)
        server = serve(app, "127.0.0.1", 0)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/status", timeout=10) as r:
                status = json.load(r)
        finally:
            server.shutdown()
            server.server_close()
        self.assertIs(status["picture_active"], True)
        self.assertGreater(status["picture_level"], 100)

    def test_the_page_has_the_two_settings_and_the_live_line(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('name="picture_threshold"', html)
        self.assertIn('name="picture_off_delay_s"', html)
        self.assertIn('id="pictureLive"', html)
        self.assertIn("status.picture_active", html)


class LevelSensorTest(unittest.TestCase):
    """The sensor "Bildhelligkeit" (with a stand-in for the MQTT client, so it also runs without paho)."""

    def test_the_brightness_is_published_and_unknown_without_a_camera_picture(self):
        from ambicam.homeassistant import HomeAssistantBridge

        app, sent = make(black_level_rgb=[2.0, 2.0, 2.0]), {}
        bridge = HomeAssistantBridge(app)
        bridge._client = type("Client", (), {"publish": lambda self, t, p, qos=0, retain=False: sent.__setitem__(t, p)})()
        bridge.connected = True
        bridge.publish_discovery()
        c = json.loads(sent["homeassistant/sensor/ambicam/picture_level/config"])
        self.assertEqual(("Bildhelligkeit", "ambicam/state/picture_level", "measurement"), (c["name"], c["state_topic"], c["state_class"]))
        bridge.publish_sensors()
        self.assertEqual("None", sent["ambicam/state/picture_level"])  # no frame yet
        show(app, 42)
        bridge.publish_sensors()
        self.assertEqual("40.0", sent["ambicam/state/picture_level"])
        app._camera_off = True
        bridge.publish_sensors()
        self.assertEqual("None", sent["ambicam/state/picture_level"])


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, corners=CORNERS, **LAYOUT)
        self.app = Ambilight(cfg, None, StillSource(frame(0)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/availability") == "online"
                                             and "ambicam/state/letterbox" in b.retained), "keine Zustände angekommen")

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def config_of(self, comp, obj):
        return json.loads(self.broker.retained[f"homeassistant/{comp}/ambicam/{obj}/config"])

    def test_the_sensor_shows_off_without_the_camera_and_is_not_made_unavailable_by_it(self):
        c = self.config_of("binary_sensor", "picture_active")
        self.assertEqual("TV Bild aktiv", c["name"])
        self.assertEqual("ambicam/state/picture_active", c["state_topic"])
        self.assertEqual(("ON", "OFF"), (c["payload_on"], c["payload_off"]))
        # only AmbiCam as a whole being gone (the last will) makes it unavailable, not the camera being off
        self.assertEqual("ambicam/availability", c["availability_topic"])
        self.assertNotIn("availability", c)
        self.assertNotIn("availability_mode", c)
        self.app.update_config({"picture_off_delay_s": 3600.0})  # a long delay must not hold a switched-off camera "on"
        show(self.app, 120)
        self.assertTrue(self.broker.wait_for(lambda b: last_of(b, "ambicam/state/picture_active") == "ON", timeout=4.0))
        self.app._camera_off = True
        self.assertTrue(self.broker.wait_for(lambda b: last_of(b, "ambicam/state/picture_active") == "OFF", timeout=4.0),
                        "the sensor must go off with the camera")

    def test_the_release_of_wled_is_a_switch(self):
        c = self.config_of("switch", "wled_release")
        self.assertNotIn("entity_category", c)
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/wled_release") == "OFF"))
        self.broker.inject("ambicam/set/wled_release", "ON")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/wled_release") == "ON"))
        self.assertTrue(self.app.cfg.wled_release)

    def test_the_delay_is_a_number_under_configuration(self):
        c = self.config_of("number", "picture_off_delay")
        self.assertEqual((0, 3600, 10, "s", "config"), (c["min"], c["max"], c["step"], c["unit_of_measurement"], c["entity_category"]))
        self.assertEqual("box", c["mode"])
        self.assertEqual("120", self.broker.retained["ambicam/state/picture_off_delay"])
        self.broker.inject("ambicam/set/picture_off_delay", "300")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/picture_off_delay") == "300"))
        self.assertEqual(300.0, self.app.cfg.picture_off_delay_s)
        self.broker.inject("ambicam/set/picture_off_delay", "99999")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/picture_off_delay") == "3600"))

    def test_a_change_is_published_within_a_second_or_two_and_not_with_the_next_round_of_sensors(self):
        from ambicam import homeassistant

        self.assertGreater(homeassistant.SENSOR_INTERVAL, 5.0)  # otherwise this test proves nothing
        self.app.update_config({"picture_off_delay_s": 0.0})
        show(self.app, 120)
        self.assertTrue(self.broker.wait_for(lambda b: last_of(b, "ambicam/state/picture_active") == "ON", timeout=4.0),
                        "picture on was not published")
        show(self.app, 0)
        self.assertTrue(self.broker.wait_for(lambda b: last_of(b, "ambicam/state/picture_active") == "OFF", timeout=4.0),
                        "picture off was not published")


if __name__ == "__main__":
    unittest.main()
