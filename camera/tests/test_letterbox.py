"""Film-bar detection must not jump on subtitles, flashes, dark scenes or scene changes."""

import os
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam.config import Config  # noqa: E402
from ambicam.letterbox import LetterboxDetector  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SimulatedRoom  # noqa: E402

W, H = 192, 108
FPS = 20
BAR = 14  # a 21:9 film in the rectified 16:9 picture
FULL = (0, 0, W, H)
BARS = (0, BAR, W, H - BAR)


class OldDetector:
    """The detector as it was before: row brightness by the brightest pixel, 20 frames in a row decide, asymmetry = no bars."""

    def __init__(self, threshold=24.0, max_fraction=0.3, confirm_frames=20):
        self.threshold, self.max_fraction, self.confirm_frames = threshold, max_fraction, confirm_frames
        self._current, self._pending, self._count = (0, 0), None, 0

    @staticmethod
    def _bars(profile, threshold):
        bright = np.nonzero(profile >= threshold)[0]
        return (-1, -1) if len(bright) == 0 else (int(bright[0]), int(len(profile) - 1 - bright[-1]))

    def _symmetric(self, a, b, length):
        if a < 0:
            return -1
        tol = max(2, int(0.04 * length))
        bar = min(a, b)
        if abs(a - b) > tol or bar < max(2, int(0.04 * length)) or bar > self.max_fraction * length:
            return 0
        return bar

    def update(self, img, now=None):
        h, w = img.shape[:2]
        luma = cv2.GaussianBlur(img.max(axis=2).astype(np.float32), (3, 3), 0)
        top, bottom = self._bars(luma.max(axis=1), self.threshold)
        left, right = self._bars(luma.max(axis=0), self.threshold)
        if top < 0:
            return self.rect(w, h)
        cand = (self._symmetric(top, bottom, h), self._symmetric(left, right, w))
        if self._pending is not None and abs(cand[0] - self._pending[0]) <= 1 and abs(cand[1] - self._pending[1]) <= 1:
            self._count += 1
        else:
            self._pending, self._count = cand, 1
        if self._count >= self.confirm_frames:
            self._current = self._pending
        return self.rect(w, h)

    def rect(self, w, h):
        v, hz = self._current
        return hz, v, w - hz, h - v


class Scene:
    """Builds rectified, black-level corrected frames (what the detector sees) with camera noise."""

    def __init__(self, seed=1):
        self.rng = np.random.default_rng(seed)

    def _noise(self, shape, scale):
        return np.abs(self.rng.normal(0, scale, shape))

    def picture(self, rows=(0, H), cols=(0, W), level=120.0, texture=30.0):
        img = np.zeros((H, W, 3), np.float32) + self._noise((H, W, 3), 1.5)  # black: close to 0 after the black level
        r0, r1 = rows
        c0, c1 = cols
        img[r0:r1, c0:c1] = level + self.rng.normal(0, texture, (r1 - r0, c1 - c0, 3))
        return np.clip(img, 0, 255).astype(np.uint8)

    def film(self, bar=BAR, **kw):
        return self.picture(rows=(bar, H - bar), **kw)

    def pillarbox(self, bar=24, **kw):
        return self.picture(cols=(bar, W - bar), **kw)

    def full(self, **kw):
        return self.picture(**kw)

    def with_subtitle(self, frame, rows=(97, 104), cols=(55, 140), density=0.3):
        out = frame.copy()
        mask = self.rng.random((rows[1] - rows[0], cols[1] - cols[0])) < density
        out[rows[0]:rows[1], cols[0]:cols[1]][mask] = 235
        return out

    def flash(self):
        return np.full((H, W, 3), 235, np.uint8)

    def black(self):
        return np.zeros((H, W, 3), np.uint8)

    def dark_with_object(self, bar=BAR):
        """A night scene inside the film picture: nearly black everywhere but a bright object in the middle."""
        img = self.film(bar=bar, level=17.0, texture=4.0)
        img[26:82, 40:150] = 150
        return img


