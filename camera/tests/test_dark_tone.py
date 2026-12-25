"""Dark-tone stabilisation: dark LEDs borrow the hue of the brighter area around them and change it slowly."""

import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam.config import Config  # noqa: E402
from ambicam.darktone import (DARK_TONE_MAX, DARK_TONE_MIN, DARK_TONE_STEP, LUMA, RANGE_AT_ONE,  # noqa: E402
                              DarkToneStabilizer)
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, StillSource, render_room  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False

ORANGE = np.array([210.0, 110.0, 25.0])
LAYOUT = dict(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)


def luma(x):
    return np.asarray(x) @ LUMA


def peak(x):
    return np.asarray(x).max(axis=-1)


def fire_strip(n=72, blue_offset=9.0, dark_from=40):
    """Bright orange that fades out towards the end; the dark end carries a bluish cast of noise."""
    x = np.array([ORANGE * max(0.0, 1.0 - i / 50.0) for i in range(n)])
    x[dark_from:, 2] += blue_offset
    return x


class OffAndUntouchedTest(unittest.TestCase):
    def test_strength_zero_returns_the_colors_untouched(self):
        x = fire_strip()
        out = DarkToneStabilizer(0.0).apply(x, 0.0)
        self.assertIs(x, out)  # nothing is even copied

    def test_bright_leds_pass_through_exactly_at_every_strength(self):
        rng = np.random.default_rng(3)
        x = rng.uniform(0, 255, (60, 3))
        x = x[peak(x) > RANGE_AT_ONE + 1]  # all clearly brighter than the whole range that counts as dark
        for s in (0.05, 0.3, 0.6, 1.0):
            out = DarkToneStabilizer(s).apply(x, 0.0)
            np.testing.assert_array_equal(x, out, f"strength {s}")

    def test_a_strip_that_is_bright_everywhere_is_not_changed_at_all(self):
        x = np.tile([200.0, 120.0, 30.0], (40, 1))
        np.testing.assert_array_equal(x, DarkToneStabilizer(1.0).apply(x, 0.0))

    def test_a_bright_pure_blue_is_not_dark_although_its_luma_is_low(self):
        """(0, 0, 255) has a luma of 18 but is a fully lit LED: it must keep its hue amid orange ones."""
        x = np.tile(ORANGE, (40, 1))
        x[20] = [0.0, 0.0, 255.0]
        self.assertLess(luma(x[20]), 20)
        np.testing.assert_array_equal(x[20], DarkToneStabilizer(1.0).apply(x, 0.0)[20])

    def test_bright_leds_between_dark_ones_keep_their_own_hue(self):
        """The differences between LEDs stay: a bright green LED amid dark orange ones is not turned orange."""
        x = np.tile(ORANGE * 0.1, (40, 1))
        x[20] = [20.0, 230.0, 20.0]
        out = DarkToneStabilizer(0.8).apply(x, 0.0)
        np.testing.assert_array_equal(x[20], out[20])


