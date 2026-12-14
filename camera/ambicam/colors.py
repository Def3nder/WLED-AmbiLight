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
    1b. color gain: a plain multiplier on the colors (software only, the camera is not touched) for a camera that
       sees the screen dark and dull. Colors that would exceed 255 are scaled back as a whole, so they keep their
       hue instead of turning white,
    2. saturation is raised a little, because the camera sees the screen slightly washed out
       (set it to about 1.0 when a color profile is active),
    3. vibrance: like saturation, but weighted: pale colors are changed a lot, colors that are already vivid
       hardly at all. Above 1 pastels gain color without the strong colors turning garish; below 1
       the pale colors fade first and strong ones stay. (It looks only at how vivid a color is, not at its hue:
       medium-vivid colors such as skin tones are changed too, just less than pastels.)
    4. zones below the black threshold go dark.

    Around the profile:
    * before it, the black of the screen is taken off: what the camera sees of a black screen NOW, beyond the black the profile
      was built with (the "Schwarz" patch), would otherwise be read by the profile as a dark gray (the screen is never black for
      a camera, and more exposure makes that worse),
    * `input_scale` brings the raw values to what they were at the calibration when the camera runs with another exposure,
    * `gain_knee`: gain, saturation and vibrance work fully only from this value of the largest channel up and fade out below
      it (0 = everywhere the same). Dark values are mostly noise and a plain multiplier makes it bigger; bright colors keep
      their strength.
    """

    def __init__(
        self,
        black_rgb=(0.0, 0.0, 0.0),
        gains_rgb=(1.0, 1.0, 1.0),
        saturation: float = 1.2,
        black_threshold: float = 12.0,
        profile: ColorProfile | None = None,
        vibrance: float = 1.0,
        gain: float = 1.0,
        gain_knee: float = 0.0,
        input_scale: float = 1.0,
        profile_black=None,
        subtract_black: bool = False,
    ) -> None:
        self.black = np.asarray(black_rgb, dtype=np.float64)
        self.gains = np.asarray(gains_rgb, dtype=np.float64)
        self.saturation = float(saturation)
        self.black_threshold = float(black_threshold)
        self.profile = profile
        self.vibrance = float(vibrance)
        self.gain = float(gain)
        self.gain_knee = max(float(gain_knee), 0.0)
        self.input_scale = float(input_scale)
        self.black_excess = np.zeros(3)  # the black of the screen beyond what the profile knows, in camera values
        if profile is not None and subtract_black:
            known = np.zeros(3) if profile_black is None else np.asarray(profile_black, dtype=np.float64)
            self.black_excess = np.maximum(self.black * self.input_scale - known, 0.0)

    def _ramp(self, x: np.ndarray) -> np.ndarray | None:
        """0 for the darkest colors up to 1 at `gain_knee` (by the largest channel); None = no fade-out (everywhere 1)."""
        if self.gain_knee <= 0.0 or not len(x):
            return None
        top = self.gain_knee
        t = np.clip((x.max(axis=1) - 0.15 * top) / (0.85 * top), 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    def correct(self, rgb: np.ndarray) -> np.ndarray:
        """Float RGB 0..255 per zone/LED."""
        if self.profile is not None:
            raw = np.asarray(rgb, dtype=np.float64)
            if self.input_scale != 1.0:
                raw = np.clip(raw * self.input_scale, 0.0, 255.0)
            if self.black_excess.any():
                raw = np.maximum(raw - self.black_excess, 0.0)
            x = self.profile.apply(raw)
        else:
            x = (np.asarray(rgb, dtype=np.float64) - self.black) * self.gains
            np.clip(x, 0.0, 255.0, out=x)
        ramp = self._ramp(x)
        if self.gain != 1.0 and len(x):
            x = x * (self.gain if ramp is None else (1.0 + (self.gain - 1.0) * ramp)[:, None])
            peak = x.max(axis=1)
            over = peak > 255.0
            x[over] *= (255.0 / peak[over])[:, None]  # keep the hue: scale the whole color back instead of clipping channels
        if self.saturation != 1.0 and len(x):
            luma = x @ LUMA
            sat = self.saturation if ramp is None else (1.0 + (self.saturation - 1.0) * ramp)[:, None]
            x = luma[:, None] + (x - luma[:, None]) * sat
            np.clip(x, 0.0, 255.0, out=x)
        if self.vibrance != 1.0 and len(x):
            peak = x.max(axis=1)
            vividness = np.where(peak > 0, (peak - x.min(axis=1)) / np.maximum(peak, 1e-9), 0.0)  # 0 = gray, 1 = pure color
            factor = 1.0 + (self.vibrance - 1.0) * (1.0 - vividness) * (1.0 if ramp is None else ramp)
            luma = x @ LUMA
            x = np.clip(luma[:, None] + (x - luma[:, None]) * factor[:, None], 0.0, 255.0)
        if len(x):
            x[x.max(axis=1) < self.black_threshold] = 0.0
        return x


SATURATION_MIN, SATURATION_MAX = 0.5, 2.5  # the range of the slider in Home Assistant (steps of 0.1)
VIBRANCE_MIN, VIBRANCE_MAX = 0.5, 2.5      # the same for vibrance
GAIN_MIN, GAIN_MAX = 0.5, 4.0              # color gain (steps of 0.1)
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