def feed(det, frames, start=0.0):
    """Feed (frame) at FPS; returns (rects per frame, end time)."""
    rects, t = [], start
    for f in frames:
        rects.append(det.update(f, now=t))
        t += 1.0 / FPS
    return rects, t


def changes(rects):
    return sum(1 for a, b in zip(rects, rects[1:]) if a != b)


def established(scene, seconds=8.0, **kw):
    det = LetterboxDetector(**kw)
    rects, t = feed(det, [scene.film() for _ in range(int(seconds * FPS))])
    return det, rects, t


class SetAndRemoveTest(unittest.TestCase):
    def test_bars_are_set_after_a_few_seconds_not_at_once(self):
        scene = Scene()
        det = LetterboxDetector()
        rects, _ = feed(det, [scene.film() for _ in range(10 * FPS)])
        self.assertEqual(FULL, rects[int(0.5 * FPS)])  # not on the first frames
        final = rects[-1]
        self.assertEqual((0, W), (final[0], final[2]))
        self.assertAlmostEqual(BAR, final[1], delta=2)
        first_change = next(i for i, r in enumerate(rects) if r != FULL)
        self.assertGreater(first_change / FPS, 1.5)
        self.assertLess(first_change / FPS, 6.0)

    def test_bars_are_removed_when_the_whole_picture_is_back(self):
        scene = Scene()
        det, rects, t = established(scene)
        self.assertNotEqual(FULL, rects[-1])
        rects, _ = feed(det, [scene.full() for _ in range(10 * FPS)], t)
        self.assertEqual(FULL, rects[-1])
        self.assertEqual(rects[int(0.5 * FPS)], rects[0])  # and not at once

    def test_pillarbox_is_found_too(self):
        scene = Scene()
        det = LetterboxDetector()
        rects, _ = feed(det, [scene.pillarbox() for _ in range(12 * FPS)])
        x0, y0, x1, y1 = rects[-1]
        self.assertEqual((0, H), (y0, y1))
        self.assertAlmostEqual(24, x0, delta=2)
        self.assertAlmostEqual(W - 24, x1, delta=2)

    def test_a_smaller_bar_follows_a_change_of_film_format(self):
        scene = Scene()
        det, rects, t = established(scene)
        rects, _ = feed(det, [scene.film(bar=6) for _ in range(10 * FPS)], t)
        self.assertAlmostEqual(6, rects[-1][1], delta=2)

    def test_a_larger_bar_follows_a_change_of_film_format(self):
        scene = Scene()
        det = LetterboxDetector()
        feed(det, [scene.film(bar=6) for _ in range(8 * FPS)])
        rects, _ = feed(det, [scene.film(bar=14) for _ in range(10 * FPS)], 8.0)
        self.assertAlmostEqual(14, rects[-1][1], delta=2)