class HueFromTheSurroundingsTest(unittest.TestCase):
    def test_the_bluish_cast_at_the_dark_end_turns_orange_again(self):
        x = fire_strip()
        out = DarkToneStabilizer(0.6).apply(x, 0.0)
        for i in (41, 43, 45):  # dark, with the cast: clearly more blue than the orange it should be (B/R about 0.12)
            self.assertGreater(x[i, 2], 0.25 * x[i, 0], "setup: this LED should look bluish")
            self.assertGreater(out[i, 0], 2 * out[i, 2], f"LED {i}: orange again, not blue: {out[i]}")
            self.assertGreater(out[i, 0], out[i, 1])

    def test_the_brightness_of_every_led_stays(self):
        x = fire_strip()
        out = DarkToneStabilizer(0.6).apply(x, 0.0)
        np.testing.assert_allclose(luma(out), luma(x), rtol=0.02, atol=0.05)

    def test_the_order_of_the_brightness_is_kept_so_the_leds_stay_different(self):
        x = fire_strip()
        out = DarkToneStabilizer(1.0).apply(x, 0.0)
        np.testing.assert_allclose(np.sort(luma(out)), np.sort(luma(x)), rtol=0.02, atol=0.05)
        self.assertTrue(np.all(np.diff(luma(out)[:40]) <= 1e-9), "the fade stays a fade")

    def test_black_stays_black_and_nothing_gets_negative_or_too_bright(self):
        x = fire_strip()
        x[60:] = 0.0
        out = DarkToneStabilizer(1.0).apply(x, 0.0)
        self.assertTrue(np.all(out[60:] == 0.0))
        self.assertTrue(np.all(out >= 0.0) and np.all(out <= 255.0) and np.all(np.isfinite(out)))
        self.assertEqual((72, 3), out.shape)

    def test_a_dark_area_whose_neighbours_agree_keeps_its_own_hue(self):
        """A dark blue night sky is real: where the dark LEDs around agree, their hue is the anchor, not the fire far away."""
        n = 90
        x = np.zeros((n, 3))
        x[:15] = ORANGE * 0.9           # a bright fire at one end
        x[40:] = [6.0, 10.0, 40.0]      # dark blue sky far away from it
        out = DarkToneStabilizer(0.7).apply(x, 0.0)
        for i in (55, 65, 75, 85):
            self.assertGreater(out[i, 2], 2.5 * out[i, 0], f"LED {i} must stay blue: {out[i]}")

    def test_where_everything_around_is_black_the_mood_of_the_whole_picture_is_used(self):
        n = 90
        x = np.zeros((n, 3))
        x[:12] = ORANGE * 0.9           # the only bright thing: orange
        x[60:] = [1.0, 1.0, 4.0]        # a far, practically black end with a blue tint (noise)
        out = DarkToneStabilizer(0.7).apply(x, 0.0)
        self.assertGreater(out[75, 0], out[75, 2], f"the far black end takes the orange mood: {out[75]}")

    def test_an_led_that_is_off_has_no_hue_to_lose_and_comes_on_in_the_hue_around_it(self):
        x = fire_strip()
        x[45] = 0.0
        d = DarkToneStabilizer(0.6)
        d.apply(x, 0.0)
        x2 = x.copy()
        x2[45] = [4.0, 4.0, 4.0]       # now it lights up a little (gray)
        out = d.apply(x2, 0.02)
        self.assertGreater(out[45, 0], out[45, 2])

    def test_a_stronger_slider_widens_the_range_that_counts_as_dark(self):
        x = np.tile(ORANGE * 0.30, (60, 1))     # largest channel about 63: dark only for a larger strength
        x[30] = [8.0, 20.0, 45.0]                # an odd, fairly dark blue one amid them
        weak = DarkToneStabilizer(0.1).apply(x, 0.0)
        strong = DarkToneStabilizer(1.0).apply(x, 0.0)
        np.testing.assert_array_equal(x[30], weak[30])      # 45 is not dark for 0.1 (range 33)
        self.assertGreater(strong[30, 0], strong[30, 2])    # but for 1.0 it takes the orange of its surroundings


