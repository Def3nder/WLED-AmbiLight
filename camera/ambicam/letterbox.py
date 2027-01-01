"""Letterbox / pillarbox detection, so the LEDs follow the visible picture of 21:9 films.

The detector is deliberately slow and hard to fool, because a wrong decision is very visible (the LEDs at the
bottom suddenly light up, or go dark). It never decides on a single frame:

* every row and column is judged by a high *percentile* of its brightness, not by its brightest pixel, so noise
  and single bright dots do not count as picture;
* the profiles of the last few seconds are combined by the *median*, so a subtitle, a flash or a short dark scene
  cannot move a bar edge; only what lasts for more than half the window counts;
* bars are only set when the band really is black (the dark part of a dark scene is not), and only set or removed when
  *both* opposite sides agree. Picture content on just one side (a subtitle in the
  bottom bar, a dark top of the picture) is no evidence and keeps the layout as it is;
* bars are either at the top and bottom or at the left and right, never both. Top/bottom always wins; bars at the sides
  are very unlikely, so new (or wider) ones need `SIDE_WEIGHT` times as long an evidence. Removing them is not slowed down;
* the widest film format is 21:9: wider black bands at the top and bottom are a dark part of the picture, and the bars stop at 21:9;
* a change must stay the same for a while, a change of less than two rows is ignored, and after a change the
  layout is locked for a while.

A completely dark scene keeps the last layout.
"""

from __future__ import annotations

import time
from collections import deque

import cv2
import numpy as np

DEADBAND = 2  # rows/columns: smaller changes of a bar are ignored
SIDE_WEIGHT = 3.0  # bars at the left/right need this many times the evidence (seconds) of bars at the top/bottom
WIDEST_FILM = 2.4  # "21:9" films are really 2.39:1 or 2.40:1 (21/9 = 2.33 would leave a black row inside the picture)
MAX_BAR = (1 - (16 / 9) / WIDEST_FILM) / 2  # so a bar at the top/bottom is at most this part of the height of the 16:9 screen (13 %)


