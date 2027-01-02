"""The LED model and its correction: fitted to what the wall shows, inverted to the commands that show the right colour."""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam.colorprofile import PATCHES  # noqa: E402
from ambicam.ledcal import (EyeAdjust, LedCorrection, LedFitError, LedModel, LocalAdjust, chroma_error, correction_from_model, enc, fit_led_model,  # noqa: E402
                            lin)

CMD = np.array([p.rgb for p in PATCHES], dtype=float)
WEIGHTS = np.array([p.weight for p in PATCHES], dtype=float)
# an LED strip as a wall shows it: a bluish white, colours that mix a little, a curve that is far from linear (units: TV white = 1)
TRUE = LedModel(2.6, np.array([[0.030, 0.006, 0.001],
                               [0.010, 0.050, 0.006],
                               [0.004, 0.012, 0.045]]), np.zeros(3))


def measure(model=TRUE, noise=0.0, seed=3):
    app = model.appearance(CMD)
    if noise:
        app = np.maximum(app + np.random.default_rng(seed).normal(0, noise, app.shape), 0.0)
    return app


class FitTest(unittest.TestCase):
    def test_it_finds_the_curve_and_the_colors_of_the_strip(self):
        model, residual = fit_led_model(CMD, measure(), WEIGHTS)
        np.testing.assert_allclose(model.gamma, TRUE.gamma, atol=0.1)
        np.testing.assert_allclose(model.matrix, TRUE.matrix, rtol=0.05, atol=0.0015)
        self.assertLess(residual, 0.02)

    def test_noise_in_the_measurement_does_not_throw_it_off(self):
        model, _ = fit_led_model(CMD, measure(noise=0.0006), WEIGHTS)
        np.testing.assert_allclose(model.gamma, TRUE.gamma, atol=0.4)
        np.testing.assert_allclose(model.matrix.diagonal(), TRUE.matrix.diagonal(), rtol=0.15)

    def test_a_strip_that_is_linear_gets_a_gamma_of_one(self):
        linear = LedModel(1.0, TRUE.matrix, TRUE.offset)
        model, _ = fit_led_model(CMD, measure(linear), WEIGHTS)
        np.testing.assert_allclose(model.gamma, 1.0, atol=0.1)

    def test_too_little_or_nothing_is_refused_with_a_message(self):
        with self.assertRaises(LedFitError):
            fit_led_model(CMD[:5], measure()[:5])
        with self.assertRaises(LedFitError):
            fit_led_model(CMD, np.zeros_like(CMD))
        with self.assertRaises(LedFitError):
            fit_led_model(CMD, measure()[:, :2])


class CorrectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model, _ = fit_led_model(CMD, measure(), WEIGHTS)
        cls.corr = correction_from_model(cls.model)

    def test_white_comes_out_neutral_where_the_strip_alone_is_bluish(self):
        white = np.array([[255.0, 255.0, 255.0]])
        raw = TRUE.appearance(white)[0]
        self.assertGreater(raw.max() / raw.min(), 1.25)  # the strip's own white is tinted (this is the starting point)
        shown = TRUE.appearance(self.corr.apply(white))[0]
        self.assertLess(shown.max() / shown.min(), 1.03)
        self.assertAlmostEqual(self.corr.scale, float(shown.mean()), delta=0.03 * self.corr.scale)

    def test_the_brightest_neutral_white_uses_the_strongest_channel_fully(self):
        commands = self.corr.apply(np.array([[255.0, 255.0, 255.0]]))[0]
        self.assertAlmostEqual(255.0, float(commands.max()), delta=0.5)
        self.assertLess(float(commands.min()), 250.0)  # the other channels give up some

    def test_what_the_wall_shows_is_what_was_wanted_for_colors_inside_what_the_strip_reaches(self):
        wanted = np.array([[128, 128, 128], [64, 64, 64], [200, 180, 120], [224, 172, 105], [100, 130, 100], [30, 30, 30]], float)
        shown = TRUE.appearance(self.corr.apply(wanted))
        want = self.corr.target(wanted)
        self.assertLess(float(np.abs(enc(shown / self.corr.scale) - enc(want / self.corr.scale)).max()), 14.0)
        self.assertLess(float(chroma_error(shown, want, self.corr.scale).max()), 4.0)

    def test_it_is_much_better_than_sending_the_colors_as_they_are(self):
        wanted = CMD[[GRAY for GRAY in range(2, 13)] + [14, 16, 20, 30, 36]]
        want = self.corr.target(wanted)
        before = chroma_error(TRUE.appearance(wanted), want, self.corr.scale)
        after = chroma_error(TRUE.appearance(self.corr.apply(wanted)), want, self.corr.scale)
        self.assertLess(after.mean(), 0.4 * before.mean())
        self.assertGreater(before.mean(), 8.0)

    def test_black_stays_black_and_the_commands_stay_in_range(self):
        commands = self.corr.apply(np.vstack([np.zeros((1, 3)), CMD]))
        self.assertTrue(np.all(commands[0] == 0.0))
        self.assertTrue(np.all(commands >= 0.0) and np.all(commands <= 255.0))

    def test_more_light_wanted_means_more_light_sent(self):
        grays = np.array([[v, v, v] for v in range(0, 256, 15)], float)
        commands = self.corr.apply(grays)
        self.assertTrue(np.all(np.diff(commands, axis=0) >= -1e-9))

    def test_a_dark_gray_is_not_sent_as_black(self):
        self.assertGreater(float(self.corr.apply(np.array([[24.0, 24.0, 24.0]])).max()), 3.0)

    def test_the_dict_gives_the_same_correction_back(self):
        again = LedCorrection.from_dict(self.corr.to_dict())
        np.testing.assert_allclose(again.apply(CMD), self.corr.apply(CMD), atol=1e-6)
        self.assertAlmostEqual(self.corr.scale, again.scale)

    def test_without_a_stored_scale_it_is_computed(self):
        d = self.corr.to_dict()
        del d["scale"]
        self.assertAlmostEqual(self.corr.scale, LedCorrection.from_dict(d).scale)