class SlowAndStableTest(unittest.TestCase):
    def test_a_dark_led_changes_its_hue_slowly_a_bright_one_at_once(self):
        n = 60
        base = np.tile(ORANGE * 0.12, (n, 1))        # dark orange everywhere (luma about 15)
        base[:10] = ORANGE                            # and a bright part
        d = DarkToneStabilizer(0.8)
        t = 0.0
        for _ in range(20):                           # settle for 0.4 s at 50 frames/s
            d.apply(base, t)
            t += 0.02
        spike = base.copy()
        spike[40] = [8.0, 8.0, 32.0]                  # a blue flash on a dark LED
        spike[5] = [10.0, 10.0, 230.0]                # and a really bright blue one (its luma is low, but it is not dark)
        out = d.apply(spike, t)
        self.assertGreater(out[40, 0], out[40, 2], "one frame of blue noise does not turn the dark LED blue")
        np.testing.assert_array_equal(spike[5], out[5])  # the bright one shows its blue right away

    def test_the_hue_of_a_dark_led_does_arrive_but_takes_about_a_second(self):
        n = 60
        d = DarkToneStabilizer(0.8)
        x = np.tile(ORANGE * 0.12, (n, 1))
        x[:10] = ORANGE
        t = 0.0
        for _ in range(20):
            d.apply(x, t)
            t += 0.02
        # the whole dark area turns blue for good (the film really does that, the bright part stays orange)
        y = x.copy()
        y[30:] = [3.0, 7.0, 40.0]
        first = d.apply(y, t)[45]
        for _ in range(100):                          # 2 s later
            t += 0.02
            later = d.apply(y, t)[45]
        self.assertGreater(first[0], first[2])        # not yet blue right after the change
        self.assertGreater(later[2], later[0])        # but blue (it is what the surroundings look like) after about a second or two

    def test_the_darker_an_led_the_slower_its_hue_follows(self):
        """The time constant grows with the darkness: a medium dark LED (weight about 0.33) follows faster than the
        slowest one (1.5 s), but not at once. Measured on the hue state after one frame."""
        n = 60
        d = DarkToneStabilizer(0.8)
        x = np.tile(ORANGE, (n, 1))
        x[30] = ORANGE * (70.0 / 210.0)            # largest channel 70: weight about 0.33 at strength 0.8
        t = 0.0
        for _ in range(20):
            d.apply(x, t)
            t += 0.02
        before = d._u[30].copy()
        y = x.copy()
        y[30] = [8.0, 20.0, 70.0]                   # its own hue flips to blue, the surroundings stay orange
        d.apply(y, t)
        moved = d._u[30, 2] - before[2]             # the blue share of its hue, which goes from 0.12 up towards 0.7 - 1
        self.assertGreater(moved, 0.02, "far too slow: a medium dark LED should follow within a few tenths of a second")
        self.assertLess(moved, 0.07, "far too fast: the hue must not jump in one frame")

    def test_the_time_constant_of_a_fully_dark_led_is_the_slow_one(self):
        """With the same flip a fully dark LED (weight 1) ignores its own hue and shows the hue around it: nothing moves."""
        n = 60
        d = DarkToneStabilizer(0.8)
        x = np.tile(ORANGE, (n, 1))
        x[30] = ORANGE * (12.0 / 210.0)
        t = 0.0
        for _ in range(20):
            d.apply(x, t)
            t += 0.02
        before = d._u[30].copy()
        y = x.copy()
        y[30] = [2.0, 3.0, 12.0]
        d.apply(y, t)
        np.testing.assert_allclose(d._u[30], before, atol=0.01)

    def test_the_same_timestamp_twice_changes_nothing(self):
        d = DarkToneStabilizer(0.6)
        x = fire_strip()
        a = d.apply(x, 1.0)
        b = d.apply(x, 1.0)
        np.testing.assert_allclose(a, b)

    def test_a_scene_cut_resets_at_once(self):
        d = DarkToneStabilizer(0.8)
        night = np.tile([3.0, 7.0, 40.0], (60, 1))
        t = 0.0
        for _ in range(60):
            d.apply(night, t)
            t += 0.02
        fire = fire_strip(60, blue_offset=0.0, dark_from=60)       # a cut to a bright orange scene (dark at its end)
        out = d.apply(fire, t)
        np.testing.assert_allclose(luma(out), luma(fire), rtol=0.02, atol=0.05)
        self.assertGreater(out[45, 0], 2 * out[45, 2])              # orange right away, not blue from the old scene

    def test_a_strip_of_another_length_starts_fresh_instead_of_crashing(self):
        d = DarkToneStabilizer(0.6)
        d.apply(fire_strip(72), 0.0)
        d.configure(0.6, 40)                         # the strip changed
        out = d.apply(fire_strip(40, dark_from=30), 0.02)
        self.assertEqual((40, 3), out.shape)

    def test_changing_the_strength_keeps_the_state_and_zero_forgets_it(self):
        d = DarkToneStabilizer(0.6)
        d.apply(fire_strip(), 0.0)
        d.configure(0.8, 72)
        self.assertIsNotNone(d._u)
        d.configure(0.0, 72)
        self.assertIsNone(d._u)

    def test_tiny_strips_and_empty_input_do_not_crash(self):
        d = DarkToneStabilizer(1.0)
        self.assertEqual(0, len(d.apply(np.zeros((0, 3)), 0.0)))
        one = np.array([[5.0, 5.0, 9.0]])
        np.testing.assert_array_equal(one, d.apply(one, 0.0))
        two = d.apply(np.array([[5.0, 5.0, 9.0], [150.0, 80.0, 20.0]]), 0.0)
        self.assertEqual((2, 3), two.shape)
        self.assertTrue(np.all(np.isfinite(two)))

    def test_all_black_and_all_the_same_do_not_produce_nan(self):
        d = DarkToneStabilizer(1.0)
        for x in (np.zeros((30, 3)), np.full((30, 3), 2.0), np.full((30, 3), 255.0)):
            out = d.apply(x, 0.0)
            self.assertTrue(np.all(np.isfinite(out)))
            np.testing.assert_allclose(out, x, atol=1e-6)


