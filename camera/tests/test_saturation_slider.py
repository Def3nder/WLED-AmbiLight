"""Saturation as a slider in Home Assistant (0.5 to 2.5 in steps of 0.1)."""

import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_smoothing_mqtt import HAVE_PAHO  # noqa: E402

from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class SaturationSliderTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, leds_top=10, leds_right=6,
                     leds_bottom=10, leds_left=6)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/saturation" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def state(self):
        return self.broker.retained.get("ambicam/state/saturation")

    def test_a_slider_from_0_5_to_2_5_in_steps_of_0_1_under_controls(self):
        entity = json.loads(self.broker.retained["homeassistant/number/ambicam/saturation/config"])
        self.assertEqual("Sättigung", entity["name"])
        self.assertEqual("slider", entity["mode"])
        self.assertEqual((0.5, 2.5, 0.1), (entity["min"], entity["max"], entity["step"]))
        self.assertEqual(20, round((entity["max"] - entity["min"]) / entity["step"]))
        self.assertNotIn("entity_category", entity)

    def test_every_step_reaches_the_app_and_is_echoed(self):
        for tenth in range(5, 26):
            value = tenth / 10
            self.broker.inject("ambicam/set/saturation", str(value))
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == f"{value:.2f}"), value)
            self.assertAlmostEqual(value, self.app.cfg.saturation)

    def test_float_noise_from_the_slider_is_cleaned_up(self):
        self.broker.inject("ambicam/set/saturation", "1.2000000000000002")
        self.assertTrue(self.broker.wait_for(lambda b: self.state() == "1.20"))
        self.assertEqual(1.2, self.app.cfg.saturation)

    def test_values_outside_the_range_are_limited(self):
        for sent, shown in (("9", "2.50"), ("0", "0.50"), ("-1", "0.50")):
            self.broker.inject("ambicam/set/saturation", sent)
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == shown), sent)

    def test_a_value_between_the_steps_is_kept_until_the_slider_is_moved(self):
        self.assertEqual("1.25", self.state())  # the default 1.25 is not on the 0.1 grid and must not be changed behind your back
        self.assertEqual(1.25, self.app.cfg.saturation)

    def test_a_change_on_the_web_page_reaches_home_assistant(self):
        self.app.update_config({"saturation": 1.8})
        self.bridge.publish_state()
        self.assertTrue(self.broker.wait_for(lambda b: self.state() == "1.80"))


class PageTest(unittest.TestCase):
    def test_settings_page_uses_the_same_range(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('name="saturation" type="number" step="0.1" min="0.5" max="2.5"', html)


if __name__ == "__main__":
    unittest.main()