class LetterboxDetector:
    def __init__(self, threshold: float = 24.0, max_fraction: float = 0.3, delay_s: float = 3.0,
                 percentile: float = 90.0, sample_s: float = 0.1) -> None:
        self.threshold = threshold
        self.max_fraction = max_fraction
        self.delay_s = max(float(delay_s), 0.0)  # window of the median; a change is confirmed after a third of it
        self.percentile = percentile
        self.sample_s = sample_s
        self.reset()

    def reset(self) -> None:
        self._current: tuple[int, int] = (0, 0)  # (bars top/bottom, bars left/right) in pixels
        self._pending: tuple[int, int] | None = None
        self._pending_since = 0.0
        self._side: int | None = None  # new bars left/right that still have to prove themselves
        self._side_since = 0.0
        self._last_change = float("-inf")
        self._last_sample = float("-inf")
        self._samples: deque[tuple[float, np.ndarray, np.ndarray]] = deque()
        self._shape: tuple[int, int] | None = None

    @staticmethod
    def _bars(profile: np.ndarray, threshold: float) -> tuple[int, int]:
        """Dark rows at the start and at the end of a profile; (-1, -1) if nothing is bright."""
        bright = np.nonzero(profile >= threshold)[0]
        if len(bright) == 0:
            return -1, -1
        return int(bright[0]), int(len(profile) - 1 - bright[-1])

    def _black(self, profile: np.ndarray, bar: int) -> bool:
        """Is every one of the outer `bar` rows at both ends really black? The dark part of a dark scene is not.

        The two rows next to the picture are left out: the blur and the camera's optics let some of the picture into them.
        """
        inner = max(bar - 2, 1)
        limit = 0.5 * self.threshold
        return bool(profile[:inner].max() <= limit and profile[len(profile) - inner:].max() <= limit)

    def _decide(self, a: int, b: int, profile: np.ndarray, current: int, widest: float = 1.0) -> int:
        """The bar width the evidence points to for one axis, or `current` when it proves nothing. `widest`: the largest
        bar there can be, as a part of the length; a wider black band counts as a bar of that size."""
        length = len(profile)
        tol = max(2, int(0.04 * length))
        min_bar = max(2, int(0.04 * length))
        bar = min(a, b)
        symmetric = abs(a - b) <= tol
        allowed = min(bar, int(round(widest * length)))
        if current > 0 and a <= current - tol and b <= current - tol:
            # picture content inside the bars on BOTH sides: the bars are gone (or smaller)
            return bar if symmetric and bar >= min_bar else 0
        if symmetric and min_bar <= bar <= self.max_fraction * length and self._black(profile, allowed):
            return allowed
        if current > 0:
            return current  # one-sided or implausible: a subtitle, a dark top: no proof, keep the bars
        return 0

    def update(self, img_bgr: np.ndarray, now: float | None = None) -> tuple[int, int, int, int]:
        """Feed a black-level corrected, rectified frame; returns the active rect (x0, y0, x1, y1)."""
        now = time.monotonic() if now is None else now
        h, w = img_bgr.shape[:2]
        if self._shape is not None and self._shape != (h, w):
            self.reset()
        self._shape = (h, w)
        if not self._samples or now - self._last_sample >= min(self.sample_s, self.delay_s / 5):  # tiny delays: every frame
            luma = cv2.GaussianBlur(img_bgr.max(axis=2).astype(np.float32), (3, 3), 0)
            self._samples.append((now, np.percentile(luma, self.percentile, axis=1),
                                  np.percentile(luma, self.percentile, axis=0)))
            self._last_sample = now
        while len(self._samples) > 1 and now - self._samples[0][0] > self.delay_s:  # always keep the newest
            self._samples.popleft()
        if now - self._samples[0][0] < self.delay_s / 2:
            return self.rect(w, h)  # the window is still filling up: no judgement yet
        rows = np.median(np.stack([s[1] for s in self._samples]), axis=0)
        cols = np.median(np.stack([s[2] for s in self._samples]), axis=0)
        top, bottom = self._bars(rows, self.threshold)
        left, right = self._bars(cols, self.threshold)
        if top < 0 or left < 0:  # whole picture dark: keep what we have
            self._pending = self._side = None
            return self.rect(w, h)
        cv, ch = self._current
        candidate = self._one_axis(self._decide(top, bottom, rows, cv, MAX_BAR), self._decide(left, right, cols, ch), now)
        self._consider(candidate, now)
        return self.rect(w, h)

    def _one_axis(self, v: int, hz: int, now: float) -> tuple[int, int]:
        """Bars on one axis only: top/bottom wins, and new or wider bars at the sides have to wait longer."""
        current = self._current[1]
        if v > 0 or hz <= current + DEADBAND:  # top/bottom, or nothing new at the sides (none, the same, smaller)
            self._side = None
            return (v, 0) if v > 0 else (0, hz)
        if self._side is None or abs(hz - self._side) > DEADBAND:
            self._side, self._side_since = hz, now
        # Top/bottom takes half a window plus a third to confirm. The sides take SIDE_WEIGHT times that in total;
        # the half window and the third are spent in update() and _consider() anyway, the rest is waited for here.
        extra = (SIDE_WEIGHT - 1.0) * (1 / 2 + 1 / 3) * self.delay_s
        return (0, hz) if now - self._side_since >= extra else (0, current)

    @staticmethod
    def _same(a: tuple[int, int], b: tuple[int, int]) -> bool:
        """No real difference: each axis changes by at most the dead band and neither goes to or from zero."""
        return all((x == 0) == (y == 0) and abs(x - y) <= DEADBAND for x, y in zip(a, b))

    def _consider(self, candidate: tuple[int, int], now: float) -> None:
        if self._same(candidate, self._current):
            self._pending = None
            return
        if self._pending is None or not self._same(candidate, self._pending):
            self._pending, self._pending_since = candidate, now
            return
        if now - self._pending_since >= self.delay_s / 3 and now - self._last_change >= self.delay_s:
            self._current, self._last_change, self._pending = self._pending, now, None

    def rect(self, w: int, h: int) -> tuple[int, int, int, int]:
        v, hz = self._current
        return hz, v, w - hz, h - v