class PipelineTest(unittest.TestCase):
    def make(self, dark_tone):
        # a picture that is bright orange in the middle and fades to dark with a bluish edge
        h, w = 540, 960
        screen = np.zeros((h, w, 3), np.uint8)
        gx = np.linspace(1.0, 0.0, w)[None, :, None]
        screen[:] = (np.array([210, 110, 25]) * gx).astype(np.uint8)
        screen[:, w // 2:, 2] += 9  # blue offset in the dark half
        frame = render_room(screen, wall=10, distractors=False, seed=1)
        cfg = Config(brightness=1.0, letterbox=False, saturation=1.0, black_threshold=0.0, dark_tone=dark_tone, **LAYOUT)
        app = Ambilight(cfg, None, StillSource(frame), send=False)
        app.set_corners(SIM_CORNERS)
        app.process(frame, now=100.0)
        return app, app.process(frame, now=100.02)

    def test_off_by_default_and_then_nothing_changes(self):
        self.assertEqual(0.0, Config().dark_tone)
        a, ta = self.make(0.0)
        b, tb = self.make(0.0)
        np.testing.assert_array_equal(ta, tb)

    def test_it_changes_only_the_dark_leds(self):
        _, off = self.make(0.0)
        _, on = self.make(0.7)
        bright = peak(off) > RANGE_AT_ONE + 5
        dark = peak(off) < 40
        self.assertTrue(bright.any() and dark.any(), "setup: the picture needs bright and dark LEDs")
        np.testing.assert_allclose(on[bright], off[bright], atol=1e-6)
        self.assertGreater(np.abs(on[dark] - off[dark]).max(), 0.5)
        np.testing.assert_allclose(luma(on), luma(off), rtol=0.03, atol=0.1)

    def test_the_setting_is_a_user_setting(self):
        self.assertIn("dark_tone", Config().settings_dict())
        self.assertNotIn("dark_tone", Config().calibration_dict())
        cfg = Config()
        cfg.update({"dark_tone": "0.35"})
        self.assertEqual(0.35, cfg.dark_tone)

    def test_changing_another_setting_does_not_reset_the_hue_filter(self):
        app, _ = self.make(0.7)
        before = None if app.dark_tone._u is None else app.dark_tone._u.copy()
        app.update_config({"brightness": 0.5})
        np.testing.assert_array_equal(before, app.dark_tone._u)
        app.update_config({"dark_tone": 0.0})
        self.assertIsNone(app.dark_tone._u)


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
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/camera_enabled" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def test_slider_under_controls_with_twenty_steps(self):
        e = json.loads(self.broker.retained["homeassistant/number/ambicam/dark_tone/config"])
        self.assertEqual("Dunkelton-Stabilisierung", e["name"])
        self.assertEqual((DARK_TONE_MIN, DARK_TONE_MAX, DARK_TONE_STEP, "slider"), (e["min"], e["max"], e["step"], e["mode"]))
        self.assertEqual(20, round((e["max"] - e["min"]) / e["step"]))
        self.assertNotIn("entity_category", e)
        self.assertEqual("0.00", self.broker.retained["ambicam/state/dark_tone"])

    def test_commands_snap_to_steps_clamp_and_echo(self):
        for sent, stored in [("0.5", 0.5), ("0.35", 0.35), ("0.3333", 0.35), ("1", 1.0), ("7", 1.0), ("-3", 0.0),
                             ("0.026", 0.05), ("0.024", 0.0), ("0.6000000000000001", 0.6)]:
            self.broker.inject("ambicam/set/dark_tone", sent)
            self.assertTrue(self.broker.wait_for(lambda b: abs(self.app.cfg.dark_tone - stored) < 1e-9),
                            f"{sent} → {self.app.cfg.dark_tone}, expected {stored}")
            self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/dark_tone") == f"{stored:.2f}"))


class PageTest(unittest.TestCase):
    def test_the_field_is_on_the_page(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('name="dark_tone" type="number" step="0.05" min="0" max="1"', html)
        self.assertIn("Dunkelton-Stabilisierung", html)


if __name__ == "__main__":
    unittest.main()
