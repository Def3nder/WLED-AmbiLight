"""The two live sliders "Farbtemperatur" (blue–yellow) and "Farbton" (red–green)."""

import json
import os
import sys
import unittest
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam.colors import (LUMA, MOOD_MAX, MOOD_MIN, MOOD_RANGE_MAX, MOOD_RANGE_MIN, MOOD_STEP, ColorPipeline,  # noqa: E402
                            mood_gains)
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False

LAYOUT = dict(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2)
GRAYS = np.array([[40.0, 40.0, 40.0], [100.0, 100.0, 100.0], [180.0, 180.0, 180.0]])
COLORS = np.array([[200.0, 80.0, 30.0], [30.0, 120.0, 220.0], [90.0, 200.0, 90.0], [240.0, 220.0, 200.0]])


def pipe(**kw):
    kw.setdefault("saturation", 1.0)
    kw.setdefault("black_threshold", 0.0)
    return ColorPipeline((0, 0, 0), (1, 1, 1), **kw)


def luma(x):
    return np.atleast_2d(x) @ LUMA


class GainsTest(unittest.TestCase):
    def test_zero_is_exactly_nothing(self):
        np.testing.assert_array_equal(mood_gains(0.0, 0.0), np.ones(3))

    def test_the_brightness_of_a_gray_stays_for_every_setting(self):
        for t in (-1, -0.5, 0.3, 1):
            for s in (-1, -0.2, 0, 0.7, 1):
                self.assertAlmostEqual(1.0, float(mood_gains(t, s) @ LUMA), places=9, msg=f"{t}/{s}")

    def test_yellow_lowers_blue_and_blue_lowers_the_others(self):
        warm, cold = mood_gains(1, 0), mood_gains(-1, 0)
        self.assertLess(warm[2], 0.7)  # blue down
        self.assertGreaterEqual(warm[0], 1.0)  # red and green not down
        self.assertAlmostEqual(warm[0], warm[1])  # yellow is red and green together
        self.assertGreater(cold[2], 1.4)  # blue up
        self.assertLess(cold[0], 1.0)

    def test_green_and_red_are_opposite_and_blue_stays_close(self):
        green, red = mood_gains(0, 1), mood_gains(0, -1)
        self.assertGreater(green[1], green[0])
        self.assertGreater(red[0], red[1])
        # the ratio red/green of the one is the inverse of the other
        self.assertAlmostEqual(green[0] / green[1], red[1] / red[0], places=9)

    def test_at_the_ends_the_two_channels_of_an_axis_are_about_1_8_times_apart(self):
        warm, cold = mood_gains(1, 0), mood_gains(-1, 0)
        self.assertAlmostEqual(1.82, warm[0] / warm[2], delta=0.05)  # yellow: red (and green) against blue
        self.assertAlmostEqual(1.82, cold[2] / cold[0], delta=0.05)  # blue against red (and green)
        self.assertAlmostEqual(1.82, mood_gains(0, 1)[1] / mood_gains(0, 1)[0], delta=0.05)  # green against red
        self.assertAlmostEqual(1.82, mood_gains(0, -1)[0] / mood_gains(0, -1)[1], delta=0.05)  # red against green

    def test_the_range_multiplies_the_logarithm_of_the_ratios(self):
        for r in (1.0, 3.0, 5.0):
            want = 1.82 ** r
            self.assertAlmostEqual(want, mood_gains(1, 0, r)[0] / mood_gains(1, 0, r)[2], delta=0.03 * want)
            self.assertAlmostEqual(want, mood_gains(-1, 0, r)[2] / mood_gains(-1, 0, r)[0], delta=0.03 * want)
            self.assertAlmostEqual(want, mood_gains(0, 1, r)[1] / mood_gains(0, 1, r)[0], delta=0.03 * want)
            self.assertAlmostEqual(want, mood_gains(0, -1, r)[0] / mood_gains(0, -1, r)[1], delta=0.03 * want)
        np.testing.assert_array_equal(mood_gains(0.4, -0.2), mood_gains(0.4, -0.2, 1.0))  # without a range: 1

    def test_a_range_outside_its_limits_counts_as_the_limit_and_keeps_the_brightness(self):
        np.testing.assert_allclose(mood_gains(1, -1, 100), mood_gains(1, -1, MOOD_RANGE_MAX))
        np.testing.assert_allclose(mood_gains(1, -1, 0), mood_gains(1, -1, MOOD_RANGE_MIN))
        for r in (0.5, 3, 8):
            self.assertAlmostEqual(1.0, float(mood_gains(0.7, -0.4, r) @ LUMA), places=9)

    def test_the_four_ends_are_clean_colors(self):
        yellow, blue, green, red = mood_gains(1, 0, 3), mood_gains(-1, 0, 3), mood_gains(0, 1, 3), mood_gains(0, -1, 3)
        self.assertAlmostEqual(yellow[0], yellow[1])
        self.assertLess(yellow[2], 0.3 * yellow[0])
        self.assertAlmostEqual(blue[0], blue[1])
        self.assertGreater(blue[2], 3 * blue[0])
        self.assertAlmostEqual(green[0], green[2])  # red and blue go down together: a clean green, not a cyan
        self.assertGreater(green[1], 4 * green[0])
        self.assertAlmostEqual(red[1], red[2])  # green and blue go down together: a clean red, not a crimson
        self.assertGreater(red[0], 4 * red[1])

    def test_values_outside_the_range_count_as_the_limit(self):
        np.testing.assert_allclose(mood_gains(5, -9), mood_gains(1, -1))

    def test_more_means_more(self):
        ratios = [mood_gains(t, 0)[2] / mood_gains(t, 0)[0] for t in (0.0, 0.25, 0.5, 0.75, 1.0)]
        self.assertEqual(sorted(ratios, reverse=True), ratios)
        ratios = [mood_gains(0, s)[1] / mood_gains(0, s)[0] for s in (0.0, 0.25, 0.5, 0.75, 1.0)]
        self.assertEqual(sorted(ratios), ratios)