class OneAxisTest(unittest.TestCase):
    """Bars are at the top/bottom or at the sides, never both; the sides are unlikely and need three times the evidence."""

    @staticmethod
    def first_change(rects):
        return next(i for i, r in enumerate(rects) if r != rects[0]) / FPS

    def assert_never_both(self, rects):
        for x0, y0, _, _ in rects:
            self.assertFalse(x0 and y0, (x0, y0))

    def test_side_bars_take_three_times_as_long(self):
        scene = Scene()
        film, _ = feed(LetterboxDetector(), [scene.film() for _ in range(12 * FPS)])
        sides, _ = feed(LetterboxDetector(), [scene.pillarbox() for _ in range(12 * FPS)])
        self.assertAlmostEqual(3.0, self.first_change(sides) / self.first_change(film), delta=0.2)

    def test_black_on_all_four_sides_gives_only_top_and_bottom(self):
        scene = Scene()
        rects, _ = feed(LetterboxDetector(), [scene.picture(rows=(BAR, H - BAR), cols=(24, W - 24)) for _ in range(20 * FPS)])
        self.assert_never_both(rects)
        self.assertEqual((0, W), (rects[-1][0], rects[-1][2]))
        self.assertAlmostEqual(BAR, rects[-1][1], delta=2)

    def test_short_side_bars_are_ignored(self):
        scene = Scene()
        frames = [scene.pillarbox() for _ in range(5 * FPS)] + [scene.full() for _ in range(5 * FPS)]
        rects, _ = feed(LetterboxDetector(), frames)
        self.assertEqual({FULL}, set(rects))

    def test_side_bars_are_removed_as_fast_as_the_others(self):
        scene = Scene()
        det = LetterboxDetector()
        rects, t = feed(det, [scene.pillarbox() for _ in range(12 * FPS)])
        self.assertGreater(rects[-1][0], 0)
        rects, _ = feed(det, [scene.full() for _ in range(6 * FPS)], t)
        self.assertEqual(FULL, rects[-1])
        self.assertLess(self.first_change(rects), 3.5)

    def test_from_film_to_side_bars_first_drops_the_old_bars(self):
        scene = Scene()
        det, _, t = established(scene)
        rects, _ = feed(det, [scene.pillarbox() for _ in range(15 * FPS)], t)
        self.assert_never_both(rects)
        self.assertLess(self.first_change(rects), 3.5)  # the top/bottom bars do not wait for the sides
        self.assertIn(FULL, rects)
        self.assertAlmostEqual(24, rects[-1][0], delta=2)

    def test_top_and_bottom_replace_side_bars_at_normal_speed(self):
        scene = Scene()
        det = LetterboxDetector()
        _, t = feed(det, [scene.pillarbox() for _ in range(12 * FPS)])
        rects, _ = feed(det, [scene.film() for _ in range(6 * FPS)], t)
        self.assert_never_both(rects)
        self.assertLess(self.first_change(rects), 3.5)
        self.assertEqual(0, rects[-1][0])
        self.assertAlmostEqual(BAR, rects[-1][1], delta=2)


class WidestFormatTest(unittest.TestCase):
    """Nothing is wider than 21:9 (2.40:1): 14 of the 108 rows at the top and bottom."""

    def test_wider_bands_give_bars_of_21_to_9(self):
        for bar in (17, 20, 28):
            rects, _ = feed(LetterboxDetector(), [Scene().film(bar=bar) for _ in range(6 * FPS)])
            self.assertEqual((0, 14, W, H - 14), rects[-1], bar)

    def test_a_dark_scene_in_a_film_does_not_widen_the_bars(self):
        scene = Scene()
        det, _, t = established(scene)
        rects, _ = feed(det, [scene.film(bar=24) for _ in range(10 * FPS)], t)
        self.assertEqual(1, len(set(rects)), set(rects))

    def test_narrower_formats_keep_their_own_size(self):
        rects, _ = feed(LetterboxDetector(), [Scene().film(bar=8) for _ in range(6 * FPS)])
        self.assertAlmostEqual(8, rects[-1][1], delta=1)

    def test_it_follows_the_size_of_the_picture(self):
        img = np.zeros((216, 384, 3), np.uint8)
        img[50:-50] = 120
        rects, _ = feed(LetterboxDetector(), [img] * (6 * FPS))
        self.assertEqual((0, 28, 384, 188), rects[-1])