class LiftTest(unittest.TestCase):
    """A strip with a flat curve (gamma 1.26, a real one) must not go nearly dark in dark and medium tones."""

    @classmethod
    def setUpClass(cls):
        cls.model = LedModel(1.26, TRUE.matrix, np.zeros(3))
        cls.corr = correction_from_model(cls.model)

    def test_grays_are_sent_as_bright_as_without_the_correction(self):
        for level in (0, 8, 16, 32, 64, 128, 192, 255):
            sent = self.corr.apply(np.array([[level] * 3], dtype=float))
            self.assertAlmostEqual(level, float(sent.max()), delta=0.5)

    def test_the_lift_does_not_change_the_hue_on_the_wall(self):
        wanted = np.array([[32, 32, 32], [64, 64, 64], [90, 64, 50], [50, 64, 80]], dtype=float)
        shown = self.model.appearance(self.corr.apply(wanted))
        self.assertLess(float(chroma_error(shown, self.corr.target(wanted), self.corr.scale).max()), 0.5)

    def test_full_level_is_not_changed_and_a_steep_strip_is_not_made_darker(self):
        full = np.array([[255, 255, 255], [255, 0, 0], [20, 120, 255]], dtype=float)
        np.testing.assert_allclose(self.corr.lift(full), 1.0)
        steep = correction_from_model(LedModel(2.6, TRUE.matrix, np.zeros(3)))
        np.testing.assert_allclose(steep.lift(CMD), 1.0)


class DeadZoneTest(unittest.TestCase):
    STRIP = LedModel(np.array([1.3, 1.6, 1.4]), TRUE.matrix, np.zeros(3), np.array([0.0, 12.0, 6.0]))

    def test_every_channel_gets_its_own_curve_and_dead_zone(self):
        model, _ = fit_led_model(CMD, measure(self.STRIP), WEIGHTS)
        np.testing.assert_allclose(model.gamma, self.STRIP.gamma, atol=0.1)
        np.testing.assert_allclose(model.dead, self.STRIP.dead, atol=5.0)  # a small one and the gamma stand in for each other

    def test_noise_does_not_invent_a_dead_zone(self):
        plain = LedModel(self.STRIP.gamma, TRUE.matrix, np.zeros(3))
        model, _ = fit_led_model(CMD, measure(plain, noise=0.00005), WEIGHTS)
        self.assertLess(float(model.dead.max()), 3.0)

    def test_small_shares_of_a_colour_are_sent_above_the_dead_zone(self):
        corr = correction_from_model(self.STRIP)
        wanted = np.array([[120.0, 100.0, 70.0], [60.0, 50.0, 35.0]])
        shown = self.STRIP.appearance(corr.apply(wanted))
        self.assertLess(float(chroma_error(shown, corr.target(wanted), corr.scale).max()), 1.0)

    def test_fading_to_black_has_no_jump(self):
        corr = correction_from_model(self.STRIP)
        fade = corr.apply(np.linspace(0, 40, 400)[:, None] * np.array([[1.0, 0.9, 0.7]]))
        self.assertLess(float(np.abs(np.diff(fade, axis=0)).max()), 2.0)
        self.assertEqual(0.0, float(fade[0].max()))

    def test_no_led_takes_light_away_even_if_one_gets_weaker_under_load(self):
        x = CMD / 255.0
        app = measure(self.STRIP)
        app[:, 2] *= 1.0 - 0.35 * (x[:, 0] + x[:, 1])
        model, _ = fit_led_model(CMD, app, WEIGHTS)
        self.assertGreaterEqual(float(model.matrix.min()), 0.0)

    def test_an_older_correction_with_one_gamma_still_works(self):
        d = {**correction_from_model(LedModel(1.26, TRUE.matrix, np.zeros(3))).to_dict(), "gamma": 1.26}
        del d["dead"]
        corr = LedCorrection.from_dict(d)
        self.assertAlmostEqual(64.0, float(corr.apply(np.array([[64.0] * 3])).max()), delta=0.5)


