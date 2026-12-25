"""The LED model and its correction: fitted to what the wall shows, inverted to the commands that show the right colour."""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam.colorprofile import PATCHES  # noqa: E402
from ambicam.ledcal import (LedCorrection, LedFitError, LedModel, chroma_error, correction_from_model, enc, fit_led_model,  # noqa: E402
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
        self.assertAlmostEqual(TRUE.gamma, model.gamma, delta=0.1)
        np.testing.assert_allclose(model.matrix, TRUE.matrix, rtol=0.05, atol=0.0015)
        self.assertLess(residual, 0.02)

    def test_noise_in_the_measurement_does_not_throw_it_off(self):
        model, _ = fit_led_model(CMD, measure(noise=0.0006), WEIGHTS)
        self.assertAlmostEqual(TRUE.gamma, model.gamma, delta=0.4)
        np.testing.assert_allclose(model.matrix.diagonal(), TRUE.matrix.diagonal(), rtol=0.15)

    def test_a_strip_that_is_linear_gets_a_gamma_of_one(self):
        linear = LedModel(1.0, TRUE.matrix, TRUE.offset)
        model, _ = fit_led_model(CMD, measure(linear), WEIGHTS)
        self.assertAlmostEqual(1.0, model.gamma, delta=0.1)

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