class StabilityTest(unittest.TestCase):
    """The reason this was rewritten: the bottom went light and dark again during a film."""

    def sequence(self, scene):
        """30 seconds of film with bars: subtitles on and off, a flash, a black frame run, a night scene."""
        frames = []
        for second in range(30):
            for i in range(FPS):
                f = scene.film()
                if second in (2, 3, 4, 5, 9, 10, 11, 12, 13, 17, 18, 19, 20, 24, 25, 26, 27):
                    f = scene.with_subtitle(f)  # 4-second subtitles
                if second == 7 and i < 4:
                    f = scene.flash()
                if second in (14, 15):
                    f = scene.black()
                if second in (21, 22, 23):
                    f = scene.dark_with_object()
                frames.append(f)
        return frames

    def test_new_detector_never_jumps(self):
        scene = Scene()
        det, _, t = established(scene, seconds=8.0)
        rects, _ = feed(det, self.sequence(scene), t)
        self.assertEqual(1, len(set(rects)), set(rects))
        self.assertAlmostEqual(BAR, rects[0][1], delta=2)

    def test_the_old_detector_did_jump_on_the_same_film(self):
        scene = Scene()
        old = OldDetector()
        feed(old, [scene.film() for _ in range(8 * FPS)])
        rects, _ = feed(old, self.sequence(scene), 8.0)
        self.assertGreaterEqual(changes(rects), 4, "the comparison only means something if the old one flickers here")

    def test_subtitle_alone_never_changes_the_bars(self):
        scene = Scene()
        det, _, t = established(scene)
        rects, _ = feed(det, [scene.with_subtitle(scene.film()) for _ in range(20 * FPS)], t)
        self.assertEqual(1, len(set(rects)))

    def test_one_hot_pixel_after_another_in_the_bars_is_ignored(self):
        scene = Scene()
        det = LetterboxDetector()
        frames = []
        for _ in range(10 * FPS):
            f = scene.film()
            ys, xs = scene.rng.integers(0, BAR - 1, 6), scene.rng.integers(0, W, 6)
            f[ys, xs] = 255
            ys = scene.rng.integers(H - BAR + 1, H, 6)
            f[ys, xs] = 255
            frames.append(f)
        rects, _ = feed(det, frames)
        self.assertAlmostEqual(BAR, rects[-1][1], delta=2)

    def test_a_dark_scene_with_a_bright_object_does_not_become_bars(self):
        scene = Scene()
        det, _, t = established(scene)
        rects, _ = feed(det, [scene.dark_with_object() for _ in range(12 * FPS)], t)
        self.assertEqual(1, len(set(rects)))

    def test_a_dark_scene_with_a_bright_object_is_not_taken_for_bars_without_any_before(self):
        scene = Scene()
        det = LetterboxDetector()
        rects, _ = feed(det, [scene.dark_with_object(bar=0) for _ in range(12 * FPS)])
        self.assertEqual({FULL}, set(rects))

    def test_dark_content_on_one_side_does_not_remove_bars_or_set_them(self):
        scene = Scene()
        frames = []
        for _ in range(8 * FPS):
            f = scene.film()
            f[:50] = scene.picture(level=10.0, texture=2.0)[:50]  # only the upper half of the picture is dark
            frames.append(f)
        det = LetterboxDetector()
        rects, _ = feed(det, frames)
        self.assertEqual({FULL}, set(rects))  # asymmetric: no bars are made up

    def test_a_black_frame_run_keeps_the_layout(self):
        scene = Scene()
        det, _, t = established(scene)
        rects, _ = feed(det, [scene.black() for _ in range(10 * FPS)], t)
        self.assertEqual(1, len(set(rects)))

    def test_a_full_picture_cut_shorter_than_half_the_window_does_not_remove_the_bars(self):
        scene = Scene()
        det, _, t = established(scene)
        frames = []
        for block in range(8):  # film 5 s, a full-screen insert of 1.4 s (less than half the window), ...
            frames += [scene.film() for _ in range(5 * FPS)] + [scene.full() for _ in range(int(1.4 * FPS))]
        rects, _ = feed(det, frames, t)
        self.assertEqual(0, changes(rects))

    def test_long_alternation_between_film_and_full_picture_changes_once_per_switch(self):
        scene = Scene()
        det, _, t = established(scene)
        frames = []
        for block in range(3):  # 20 s advertisement, 20 s film, ...
            frames += [scene.full() for _ in range(20 * FPS)] + [scene.film() for _ in range(20 * FPS)]
        rects, _ = feed(det, frames, t)
        self.assertEqual(6, changes(rects), changes(rects))