class LocalAdjustTest(unittest.TestCase):
    def setUp(self):
        self.adjust = LocalAdjust([[230, 180, 40], [255, 255, 255]], [[0.0, -0.2, 0.5], [0.0, 0.0, 0.0]])

    def test_it_changes_the_compared_colour_and_leaves_far_ones_alone(self):
        gold, blue, white = self.adjust.apply([[230, 180, 40], [20, 40, 220], [255, 255, 255]])
        self.assertAlmostEqual(230.0, gold[0], delta=0.01)
        self.assertLess(gold[1], 175)
        self.assertGreater(gold[2], 46)
        np.testing.assert_allclose(blue, [20, 40, 220], atol=0.5)
        np.testing.assert_allclose(white, 255, atol=0.5)

    def test_it_costs_no_brightness(self):
        m = LedModel(1.3, TRUE.matrix, np.zeros(3))
        plain, tuned = LedCorrection(m.gamma, m.matrix, m.offset), LedCorrection(m.gamma, m.matrix, m.offset, adjust=self.adjust)
        np.testing.assert_allclose(tuned.apply(CMD).max(axis=1), plain.apply(CMD).max(axis=1), atol=0.01)

    def test_black_stays_black(self):
        np.testing.assert_array_equal(self.adjust.apply([[0, 0, 0]]), [[0, 0, 0]])

    def test_it_is_stored_with_the_correction(self):
        m = LedModel(1.3, TRUE.matrix, np.zeros(3))
        corr = LedCorrection(m.gamma, m.matrix, m.offset, adjust=self.adjust)
        again = LedCorrection.from_dict(corr.to_dict())
        np.testing.assert_allclose(again.apply(CMD), corr.apply(CMD), atol=0.05)
        for broken in ({"points": [[1, 2]], "logs": [[0, 0]]}, {"points": []}, {"points": [[1, 2, 3]], "logs": [[0, 0, float("nan")]]}):
            with self.assertRaises(LedFitError):
                LedCorrection.from_dict({**corr.to_dict(), "adjust": broken})