class PipelineTest(unittest.TestCase):
    def test_off_changes_not_a_bit(self):
        np.testing.assert_array_equal(pipe().correct(COLORS), pipe(temperature=0.0, tint=0.0).correct(COLORS))
        self.assertTrue(np.array_equal(pipe().correct(COLORS), COLORS))

    def test_yellow_makes_a_gray_warm_and_blue_makes_it_cold(self):
        warm = pipe(temperature=1.0).correct(GRAYS)
        cold = pipe(temperature=-1.0).correct(GRAYS)
        self.assertTrue(np.all(warm[:, 0] > warm[:, 2]))
        self.assertTrue(np.all(cold[:, 2] > cold[:, 0]))

    def test_red_and_green(self):
        green = pipe(tint=1.0).correct(GRAYS)
        red = pipe(tint=-1.0).correct(GRAYS)
        self.assertTrue(np.all(green[:, 1] > green[:, 0]))
        self.assertTrue(np.all(red[:, 0] > red[:, 1]))

    def test_the_brightness_of_grays_stays_exactly_and_that_of_colors_about(self):
        grays = np.array([[100.0, 100.0, 100.0], [30.0, 30.0, 30.0], [140.0, 140.0, 140.0]])  # (blue x 1.72 must stay below 255: a bright gray is clipped, see below)
        mild = np.array([[90.0, 100.0, 110.0], [110.0, 100.0, 90.0]])  # a color's brightness moves a little: the gains are fixed
        for t, s in ((1, 0), (-1, 0), (0, 1), (0, -1), (0.5, -0.5)):
            np.testing.assert_allclose(luma(pipe(temperature=t, tint=s).correct(grays)), luma(grays), atol=0.01)
            np.testing.assert_allclose(luma(pipe(temperature=t, tint=s).correct(mild)), luma(mild), rtol=0.03)

    def test_a_bright_color_is_clipped_not_dimmed_as_a_whole(self):
        out = pipe(tint=-1.0).correct(np.array([[200.0, 200.0, 200.0]]))  # red x 1.5 would be 300
        self.assertEqual(255.0, out[0, 0])  # red at the limit, the rest as it is: the color turns red and keeps its other channels
        self.assertAlmostEqual(200.0 * mood_gains(0, -1)[1], out[0, 1])

    def test_nothing_leaves_the_range_and_black_stays_black(self):
        x = np.array([[255.0, 255.0, 255.0], [0.0, 0.0, 0.0], [255.0, 0.0, 0.0], [0.0, 0.0, 255.0]])
        for t, s in ((1, 1), (-1, -1), (1, -1)):
            out = pipe(temperature=t, tint=s).correct(x)
            self.assertTrue(np.all(out >= 0) and np.all(out <= 255))
            np.testing.assert_array_equal(out[1], [0, 0, 0])

    def test_it_works_after_saturation_and_so_tints_even_a_color_made_gray(self):
        out = pipe(saturation=0.5, temperature=1.0).correct(np.array([[120.0, 120.0, 120.0]]))
        self.assertGreater(out[0, 0], out[0, 2])  # the saturation has nothing to do with it

    def test_with_the_standard_range_the_ends_are_unmistakable(self):
        gray = np.array([[100.0, 100.0, 100.0]])
        yellow, blue = pipe(temperature=1.0, mood_range=3.0).correct(gray)[0], pipe(temperature=-1.0, mood_range=3.0).correct(gray)[0]
        green, red = pipe(tint=1.0, mood_range=3.0).correct(gray)[0], pipe(tint=-1.0, mood_range=3.0).correct(gray)[0]
        self.assertTrue(yellow[0] > 90 and yellow[1] > 90 and yellow[2] < 30, yellow)
        self.assertTrue(blue[2] == 255 and blue[0] < 90 and blue[1] < 90, blue)
        self.assertTrue(green[1] > 110 and green[0] < 35 and green[2] < 35, green)
        self.assertTrue(red[0] == 255 and red[1] < 60 and red[2] < 60, red)

    def test_it_comes_before_the_black_threshold(self):
        x = np.array([[10.0, 10.0, 10.0]])
        self.assertTrue(np.all(pipe(black_threshold=30.0, temperature=1.0).correct(x) == 0))

    def test_an_empty_input_is_fine(self):
        self.assertEqual((0, 3), pipe(temperature=1.0).correct(np.zeros((0, 3))).shape)