class MechanicsTest(unittest.TestCase):
    def test_a_change_of_less_than_two_rows_is_ignored(self):
        scene = Scene()
        det, rects, t = established(scene)
        before = rects[-1]
        rects, _ = feed(det, [scene.film(bar=BAR + 1) for _ in range(10 * FPS)], t)
        self.assertEqual({before}, set(rects))

    def test_zero_delay_decides_at_once(self):
        scene = Scene()
        det = LetterboxDetector(delay_s=0.0)
        rects, _ = feed(det, [scene.film() for _ in range(3)])
        self.assertAlmostEqual(BAR, rects[-1][1], delta=2)

    def test_a_longer_delay_is_slower_and_a_shorter_one_faster(self):
        def first_change(delay):
            scene = Scene()
            rects, _ = feed(LetterboxDetector(delay_s=delay), [scene.film() for _ in range(25 * FPS)])
            return next(i for i, r in enumerate(rects) if r != FULL) / FPS

        self.assertLess(first_change(1.0), first_change(3.0))
        self.assertLess(first_change(3.0), first_change(8.0))

    def test_a_change_takes_half_a_window_plus_a_third(self):
        scene = Scene()
        rects, _ = feed(LetterboxDetector(delay_s=3.0), [scene.film() for _ in range(10 * FPS)])
        first = next(i for i, r in enumerate(rects) if r != FULL) / FPS
        self.assertGreaterEqual(first, 3.0 / 2 + 3.0 / 3 - 0.2)  # evidence for half the window, then stable for a third

    def test_lockout_after_a_change(self):
        scene = Scene()
        det = LetterboxDetector(delay_s=3.0)
        rects, t = feed(det, [scene.film() for _ in range(int(2.6 * FPS))])  # the bars are set at about 2.5 s ...
        set_at = next(i for i, r in enumerate(rects) if r != FULL) / FPS
        rects, _ = feed(det, [scene.full() for _ in range(10 * FPS)], t)  # ... and the full picture comes right after
        removed_at = t + next(i for i, r in enumerate(rects) if r == FULL) / FPS
        self.assertGreaterEqual(removed_at - set_at, 3.0 - 1.0 / FPS)  # not sooner than one delay after the last change

    def test_a_new_picture_size_resets_the_detector(self):
        scene = Scene()
        det, rects, _ = established(scene)
        self.assertNotEqual(FULL[:2], rects[-1][:2])
        small = np.zeros((54, 96, 3), np.uint8)
        self.assertEqual((0, 0, 96, 54), det.update(small, now=100.0))

    def test_reset_forgets_everything(self):
        scene = Scene()
        det, rects, _ = established(scene)
        det.reset()
        self.assertEqual(FULL, det.update(scene.film(), now=0.0))


class PipelineTest(unittest.TestCase):
    def test_the_pipeline_uses_the_configured_delay_and_the_frame_times(self):
        cfg = Config(letterbox=True, letterbox_delay_s=1.0, corners=[[0, 0], [1535, 0], [1535, 863], [0, 863]],
                     leds_top=10, leds_right=6, leds_bottom=10, leds_left=6, smoothing_mode="off", flicker_threshold=0)
        app = Ambilight(cfg, None, SimulatedRoom(fps=30), send=False)
        self.assertEqual(1.0, app.letterbox.delay_s)
        film = cv2.resize(Scene().film(), (1536, 864), interpolation=cv2.INTER_NEAREST)
        for i in range(60):
            app.process(film, now=i * 0.1)
        self.assertAlmostEqual(BAR, app.active[1], delta=2)  # found with the times given to process() (in the 108-row picture)
        app.update_config({"letterbox_delay_s": 7.5})
        self.assertEqual(7.5, app.letterbox.delay_s)

    def test_the_setting_belongs_to_the_settings(self):
        self.assertEqual(3.0, Config().letterbox_delay_s)

    def test_settings_page_has_the_field(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            self.assertIn('name="letterbox_delay_s"', f.read())


if __name__ == "__main__":
    unittest.main()
