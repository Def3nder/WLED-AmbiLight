"""Vibrance: saturation weighted by how pale a color is, as a slider (0.5 to 2.5 in steps of 0.1)."""

import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_flip import STANDARD, make_app  # noqa: E402
from test_smoothing_mqtt import HAVE_PAHO  # noqa: E402

from ambicam.colors import LUMA, ColorPipeline  # noqa: E402
from ambicam.config import CALIBRATION_KEYS, Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402

GRAY = [128.0, 128.0, 128.0]
PASTEL = [200.0, 170.0, 160.0]      # pale orange
MIDDLE = [220.0, 120.0, 100.0]      # medium vivid (skin-like)
PURE_RED = [255.0, 0.0, 0.0]
GREENISH = [100.0, 160.0, 100.0]


def run(vibrance, *colors, saturation=1.0):
    pipe = ColorPipeline(saturation=saturation, black_threshold=0, vibrance=vibrance)
    return pipe.correct(np.array(colors, dtype=float))


def chroma(rgb):
    rgb = np.asarray(rgb, float)
    return float(rgb.max() - rgb.min())


class ColorTest(unittest.TestCase):
    def test_one_changes_nothing(self):
        colors = [GRAY, PASTEL, MIDDLE, PURE_RED, GREENISH]
        np.testing.assert_allclose(run(1.0, *colors), run(1.0, *colors))
        np.testing.assert_allclose(run(1.0, *colors), np.array(colors))

    def test_gray_white_and_black_stay_as_they_are(self):
        colors = [GRAY, [255.0, 255.0, 255.0], [0.0, 0.0, 0.0], [40.0, 40.0, 40.0]]
        for v in (0.5, 1.5, 2.5):
            np.testing.assert_allclose(run(v, *colors), np.array(colors), atol=1e-9)

    def test_a_pure_color_is_left_alone(self):
        for v in (0.5, 2.5):
            np.testing.assert_allclose(run(v, PURE_RED)[0], PURE_RED, atol=1e-9)

    def test_above_one_pale_colors_gain_more_than_vivid_ones(self):
        gain = lambda c: chroma(run(1.8, c)[0]) / chroma(c)  # noqa: E731
        self.assertGreater(gain(PASTEL), gain(MIDDLE))
        self.assertGreater(gain(MIDDLE), 1.0)
        self.assertGreater(gain(PASTEL), 1.3)

    def test_below_one_pale_colors_fade_more_than_vivid_ones(self):
        loss = lambda c: chroma(run(0.5, c)[0]) / chroma(c)  # noqa: E731
        self.assertLess(loss(PASTEL), loss(MIDDLE))
        self.assertLess(loss(PASTEL), 1.0)

    def test_more_vibrance_means_more_color(self):
        values = [chroma(run(v, PASTEL)[0]) for v in (0.5, 1.0, 1.5, 2.0, 2.5)]
        self.assertTrue(all(b > a for a, b in zip(values, values[1:])), values)

    def test_brightness_of_a_color_stays_the_same_unless_it_clips(self):
        for v in (0.7, 1.4, 1.8):
            before, after = np.array(PASTEL), run(v, PASTEL)[0]
            self.assertAlmostEqual(float(before @ LUMA), float(after @ LUMA), places=6)

    def test_hue_is_kept(self):
        before, after = np.array(PASTEL), run(2.0, PASTEL)[0]
        order = lambda c: tuple(np.argsort(c))  # noqa: E731  which channel is largest, middle, smallest
        self.assertEqual(order(before), order(after))

    def test_result_stays_in_range_with_extremes(self):
        rng = np.random.default_rng(3)
        colors = rng.uniform(0, 255, (500, 3))
        for v in (0.5, 2.5):
            out = run(v, *colors, saturation=2.5)
            self.assertTrue(out.min() >= 0.0 and out.max() <= 255.0)
            self.assertTrue(np.all(np.isfinite(out)))

    def test_works_together_with_saturation(self):
        only_sat = chroma(run(1.0, PASTEL, saturation=1.5)[0])
        both = chroma(run(1.5, PASTEL, saturation=1.5)[0])
        self.assertGreater(both, only_sat)

    def test_no_leds_is_no_problem(self):
        self.assertEqual((0, 3), ColorPipeline(vibrance=2.0).correct(np.zeros((0, 3))).shape)


class PipelineTest(unittest.TestCase):
    def targets(self, vibrance):
        app = make_app(vibrance=vibrance, saturation=1.0)
        app.process(STANDARD, now=1.0)
        return app.smoother.target.copy()

    def test_default_is_off_and_changes_nothing(self):
        self.assertEqual(1.0, Config().vibrance)
        np.testing.assert_array_equal(self.targets(1.0), self.targets(1.0))
        plain = make_app(saturation=1.0)
        plain.process(STANDARD, now=1.0)
        np.testing.assert_array_equal(plain.smoother.target, self.targets(1.0))

    def test_the_setting_reaches_the_colors(self):
        self.assertFalse(np.allclose(self.targets(1.0), self.targets(2.5)))

    def test_changing_it_while_running_takes_effect(self):
        app = make_app(saturation=1.0)
        app.process(STANDARD, now=1.0)
        before = app.smoother.target.copy()
        app.update_config({"vibrance": 2.5})
        app.process(STANDARD, now=2.0)
        self.assertFalse(np.allclose(before, app.smoother.target))

    def test_it_belongs_to_the_settings_not_to_the_calibration(self):
        self.assertNotIn("vibrance", CALIBRATION_KEYS)
        self.assertEqual(1.7, Config(vibrance=1.7).settings_dict()["vibrance"])


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, leds_top=10, leds_right=6,
                     leds_bottom=10, leds_left=6)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/vibrance" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def state(self):
        return self.broker.retained.get("ambicam/state/vibrance")

    def test_a_slider_from_0_5_to_2_5_in_steps_of_0_1_under_controls(self):
        entity = json.loads(self.broker.retained["homeassistant/number/ambicam/vibrance/config"])
        self.assertEqual("Vibrance", entity["name"])
        self.assertEqual("slider", entity["mode"])
        self.assertEqual((0.5, 2.5, 0.1), (entity["min"], entity["max"], entity["step"]))
        self.assertEqual(20, round((entity["max"] - entity["min"]) / entity["step"]))
        self.assertNotIn("entity_category", entity)
        self.assertEqual("ambicam/set/vibrance", entity["command_topic"])
        self.assertEqual("1.00", self.state())

    def test_every_step_reaches_the_app_and_is_echoed(self):
        for tenth in range(5, 26):
            value = tenth / 10
            self.broker.inject("ambicam/set/vibrance", str(value))
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == f"{value:.2f}"), value)
            self.assertAlmostEqual(value, self.app.cfg.vibrance)

    def test_float_noise_is_cleaned_up_and_the_range_is_enforced(self):
        for sent, shown in (("1.2000000000000002", "1.20"), ("9", "2.50"), ("0", "0.50"), ("-4", "0.50")):
            self.broker.inject("ambicam/set/vibrance", sent)
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == shown), sent)
        self.assertEqual(0.5, self.app.cfg.vibrance)

    def test_a_change_on_the_web_page_reaches_home_assistant(self):
        self.app.update_config({"vibrance": 1.8})
        self.bridge.publish_state()
        self.assertTrue(self.broker.wait_for(lambda b: self.state() == "1.80"))


class PageTest(unittest.TestCase):
    def test_settings_page_has_the_same_range(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('name="vibrance" type="number" step="0.1" min="0.5" max="2.5"', html)


if __name__ == "__main__":
    unittest.main()
