"""The white balance solver on simulated cameras of many kinds: no wait, no screen, just the arithmetic."""

import itertools
import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam.whitebalance import balance_gains  # noqa: E402

TOL = 0.02
CCM_MIXED = np.array([[1.6, -0.4, -0.2], [-0.3, 1.5, -0.2], [-0.1, -0.5, 1.6]])  # rows sum to 1: neutral stays neutral


def camera(sens=(0.45, 1.0, 0.70), gamma=2.2, ccm=None, pedestal=(0.0, 0.0, 0.0), green_out=120.0, noise=0.0, seed=0,
           counter=None):
    """A camera looking at a white screen. Red and blue gains act on the sensor channels, then a color matrix mixes them, then
    the tone curve (gamma) and a black pedestal; 8 bit; clipped at 255. `green_out`: where the green channel stands (0..255)."""
    ccm = np.eye(3) if ccm is None else np.asarray(ccm, float)
    sens = np.asarray(sens, float)
    level = (green_out / 255.0) ** gamma / (sens[1] * float(ccm[1] @ np.ones(3)))
    rng = np.random.default_rng(seed)

    def measure(gains):
        if counter is not None:
            counter.append(list(gains))
        lin = ccm @ (sens * np.array([gains[0], 1.0, gains[1]]) * level * np.ones(3))
        out = 255.0 * np.clip(lin, 0.0, 1.0) ** (1.0 / gamma) + np.asarray(pedestal, float)
        if noise:
            out = out + rng.normal(0.0, noise, 3)
        return np.clip(out, 0.0, 255.0)
    return measure


def neutral(rgb, tol=TOL):
    r, g, b = rgb
    return abs(r / g - 1) < tol and abs(b / g - 1) < tol


