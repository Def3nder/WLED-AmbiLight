"""Blur along the LED strip: the filter, its place in the pipeline, Home Assistant and the settings page."""

import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_flip import STANDARD, make_app  # noqa: E402
from test_smoothing_mqtt import HAVE_PAHO  # noqa: E402

from ambicam.colors import BLUR_LEVELS, blur_along_strip, blur_sigma  # noqa: E402
from ambicam.config import CALIBRATION_KEYS, Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402


def spike(n=41, at=20):
    colors = np.zeros((n, 3))
    colors[at] = (255.0, 0.0, 0.0)
    return colors


class FilterTest(unittest.TestCase):
    def test_zero_is_off_and_returns_the_same_colors(self):
        colors = np.random.default_rng(1).uniform(0, 255, (30, 3))
        np.testing.assert_array_equal(colors, blur_along_strip(colors, 0.0))
        np.testing.assert_array_equal(colors, blur_along_strip(colors, -1.0))

    def test_a_single_lit_led_becomes_a_symmetric_bell(self):
        out = blur_along_strip(spike(), 2.0)[:, 0]
        self.assertEqual(int(np.argmax(out)), 20)
        np.testing.assert_allclose(out[20 - 8:20], out[21:21 + 8][::-1], atol=1e-9)
        self.assertGreater(out[19], out[18])
        self.assertLess(out[20], 255.0)
        self.assertGreater(out[17], 1.0)  # reaches several LEDs

    def test_the_light_is_spread_not_lost(self):
        self.assertAlmostEqual(255.0, blur_along_strip(spike(), 2.0)[:, 0].sum(), places=6)

    def test_a_larger_value_spreads_wider_and_lower(self):
        narrow, wide = blur_along_strip(spike(), 1.0)[:, 0], blur_along_strip(spike(), 4.0)[:, 0]
        self.assertGreater(narrow[20], wide[20])
        self.assertGreater(wide[12], narrow[12])

    def test_a_uniform_strip_stays_exactly_as_it_is_also_at_the_ends(self):
        uniform = np.full((25, 3), (200.0, 120.0, 30.0))
        np.testing.assert_allclose(uniform, blur_along_strip(uniform, 5.0), atol=1e-9)

    def test_channels_do_not_mix(self):
        out = blur_along_strip(spike(), 2.0)
        self.assertTrue(np.all(out[:, 1:] == 0))

    def test_hard_edge_becomes_a_ramp_and_the_ends_do_not_fade(self):
        colors = np.zeros((60, 3))
        colors[30:] = 200.0
        out = blur_along_strip(colors, 3.0)[:, 0]
        self.assertTrue(np.all(np.diff(out) >= -1e-9))  # monotone ramp
        self.assertAlmostEqual(0.0, out[0], places=3)
        self.assertAlmostEqual(200.0, out[-1], places=3)
        self.assertTrue(0 < out[28] < out[31] < 200)

    def test_the_strip_is_not_a_ring(self):
        colors = np.zeros((30, 3))
        colors[-1] = 255.0
        self.assertEqual(0.0, blur_along_strip(colors, 2.0)[0, 0])  # the other end gets nothing

    def test_tiny_strips_and_huge_values_are_harmless(self):
        one = np.array([[10.0, 20.0, 30.0]])
        np.testing.assert_array_equal(one, blur_along_strip(one, 3.0))
        self.assertEqual((0, 3), blur_along_strip(np.zeros((0, 3)), 3.0).shape)
        out = blur_along_strip(spike(), 10_000.0)
        self.assertEqual(spike().shape, out.shape)
        self.assertTrue(np.all(np.isfinite(out)))


class LevelsTest(unittest.TestCase):
    def test_level_0_is_off_and_the_ends_are_0_4_and_20_leds(self):
        self.assertEqual(0.0, blur_sigma(0))
        self.assertAlmostEqual(0.4, blur_sigma(1))
        self.assertAlmostEqual(20.0, blur_sigma(BLUR_LEVELS))
        self.assertEqual(20, BLUR_LEVELS)

    def test_logarithmic_every_level_is_the_same_factor_wider(self):
        sigmas = [blur_sigma(n) for n in range(1, BLUR_LEVELS + 1)]
        ratios = [b / a for a, b in zip(sigmas, sigmas[1:])]
        self.assertTrue(all(abs(r - ratios[0]) < 1e-9 for r in ratios))
        self.assertAlmostEqual(1.229, ratios[0], places=3)
        # the point of it: the low levels are fine steps, the high ones coarse, so every step *feels* alike
        self.assertLess(sigmas[1] - sigmas[0], 0.15)
        self.assertGreater(sigmas[-1] - sigmas[-2], 3.0)

    def test_out_of_range_and_fractional_values_are_made_sensible(self):
        self.assertEqual(0.0, blur_sigma(-5))
        self.assertAlmostEqual(20.0, blur_sigma(99))
        self.assertEqual(blur_sigma(8), blur_sigma(7.6))  # rounds to the nearest level

    def test_a_level_changes_the_picture_more_than_the_one_below(self):
        widths = []
        for n in range(1, BLUR_LEVELS + 1):
            out = blur_along_strip(spike(81, 40), blur_sigma(n))[:, 0]
            widths.append(float((out > 1.0).sum()))  # how many LEDs show some of the light
        self.assertTrue(all(b >= a for a, b in zip(widths, widths[1:])))
        self.assertGreater(widths[-1], 3 * widths[8])


