"""Zone averaging and the color pipeline (black level, white balance, saturation, smoothing)."""

from __future__ import annotations

import cv2
import numpy as np

from .colorprofile import ColorProfile

LUMA = np.array([0.2126, 0.7152, 0.0722])


def zone_means(img_bgr: np.ndarray, zones: np.ndarray) -> np.ndarray:
    """Mean color of every zone as float RGB, shape (N, 3). Uses an integral image."""
    if len(zones) == 0:
        return np.zeros((0, 3))
    integral = cv2.integral(img_bgr)  # (H+1, W+1, 3)
    x0, y0, x1, y1 = zones[:, 0], zones[:, 1], zones[:, 2], zones[:, 3]
    sums = (
        integral[y1, x1].astype(np.float64)
        - integral[y0, x1]
        - integral[y1, x0]
        + integral[y0, x0]
    )
    area = np.maximum((x1 - x0) * (y1 - y0), 1).astype(np.float64)
    return (sums / area[:, None])[:, ::-1]


class ColorPipeline:
    """Turns raw camera zone colors into target LED colors (smoothing: see smoothing.py).

    1. with a color profile (from the automatic color calibration): camera colors are mapped to
       the colors the TV was sending; without one: black level is subtracted and the white
       balance gains applied (both measured on the TV),
    2. saturation is raised a little, because the camera sees the screen slightly washed out
       (set it to about 1.0 when a color profile is active),
    3. zones below the black threshold go dark.
    """

    def __init__(
        self,
        black_rgb=(0.0, 0.0, 0.0),
        gains_rgb=(1.0, 1.0, 1.0),
        saturation: float = 1.2,
        black_threshold: float = 12.0,
        profile: ColorProfile | None = None,
    ) -> None:
        self.black = np.asarray(black_rgb, dtype=np.float64)
        self.gains = np.asarray(gains_rgb, dtype=np.float64)
        self.saturation = float(saturation)
        self.black_threshold = float(black_threshold)
        self.profile = profile

    def correct(self, rgb: np.ndarray) -> np.ndarray:
        """Float RGB 0..255 per zone/LED."""
        if self.profile is not None:
            x = self.profile.apply(rgb)
        else:
            x = (np.asarray(rgb, dtype=np.float64) - self.black) * self.gains
            np.clip(x, 0.0, 255.0, out=x)
        if self.saturation != 1.0 and len(x):
            luma = x @ LUMA
            x = luma[:, None] + (x - luma[:, None]) * self.saturation
            np.clip(x, 0.0, 255.0, out=x)
        if len(x):
            x[x.max(axis=1) < self.black_threshold] = 0.0
        return x


BLUR_LEVELS = 20        # 1..20 are blur strengths, 0 = off
BLUR_MIN_SIGMA = 0.4    # level 1, in LEDs
BLUR_MAX_SIGMA = 20.0   # level 20


def blur_sigma(level) -> float:
    """Width of the blur in LEDs for a level 0..20. Logarithmic: every level is about 23 % wider than the one before.

    A linear scale puts almost all the visible change into the first few steps (the difference between 1 and 2 LEDs
    is large, between 15 and 16 hardly noticeable); equal ratios feel like equal steps.
    """
    level = max(0, min(int(round(float(level))), BLUR_LEVELS))
    if level == 0:
        return 0.0
    return BLUR_MIN_SIGMA * (BLUR_MAX_SIGMA / BLUR_MIN_SIGMA) ** ((level - 1) / (BLUR_LEVELS - 1))


def blur_along_strip(colors: np.ndarray, sigma: float) -> np.ndarray:
    """Soften the colors along the LED strip: every LED is mixed with its neighbours (Gaussian, `sigma` in LEDs).

    The strip is not treated as a closed ring (its ends usually do not touch), and the ends keep their own
    color instead of fading to dark. Brightness is preserved: a uniform strip stays exactly as it is.
    """
    if sigma <= 0 or len(colors) < 2:
        return colors
    sigma = min(float(sigma), 50.0)
    radius = max(1, int(np.ceil(3.0 * sigma)))
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    kernel /= kernel.sum()
    padded = np.pad(np.asarray(colors, dtype=np.float64), ((radius, radius), (0, 0)), mode="edge")
    return np.stack([np.convolve(padded[:, c], kernel, mode="valid") for c in range(3)], axis=1)


def white_gains(measured_rgb, black_rgb, target: float = 250.0) -> list[float]:
    """Gains that map the measured white screen (minus black level) to neutral `target`."""
    m = np.maximum(np.asarray(measured_rgb, dtype=np.float64) - np.asarray(black_rgb, dtype=np.float64), 1.0)
    return [float(g) for g in np.clip(target / m, 0.25, 8.0)]