class ConvergenceTest(unittest.TestCase):
    def check(self, measure, start, **kw):
        res = balance_gains(measure, list(start), tolerance=TOL, **kw)
        final = measure(res.gains)
        return res, final

    def test_it_converges_whatever_the_tone_curve(self):
        for gamma, start in itertools.product((1.0, 1.4, 1.8, 2.2, 2.6, 3.2), ((1.5, 2.8), (4.0, 0.5), (0.6, 6.0), (2.2, 1.4))):
            res, final = self.check(camera(gamma=gamma), start)
            self.assertTrue(res.converged, (gamma, start, res.history))
            self.assertTrue(neutral(final), (gamma, start, final))
            self.assertLessEqual(res.measurements, 12)

    def test_it_converges_with_the_channels_mixed_by_a_color_matrix(self):
        for gamma, start in itertools.product((1.0, 2.2, 3.0), ((1.5, 2.8), (3.0, 0.8))):
            res, final = self.check(camera(gamma=gamma, ccm=CCM_MIXED), start)
            self.assertTrue(res.converged, (gamma, start, res.history))
            self.assertTrue(neutral(final), (gamma, start, final))

    def test_a_strong_coupling_where_the_simple_per_channel_rule_would_fail(self):
        ccm = np.array([[1.0, 0.0, 0.0], [-0.9, 2.2, -0.3], [0.0, -1.0, 2.0]])  # green and blue depend heavily on the others
        res, final = self.check(camera(ccm=ccm, green_out=100.0), (1.5, 2.8))
        self.assertTrue(res.converged, res.history)
        self.assertTrue(neutral(final), final)

    def test_with_a_black_pedestal_in_some_channels(self):
        res, final = self.check(camera(pedestal=(5.0, 0.0, 9.0)), (1.5, 2.8))
        self.assertTrue(res.converged, res.history)
        self.assertTrue(neutral(final), final)

    def test_with_measurement_noise(self):
        for seed in range(8):
            measure = camera(noise=0.6, seed=seed)
            res, _ = self.check(measure, (1.5, 2.8))
            # the noise (0.5 %) is far below the tolerance: it converges, and what it found is neutral within a little more
            self.assertTrue(res.converged, (seed, res.history))
            self.assertTrue(neutral(camera()(res.gains), 0.04), (seed, res.gains))

    def test_the_users_real_white_at_the_end_of_his_calibration(self):
        """Raw white of 124 / 111 / 181 at the gains 2.225 / 2.281 (read from his profile): blue far too strong. His real camera
        turned out to react almost linearly to its gains (a gain 16 % higher made blue/green 17 % higher, i.e. a slope of 1, not
        the 0.45 of a gamma of 2.2 that the old fixed-step rule assumed: it overshot and never got there). The real run found 2.18 /
        1.50 in five measurements; a linear model of his camera has its neutral point at 1.99 / 1.40."""
        gamma, gains = 1.0, (2.225, 2.281)
        out = np.array([124.4, 111.2, 181.1])
        lin = (out / 255.0) ** gamma
        sens = (lin[0] / gains[0], lin[1], lin[2] / gains[1])
        measure = camera(sens=sens, gamma=gamma, green_out=111.2)
        np.testing.assert_allclose(measure(list(gains)), out, atol=0.5)  # the model reproduces what he has
        res, final = self.check(measure, gains)
        self.assertTrue(res.converged, res.history)
        self.assertTrue(neutral(final), final)
        self.assertAlmostEqual(1.99, res.gains[0], delta=0.1)
        self.assertAlmostEqual(1.40, res.gains[1], delta=0.1)
        self.assertLessEqual(res.measurements, 7)

    def test_the_old_fixed_step_rule_would_not_have_converged_on_a_camera_like_his(self):
        """Why the solver measures instead of assuming: the old rule (gain *= ratio ** 1.9, per channel) on a linear camera."""
        measure = camera(sens=(0.45, 1.0, 0.7), gamma=1.0, green_out=111.0)
        gains = [2.225, 2.281]
        worst = []
        for _ in range(6):
            r, g, b = measure(gains)
            worst.append(max(abs(math.log(r / g)), abs(math.log(b / g))))
            gains = [gains[0] * (g / r) ** 1.9, gains[1] * (g / b) ** 1.9]
        self.assertGreater(min(worst[3:]), 0.02, f"it should still be off after six rounds: {worst}")
        res = balance_gains(measure, [2.225, 2.281], tolerance=TOL)
        self.assertTrue(res.converged)

    def test_it_needs_few_measurements_for_a_well_behaved_camera(self):
        counter = []
        res = balance_gains(camera(counter=counter), [1.5, 2.8], tolerance=TOL)
        self.assertTrue(res.converged)
        self.assertLessEqual(len(counter), 6, counter)
        self.assertEqual(len(counter), res.measurements)
        self.assertEqual(len(res.history), res.measurements)

    def test_already_neutral_is_one_measurement(self):
        counter = []
        res = balance_gains(camera(counter=counter), [1 / 0.45, 1 / 0.70], tolerance=TOL)
        self.assertTrue(res.converged)
        self.assertEqual(1, len(counter))
        self.assertEqual(1, res.measurements)