class PipelineTest(unittest.TestCase):
    def targets(self, level):
        app = make_app(led_blur=level)
        app.process(STANDARD, now=1.0)
        return app.smoother.target.copy()

    def test_off_by_default_and_changes_nothing(self):
        self.assertEqual(0, Config().led_blur)
        with_zero, plain = self.targets(0), make_app()
        plain.process(STANDARD, now=1.0)
        np.testing.assert_array_equal(plain.smoother.target, with_zero)

    def test_neighbouring_leds_get_closer_in_color(self):
        sharp, soft = self.targets(0), self.targets(12)
        step = lambda c: float(np.abs(np.diff(c, axis=0)).max())  # noqa: E731  the biggest jump between two LEDs
        self.assertGreater(step(sharp), 100.0, "the test picture needs a hard color edge")
        self.assertLess(step(soft), step(sharp) * 0.5)

    def test_the_pipeline_uses_the_width_that_belongs_to_the_level(self):
        sharp = self.targets(0)
        for level in (1, 5, 12, 20):
            np.testing.assert_allclose(self.targets(level), blur_along_strip(sharp, blur_sigma(level)), atol=1e-9, err_msg=str(level))

    def test_a_higher_level_is_softer(self):
        step = lambda c: float(np.abs(np.diff(c, axis=0)).max())  # noqa: E731
        steps = [step(self.targets(n)) for n in (0, 6, 12, 18)]
        self.assertTrue(all(b < a for a, b in zip(steps, steps[1:])), steps)

    def test_overall_brightness_stays(self):
        self.assertAlmostEqual(self.targets(0).mean(), self.targets(12).mean(), delta=4.0)

    def test_changing_it_takes_effect_on_the_next_frame(self):
        app = make_app()
        app.process(STANDARD, now=1.0)
        before = app.smoother.target.copy()
        app.update_config({"led_blur": 12})
        app.process(STANDARD, now=2.0)
        self.assertFalse(np.allclose(before, app.smoother.target))

    def test_it_belongs_to_the_settings_not_to_the_calibration(self):
        self.assertNotIn("led_blur", CALIBRATION_KEYS)
        self.assertEqual(9, Config(led_blur=9).settings_dict()["led_blur"])

    def test_a_value_from_the_old_scale_or_the_web_form_becomes_a_whole_level(self):
        cfg = Config()
        cfg.update({"led_blur": "7"})  # the page sends strings
        self.assertEqual(7, cfg.led_blur)
        cfg.update({"led_blur": 3.4})
        self.assertEqual(3, cfg.led_blur)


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
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/led_blur" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def state(self):
        return self.broker.retained.get("ambicam/state/led_blur")

    def test_a_slider_with_20_levels_under_controls(self):
        entity = json.loads(self.broker.retained["homeassistant/number/ambicam/led_blur/config"])
        self.assertEqual("Weichzeichnung", entity["name"])
        self.assertNotIn("entity_category", entity)  # no category = under "Controls"
        self.assertEqual((0, 20, 1, "slider"), (entity["min"], entity["max"], entity["step"], entity["mode"]))
        self.assertEqual("ambicam/set/led_blur", entity["command_topic"])
        self.assertEqual("0", self.state())

    def test_every_level_reaches_the_app_and_is_echoed(self):
        for level in range(0, 21):
            self.broker.inject("ambicam/set/led_blur", str(level))
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == str(level)), level)
            self.assertEqual(level, self.app.cfg.led_blur)

    def test_values_out_of_range_are_limited_and_fractions_rounded(self):
        for sent, shown in (("99", "20"), ("-3", "0"), ("7.6", "8"), ("7.4", "7")):
            self.broker.inject("ambicam/set/led_blur", sent)
            self.assertTrue(self.broker.wait_for(lambda b: self.state() == shown), sent)

    def test_a_change_on_the_web_page_reaches_home_assistant(self):
        self.app.update_config({"led_blur": 6})
        self.bridge.publish_state()
        self.assertTrue(self.broker.wait_for(lambda b: self.state() == "6"))


class PageTest(unittest.TestCase):
    def test_settings_page_offers_the_20_levels_with_their_width(self):
        import re

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        select = re.search(r'<select name="led_blur">(.*?)</select>', html, re.S).group(1)
        options = re.findall(r'<option value="(\d+)">(.*?)</option>', select)
        self.assertEqual([str(n) for n in range(21)], [v for v, _ in options])
        self.assertIn("aus", options[0][1])
        for value, text in options[1:]:
            self.assertIn(str(round(blur_sigma(int(value)), 1)).replace(".", ","), text, f"level {value}")


if __name__ == "__main__":
    unittest.main()
