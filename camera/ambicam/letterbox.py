"""Letterbox / pillarbox detection, so the LEDs follow the visible picture of 21:9 films.

A band only counts when both opposite sides are dark by about the same amount and the
result has been stable for a while. A completely dark scene keeps the last layout.
"""

from __future__ import annotations

import cv2
import numpy as np


class LetterboxDetector:
    def __init__(self, threshold: float = 24.0, max_fraction: float = 0.3, confirm_frames: int = 20) -> None:
        self.threshold = threshold
        self.max_fraction = max_fraction
        self.confirm_frames = confirm_frames
        self._current: tuple[int, int] = (0, 0)  # (vertical bar, horizontal bar) in pixels
        self._pending: tuple[int, int] | None = None
        self._count = 0

    def reset(self) -> None:
        self._current, self._pending, self._count = (0, 0), None, 0

    @staticmethod
    def _bars(profile: np.ndarray, threshold: float) -> tuple[int, int]:
        bright = np.nonzero(profile >= threshold)[0]
        if len(bright) == 0:
            return -1, -1
        return int(bright[0]), int(len(profile) - 1 - bright[-1])

    def _symmetric(self, a: int, b: int, length: int) -> int:
        if a < 0:
            return -1
        tol = max(2, int(0.04 * length))
        bar = min(a, b)
        if abs(a - b) > tol or bar < max(2, int(0.04 * length)) or bar > self.max_fraction * length:
            return 0
        return bar

    def update(self, img_bgr: np.ndarray) -> tuple[int, int, int, int]:
        """Feed a black-level corrected, rectified frame; returns the active rect (x0, y0, x1, y1)."""
        h, w = img_bgr.shape[:2]
        luma = cv2.GaussianBlur(img_bgr.max(axis=2).astype(np.float32), (3, 3), 0)
        top, bottom = self._bars(luma.max(axis=1), self.threshold)
        left, right = self._bars(luma.max(axis=0), self.threshold)
        if top < 0:  # whole frame dark: keep what we have
            return self.rect(w, h)
        candidate = (self._symmetric(top, bottom, h), self._symmetric(left, right, w))
        if self._pending is not None and abs(candidate[0] - self._pending[0]) <= 1 and abs(candidate[1] - self._pending[1]) <= 1:
            self._count += 1
        else:
            self._pending, self._count = candidate, 1
        if self._count >= self.confirm_frames:
            self._current = self._pending
        return self.rect(w, h)

    def rect(self, w: int, h: int) -> tuple[int, int, int, int]:
        v, hz = self._current
        return hz, v, w - hz, h - v