class EyeAdjustTest(unittest.TestCase):
    GOLD, WHITE, CANDLE, SKIN = [230, 180, 40], [255, 255, 255], [255, 200, 110], [224, 172, 105]

    def corr(self, shifts, points=None):
        plain = LedCorrection(np.array([1.0, 1.0, 1.16]), TRUE.matrix, np.zeros(3), dead=[0, 13, 4])
        return plain, plain.with_eye(EyeAdjust(points or [self.GOLD, self.WHITE], shifts))

    def test_more_green_at_gold_and_nothing_at_white_or_blue(self):
        plain, tuned = self.corr([[0.5, 0.0], [0.0, 0.0]])
        c = np.array([self.GOLD, self.WHITE, [20, 40, 220], [0, 0, 0]], float)
        a, b = plain.apply(c), tuned.apply(c)
        self.assertGreater(b[0, 1] / b[0, 0], 1.3 * a[0, 1] / a[0, 0])
        np.testing.assert_allclose(b[1:], a[1:], atol=1.0)
        np.testing.assert_allclose(b.max(axis=1), a.max(axis=1), atol=0.01)  # as bright as before

    def test_blue_can_be_switched_on_where_the_correction_has_it_off(self):
        plain, tuned = self.corr([[0.0, 0.5], [0.0, 0.0]], [[255, 215, 0], self.WHITE])
        yellow = np.array([[255.0, 215.0, 0.0]])
        self.assertEqual(0.0, float(plain.apply(yellow)[0, 2]))
        self.assertGreater(float(tuned.apply(yellow)[0, 2]), 30.0)

    def test_a_dark_gold_is_shifted_like_a_bright_one(self):
        eye = EyeAdjust([self.GOLD, self.WHITE], [[0.5, 0.1], [0.0, 0.0]])
        np.testing.assert_allclose(eye.shift_at(np.array([self.GOLD], float) / 4), eye.shift_at(np.array([self.GOLD], float)), atol=1e-6)

    def test_every_tuned_colour_gets_its_own_value_even_next_to_another(self):
        eye = EyeAdjust([self.CANDLE, self.SKIN, self.GOLD], [[0.4, 0.0], [0.2, 0.1], [0.6, 0.0]])
        np.testing.assert_allclose(eye.shift_at(eye.points), eye.shifts, atol=0.04)
        self.assertEqual((0.2, 0.1), eye.value_at(self.SKIN))
        self.assertEqual((0.0, 0.0), eye.value_at([20, 40, 220]))

    def test_it_changes_smoothly_between_the_colours(self):
        eye = EyeAdjust([self.GOLD, self.CANDLE, self.WHITE], [[0.6, 0.0], [0.3, 0.1], [0.0, -0.2]])
        t = np.linspace(0, 1, 300)[:, None]
        for a, b in ((self.GOLD, self.CANDLE), (self.CANDLE, self.WHITE), (self.GOLD, [20, 40, 220])):
            way = eye.shift_at(np.array(a, float) * (1 - t) + np.array(b, float) * t)
            self.assertLess(float(np.abs(np.diff(way, axis=0)).max()), 0.03)

    def test_it_is_stored_and_broken_values_are_refused(self):
        _, tuned = self.corr([[0.5, 0.0], [0.0, -0.3]])
        np.testing.assert_allclose(LedCorrection.from_dict(tuned.to_dict()).apply(CMD), tuned.apply(CMD), atol=0.1)
        for broken in ({"points": [[1, 2, 3]], "shifts": [[0]]}, {"points": []}, {"points": [[1, 2, 3]], "shifts": [[0, float("nan")]]}):
            with self.assertRaises(LedFitError):
                LedCorrection.from_dict({**tuned.to_dict(), "eye": broken})


class ValidationTest(unittest.TestCase):
    def good(self):
        return dict(gamma=2.5, matrix=TRUE.matrix.tolist(), offset=[0, 0, 0])

    def test_broken_corrections_are_refused(self):
        for change in ({"gamma": 0.5}, {"gamma": 9.0}, {"gamma": float("nan")}, {"matrix": [[1, 0, 0]]},
                       {"matrix": [[0, 0, 0], [0, 0, 0], [0, 0, 0]]}, {"offset": [0, 0]}, {"scale": -1.0},
                       {"matrix": [[1, 0, 0], [0, 1, 0], [0, 0, float("inf")]]}):
            with self.assertRaises(LedFitError, msg=str(change)):
                LedCorrection.from_dict({**self.good(), **change})
        with self.assertRaises(LedFitError):
            LedCorrection.from_dict({"gamma": 2.5})

    def test_strips_whose_colors_cannot_make_a_neutral_white_are_refused(self):
        # a "red" that would have to shine negatively to cancel the green cast
        bad = [[1.0, 0.0, 0.0], [5.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        with self.assertRaises(LedFitError):
            LedCorrection(2.5, bad, [0, 0, 0])


class ErrorMeasureTest(unittest.TestCase):
    def test_equal_is_zero_and_a_tint_counts_but_brightness_does_not(self):
        t = np.array([[0.01, 0.01, 0.01]])
        self.assertAlmostEqual(0.0, float(chroma_error(t, t, 0.02)[0]), places=6)
        self.assertAlmostEqual(0.0, float(chroma_error(t * 0.5, t, 0.02)[0]), delta=1.0)  # half as bright, same color
        self.assertGreater(float(chroma_error(np.array([[0.006, 0.01, 0.014]]), t, 0.02)[0]), 8.0)  # a bluish one

    def test_two_blacks_are_equal(self):
        self.assertEqual(0.0, float(chroma_error(np.array([[0.0, 0.0, 1e-9]]), np.array([[1e-9, 0.0, 0.0]]), 0.02)[0]))

    def test_lin_and_enc_are_inverses(self):
        np.testing.assert_allclose(enc(lin(np.array([0.0, 12.0, 128.0, 255.0]))), [0.0, 12.0, 128.0, 255.0], atol=1e-6)


if __name__ == "__main__":
    unittest.main()
