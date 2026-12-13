"""Color gain: a software multiplier on the colors for a camera that sees the screen dark (the camera itself is untouched)."""

import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_flip import STANDARD, make_app  # noqa: E402
from test_smoothing_mqtt import HAVE_PAHO  # noqa: E402

from ambicam.colors import ColorPipeline  # noqa: E402
from ambicam.config import CALIBRATION_KEYS, Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource, render_room  # noqa: E402


def run(gain, *colors, **kw):
    kw.setdefault("saturation", 1.0)
    return ColorPipeline(black_threshold=0, gain=gain, **kw).correct(np.array(colors, dtype=float))


def hue_ratios(rgb):
    rgb = np.asarray(rgb, float)
    return rgb / rgb.max()


class ColorTest(unittest.TestCase):
    def test_one_changes_nothing(self):
        colors = [[40, 30, 20], [100, 60, 40], [250, 250, 250], [255, 0, 0]]
        np.testing.assert_allclose(run(1.0, *colors), np.array(colors, float))

    def test_dark_and_medium_colors_get_proportionally_brighter(self):
        np.testing.assert_allclose(run(2.0, [40, 30, 20], [100, 60, 40]), [[80, 60, 40], [200, 120, 80]])

    def test_below_one_it_darkens(self):
        np.testing.assert_allclose(run(0.5, [100, 60, 40]), [[50, 30, 20]])

    def test_what_would_pass_the_maximum_keeps_its_hue_instead_of_turning_white(self):
        out = run(4.0, [200.0, 100.0, 50.0])[0]
        self.assertAlmostEqual(255.0, out.max())
        np.testing.assert_allclose(hue_ratios(out), hue_ratios([200, 100, 50]), atol=1e-9)
        # a plain clip would have turned it into (255, 255, 200): a different, washed-out color
        self.assertLess(out[1], 150)

    def test_white_stays_white_and_pure_colors_stay_pure(self):
        np.testing.assert_allclose(run(3.0, [250, 250, 250], [255, 255, 255]), [[255, 255, 255], [255, 255, 255]])
        # a pure color stays pure (the other channels stay 0), a weaker one just gets brighter up to the maximum
        np.testing.assert_allclose(run(3.0, [255, 0, 0], [0, 200, 0]), [[255, 0, 0], [0, 255, 0]])

    def test_black_stays_black(self):
        np.testing.assert_allclose(run(4.0, [0, 0, 0]), [[0, 0, 0]])

    def test_more_gain_never_makes_a_color_darker(self):
        rng = np.random.default_rng(5)
        colors = rng.uniform(0, 255, (300, 3))
        previous = run(1.0, *colors).max(axis=1)
        for gain in (1.5, 2.0, 3.0, 4.0):
            current = run(gain, *colors).max(axis=1)
            self.assertTrue(np.all(current >= previous - 1e-9), gain)
            previous = current

    def test_result_stays_in_range_also_together_with_saturation_and_vibrance(self):
        rng = np.random.default_rng(6)
        colors = rng.uniform(0, 255, (500, 3))
        out = run(4.0, *colors, saturation=2.5, vibrance=2.5)
        self.assertTrue(out.min() >= 0.0 and out.max() <= 255.0 and np.all(np.isfinite(out)))

    def test_it_comes_before_saturation(self):
        # the order only matters when a color reaches the maximum, so use one that does: 150/100/60 doubled clips
        color = [[150.0, 100.0, 60.0]]
        gain_then_saturation = run(1.0, *run(2.0, *color), saturation=1.5)
        saturation_then_gain = run(2.0, *run(1.0, *color, saturation=1.5))
        self.assertFalse(np.allclose(gain_then_saturation, saturation_then_gain), "the test color must tell the orders apart")
        np.testing.assert_allclose(run(2.0, *color, saturation=1.5), gain_then_saturation)

    def test_it_also_works_with_a_color_profile(self):
        from ambicam.colorprofile import ColorProfile

        identity = {"xs": [[0, 255]] * 3, "ys": [[0, 255]] * 3, "matrix": np.eye(3).tolist()}
        pipe = ColorPipeline(black_threshold=0, saturation=1.0, profile=ColorProfile.from_dict(identity), gain=2.0)
        np.testing.assert_allclose(pipe.correct(np.array([[50.0, 40.0, 30.0]])), [[100, 80, 60]], atol=1e-9)

    def test_no_leds_is_no_problem(self):
        self.assertEqual((0, 3), ColorPipeline(gain=2.0).correct(np.zeros((0, 3))).shape)