class LimitsAndBadCamerasTest(unittest.TestCase):
    def test_a_target_beyond_the_gain_limit_stops_at_the_limit_and_says_so(self):
        measure = camera(sens=(0.05, 1.0, 0.7))   # red would need a gain of 20
        res = balance_gains(measure, [1.5, 2.8], tolerance=TOL, max_gain=8.0)
        self.assertFalse(res.converged)
        self.assertEqual(8.0, res.gains[0])
        self.assertTrue(all(0.3 <= g <= 8.0 for g in res.gains))
        self.assertLess(res.ratios[0], 1.0, "red is still too weak")

    def test_the_gains_never_leave_the_limits_at_any_measurement(self):
        counter = []
        balance_gains(camera(sens=(0.02, 1.0, 3.0), counter=counter), [1.0, 1.0], tolerance=TOL, min_gain=0.3, max_gain=8.0)
        for g in counter:
            self.assertTrue(0.3 - 1e-9 <= g[0] <= 8.0 + 1e-9 and 0.3 - 1e-9 <= g[1] <= 8.0 + 1e-9, g)

    def test_what_it_returns_is_never_worse_than_the_start(self):
        rng = np.random.default_rng(11)
        for _ in range(60):
            sens = (rng.uniform(0.15, 1.5), 1.0, rng.uniform(0.15, 1.5))
            gamma = rng.uniform(1.0, 3.2)
            measure = camera(sens=sens, gamma=gamma, noise=0.8, seed=int(rng.integers(1000)), ccm=CCM_MIXED if rng.random() < 0.5 else None)
            start = [float(rng.uniform(0.5, 5.0)), float(rng.uniform(0.5, 5.0))]
            first = np.maximum(measure(start), 1e-3)  # an output of 0 would be log(0)
            e0 = max(abs(math.log(first[0] / first[1])), abs(math.log(first[2] / first[1])))
            res = balance_gains(measure, start, tolerance=TOL)
            e1 = max(abs(math.log(max(res.ratios[0], 1e-3))), abs(math.log(max(res.ratios[1], 1e-3))))
            self.assertLessEqual(e1, e0 + 0.03, (sens, gamma, start, res.history))   # 0.03: the noise of two measurements

    def test_a_camera_that_ignores_the_gains_does_not_crash_and_does_not_get_worse(self):
        def deaf(gains):
            return np.array([80.0, 110.0, 150.0])
        res = balance_gains(deaf, [2.0, 2.0], tolerance=TOL)
        self.assertFalse(res.converged)
        self.assertLessEqual(res.measurements, 12)
        self.assertTrue(all(0.3 <= g <= 8.0 for g in res.gains))

    def test_the_start_at_the_upper_limit_probes_downwards(self):
        res = balance_gains(camera(sens=(0.15, 1.0, 0.2)), [8.0, 8.0], tolerance=TOL, max_gain=8.0)
        self.assertTrue(all(g <= 8.0 for g in res.gains))
        self.assertTrue(res.converged or res.gains[0] == 8.0 or res.gains[1] == 8.0)

    def test_a_clipped_channel_does_not_fool_it(self):
        """Green is near the top: a big step in blue would clip it. The step is halved, and the clipped look is not taken as better."""
        measure = camera(sens=(0.6, 1.0, 0.5), green_out=205.0)
        res = balance_gains(measure, [1.0, 1.0], tolerance=TOL)
        final = measure(res.gains)
        self.assertTrue(final.max() < 250.0, final)
        self.assertTrue(neutral(final) or not res.converged, (res.converged, final, res.history))
        self.assertTrue(res.converged, res.history)

    def test_a_probe_that_shows_nothing_falls_back_to_the_simple_slope(self):
        """Blue is clipped at the start and at the test step: its column of the Jacobian is unknown, the simple one is used."""
        calls = []

        def measure(gains):
            calls.append(gains)
            # blue stuck at 255 above a gain of 2.0 (clipped), otherwise a normal camera
            rgb = camera()(gains)
            if gains[1] > 2.0:
                rgb[2] = 255.0
            return rgb
        res = balance_gains(measure, [1.5, 2.8], tolerance=TOL)
        self.assertTrue(res.converged, res.history)
        self.assertTrue(neutral(camera()(res.gains)))


class ResultTest(unittest.TestCase):
    def test_the_history_tells_every_measurement(self):
        res = balance_gains(camera(), [1.5, 2.8], tolerance=TOL)
        self.assertEqual(res.measurements, len(res.history))
        for row in res.history:
            self.assertEqual(4, len(row))
        self.assertEqual([1.5, 2.8], res.history[0][:2])  # the start is the first measurement
        self.assertEqual(2, len(res.gains))
        self.assertEqual(2, len(res.ratios))

    def test_the_ratios_are_those_of_the_returned_gains(self):
        measure = camera(gamma=1.7, ccm=CCM_MIXED)
        res = balance_gains(measure, [1.5, 2.8], tolerance=TOL)
        r, g, b = measure(res.gains)
        self.assertAlmostEqual(r / g, res.ratios[0], delta=0.01)
        self.assertAlmostEqual(b / g, res.ratios[1], delta=0.01)

    def test_the_limit_of_measurements_is_kept(self):
        counter = []
        balance_gains(camera(sens=(0.02, 1.0, 3.0), counter=counter), [1.0, 1.0], tolerance=TOL, max_measurements=4)
        self.assertLessEqual(len(counter), 4)


if __name__ == "__main__":
    unittest.main()