class SettingsTest(unittest.TestCase):
    def make(self, **kw):
        return Ambilight(Config(**LAYOUT, **kw), None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)

    def test_the_range_default_is_three_and_it_is_kept_between_half_and_eight(self):
        self.assertEqual(3.0, Config().color_mood_range)
        app = self.make()
        app.update_config({"color_mood_range": 99})
        self.assertEqual(8.0, app.cfg.color_mood_range)
        app.update_config({"color_mood_range": 0})
        self.assertEqual(0.5, app.cfg.color_mood_range)

    def test_a_new_range_reaches_the_running_colors(self):
        app = self.make(color_temperature=1.0)
        app.update_config({"color_mood_range": 1.0})
        weak = app.colors.correct(GRAYS[:2])[:, 2] / app.colors.correct(GRAYS[:2])[:, 0]
        app.update_config({"color_mood_range": 5.0})
        strong = app.colors.correct(GRAYS[:2])[:, 2] / app.colors.correct(GRAYS[:2])[:, 0]
        self.assertTrue(np.all(strong < weak / 3))

    def test_defaults_and_range(self):
        cfg = Config()
        self.assertEqual((0.0, 0.0), (cfg.color_temperature, cfg.color_tint))
        app = self.make()
        app.update_config({"color_temperature": 5, "color_tint": -7})
        self.assertEqual((1.0, -1.0), (app.cfg.color_temperature, app.cfg.color_tint))

    def test_a_change_reaches_the_colors_at_once(self):
        app = self.make()
        before = app.colors.correct(GRAYS)
        app.update_config({"color_temperature": 0.5})
        after = app.colors.correct(GRAYS)
        self.assertFalse(np.array_equal(before, after))
        self.assertEqual(0.5, app.colors.temperature)
        app.update_config({"color_tint": -0.4})
        self.assertEqual(-0.4, app.colors.tint)

    def test_the_status_and_the_page_have_them(self):
        from ambicam.web import serve

        app = self.make(color_temperature=0.2, color_tint=-0.1)
        server = serve(app, "127.0.0.1", 0)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/status", timeout=10) as r:
                cfg = json.load(r)["config"]
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual((0.2, -0.1), (cfg["color_temperature"], cfg["color_tint"]))
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('name="color_temperature"', html)
        self.assertIn('name="color_tint"', html)
        self.assertIn('name="color_mood_range"', html)


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, **LAYOUT)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/availability") == "online"
                                             and "ambicam/state/letterbox" in b.retained), "keine Zustände angekommen")

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def config_of(self, obj):
        return json.loads(self.broker.retained[f"homeassistant/number/ambicam/{obj}/config"])

    def test_two_sliders_under_controls(self):
        for obj, name in (("color_temperature", "Farbtemperatur"), ("color_tint", "Farbton")):
            c = self.config_of(obj)
            self.assertEqual(name, c["name"])
            self.assertEqual((MOOD_MIN, MOOD_MAX, MOOD_STEP, "slider"), (c["min"], c["max"], c["step"], c["mode"]))
            self.assertNotIn("entity_category", c)  # "Controls", where the user looks while watching
            self.assertEqual(f"ambicam/set/{obj}", c["command_topic"])
            self.assertEqual("0.00", self.broker.retained[f"ambicam/state/{obj}"])

    def test_moving_them_changes_the_colors_live_and_is_echoed(self):
        self.broker.inject("ambicam/set/color_temperature", "0.5")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_temperature") == "0.50"))
        self.assertEqual(0.5, self.app.cfg.color_temperature)
        self.assertEqual(0.5, self.app.colors.temperature)  # the running pipeline, not only the setting
        self.broker.inject("ambicam/set/color_tint", "-0.3")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_tint") == "-0.30"))
        self.assertEqual(-0.3, self.app.colors.tint)

    def test_values_are_snapped_to_the_steps_and_kept_in_range(self):
        self.broker.inject("ambicam/set/color_temperature", "0.333")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_temperature") == "0.34"))
        self.broker.inject("ambicam/set/color_tint", "7")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_tint") == "1.00"))
        self.broker.inject("ambicam/set/color_tint", "-7")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_tint") == "-1.00"))

    def test_the_range_is_a_number_under_configuration_and_works_live(self):
        c = self.config_of("color_mood_range")
        self.assertEqual((0.5, 8.0, 0.5, "box", "config"), (c["min"], c["max"], c["step"], c["mode"], c["entity_category"]))
        self.assertEqual("3.0", self.broker.retained["ambicam/state/color_mood_range"])
        self.broker.inject("ambicam/set/color_mood_range", "5")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_mood_range") == "5.0"))
        self.assertEqual(5.0, self.app.cfg.color_mood_range)
        self.broker.inject("ambicam/set/color_mood_range", "2.7")  # snapped to half steps
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_mood_range") == "2.5"))
        self.broker.inject("ambicam/set/color_mood_range", "50")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_mood_range") == "8.0"))

    def test_a_change_on_the_page_reaches_home_assistant(self):
        self.app.update_config({"color_temperature": -0.2})
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/color_temperature") == "-0.20"))


if __name__ == "__main__":
    unittest.main()