class PipelineTest(unittest.TestCase):
    def targets(self, gain):
        app = make_app(color_gain=gain, saturation=1.0)
        app.process(STANDARD, now=1.0)
        return app.smoother.target.copy()

    def test_default_is_unchanged(self):
        self.assertEqual(1.0, Config().color_gain)
        plain = make_app(saturation=1.0)
        plain.process(STANDARD, now=1.0)
        np.testing.assert_array_equal(plain.smoother.target, self.targets(1.0))

    def test_more_gain_gives_brighter_leds(self):
        self.assertGreater(self.targets(2.0).mean(), self.targets(1.0).mean() * 1.05)  # bright colors have little room left

    def test_a_dark_picture_becomes_about_twice_as_bright_with_gain_2(self):
        dim = render_room(np.full((540, 960, 3), 60, np.uint8), seed=2)  # the camera sees the screen dark
        means = []
        for gain in (1.0, 2.0):
            app = make_app(color_gain=gain, saturation=1.0)
            app.process(dim, now=1.0)
            means.append(float(app.smoother.target.mean()))
        self.assertGreater(means[1] / means[0], 1.8)

    def test_changing_it_while_running_takes_effect(self):
        app = make_app(saturation=1.0)
        app.process(STANDARD, now=1.0)
        before = app.smoother.target.copy()
        app.update_config({"color_gain": 2.5})
        app.process(STANDARD, now=2.0)
        self.assertFalse(np.allclose(before, app.smoother.target))

    def test_it_does_not_touch_the_camera(self):
        app = make_app(color_gain=3.0)
        before = (app.cfg.exposure_us, app.cfg.analogue_gain, app.cfg.usb_gain)
        app.process(STANDARD, now=1.0)
        self.assertEqual(before, (app.cfg.exposure_us, app.cfg.analogue_gain, app.cfg.usb_gain))
        self.assertNotIn("color_gain", __import__("ambicam.config", fromlist=["CAMERA_KEYS"]).CAMERA_KEYS)

    def test_it_belongs_to_the_settings_not_to_the_calibration(self):
        self.assertNotIn("color_gain", CALIBRATION_KEYS)
        self.assertEqual(1.7, Config(color_gain=1.7).settings_dict()["color_gain"])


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
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/color_gain" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def state(self):
        return self.broker.retained.get("ambicam/state/color_gain")

    def test_a_slider_from_0_5_to_4_in_steps_of_0_1_under_controls(self):
        entity = json.loads(self.broker.retained["homeassistant/number/ambicam/color_gain/config"])
        self.assertEqual("Farbverstärkung", entity["name"])
        self.assertEqual("slider", entity["mode"])
        self.assertEqual((0.5, 4.0, 0.1), (entity["min"], entity["max"], entity["step"]))
        self.assertNotIn("entity_category", entity)
        self.assertEqual("ambicam/set/color_gain", entity["command_topic"])
        self.assertEqual("1.00", self.state())

    def test_every_step_reaches_the_app_and_is_echoed(self):
        for tenth in range(5, 41):
            value = tenth / 10
            self.broker.inject("ambicam/set/color_gain", str(value))
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == f"{value:.2f}"), value)
            self.assertAlmostEqual(value, self.app.cfg.color_gain)

    def test_float_noise_is_cleaned_up_and_the_range_is_enforced(self):
        for sent, shown in (("1.2000000000000002", "1.20"), ("9", "4.00"), ("0", "0.50"), ("-4", "0.50")):
            self.broker.inject("ambicam/set/color_gain", sent)
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == shown), sent)

    def test_a_change_on_the_web_page_reaches_home_assistant(self):
        self.app.update_config({"color_gain": 2.2})
        self.bridge.publish_state()
        self.assertTrue(self.broker.wait_for(lambda b: self.state() == "2.20"))


class PageTest(unittest.TestCase):
    def test_settings_page_has_the_same_range(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('name="color_gain" type="number" step="0.1" min="0.5" max="4"', html)


if __name__ == "__main__":
    unittest.main()
