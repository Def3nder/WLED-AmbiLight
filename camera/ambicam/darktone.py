"""Dark-tone stabilisation: very dark LEDs borrow their hue from the brighter area around them, and change it slowly.

The problem: in a dark part of the picture the camera delivers only a few counts per channel, and what the hue of such a
color is, is mostly noise (a few counts too much in blue make "dark orange" look "dark blue"). The color gain, the
saturation and the vibrance then make that noise bigger. The hue of a very dark LED is simply not reliable, while its
brightness (that something dark is there at all) is.

What this stage does, for every LED that is dark (its largest channel is small: a pure blue at full power is bright, even
though its luma is low):

* **Hue from the surroundings.** The hue it should have is taken from the brighter LEDs around it: a wide Gaussian along
  the strip (the adjacent area of the picture), weighted by their brightness, so bright neighbours decide and black ones do
  not count. Only where the whole surrounding is practically black, the color mood of the *whole* picture (also
  brightness-weighted and slowly followed) is used instead.
* **Slowly.** A dark LED changes its hue slowly (up to about 1.5 s for a really dark one); a bright one follows at
  once. A scene cut (a big change of the brightness along the strip) resets everything.

What it never does:

* It does not touch bright LEDs: from the range of dark colors up, the colors pass through exactly as they came.
* It keeps the brightness (luma) of every LED, also of the dark ones: the differences between the LEDs stay.
* Where the neighbours are dark but agree (a dark blue night sky), their own hue is the anchor: the area keeps its color.

`strength` 0 = off (the colors pass through untouched). A larger value widens the range of brightness that counts as dark.
"""

from __future__ import annotations

import math

import numpy as np

LUMA = np.array([0.2126, 0.7152, 0.0722])

DARK_TONE_MIN, DARK_TONE_MAX, DARK_TONE_STEP = 0.0, 1.0, 0.05  # the slider in Home Assistant

RANGE_AT_ZERO, RANGE_AT_ONE = 24.0, 120.0  # largest channel (0..255) up to which colors count as dark: strength 0 → 24, 1 → 120
FULL_BELOW = 0.2        # below this fraction of that range a color is fully dark; above it the effect fades out
LOCAL_SIGMA = 0.15      # width of the neighbourhood along the strip, as a fraction of the number of LEDs
LOCAL_FLOOR = 6.0       # mean luma around a LED below which the surroundings are black and the whole picture's mood is used
TAU_FAST = 0.03         # s: bright colors follow at once
TAU_SLOW = 1.5          # s: a completely dark color changes its hue this slowly
TAU_MOOD = 1.5          # s: the mood of the whole picture
SCENE_CUT = 0.45        # relative change of the brightness along the strip that counts as a scene cut


def _smoothstep(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def _unit(u: np.ndarray) -> np.ndarray:
    """Scale every color so that its largest channel is 1 (the color at full brightness)."""
    return u / np.maximum(u.max(axis=1, keepdims=True), 1e-9)


def _spread(values: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    """Convolution along the strip; outside of the strip counts as nothing (the ends are no ring)."""
    r = (len(kernel) - 1) // 2
    n = values.shape[0]
    if values.ndim == 1:
        return np.convolve(values, kernel, "full")[r:r + n]
    return np.stack([np.convolve(values[:, c], kernel, "full")[r:r + n] for c in range(values.shape[1])], axis=1)


class DarkToneStabilizer:
    def __init__(self, strength: float = 0.0) -> None:
        self.strength = float(np.clip(strength, DARK_TONE_MIN, DARK_TONE_MAX))
        self.reset()

    def reset(self) -> None:
        self._u: np.ndarray | None = None      # the hue (color at full brightness) every LED shows right now
        self._mood: np.ndarray | None = None   # the color mood of the whole picture, slowly followed
        self._luma: np.ndarray | None = None   # brightness of the last frame (for the scene cut)
        self._last: float | None = None

    def configure(self, strength: float, count: int) -> None:
        """Change the strength; the state is kept (no jump when another setting changes) unless the strip changed."""
        strength = float(np.clip(strength, DARK_TONE_MIN, DARK_TONE_MAX))
        if strength <= 0.0 or (self._u is not None and self._u.shape[0] != count):
            self.reset()
        self.strength = strength

    def apply(self, colors: np.ndarray, now: float) -> np.ndarray:
        """`colors`: float RGB 0..255 per LED in strip order. Returns the stabilised colors (a new array)."""
        if self.strength <= 0.0 or len(colors) < 2:
            return colors
        x = np.asarray(colors, dtype=np.float64)
        n = len(x)
        y = x @ LUMA
        peak = x.max(axis=1)

        # how dark is every LED (1 = fully dark: the hue is taken from around it; 0 = bright: untouched). Judged by the largest
        # channel, not by the luma: a pure blue at full power has a low luma and is anything but dark.
        top = RANGE_AT_ZERO + (RANGE_AT_ONE - RANGE_AT_ZERO) * self.strength
        low = FULL_BELOW * top
        w = 1.0 - _smoothstep((peak - low) / (top - low))

        has_color = peak > 1e-6
        u_own = np.where(has_color[:, None], x / np.maximum(peak, 1e-6)[:, None], 0.0)

        # scene cut: the brightness along the strip changed a lot
        cut = False
        if self._luma is not None and self._luma.shape == y.shape:
            cut = float(np.abs(y - self._luma).sum()) / (float(y.sum() + self._luma.sum()) + 1e-9) > SCENE_CUT
        if self._u is None or self._u.shape != x.shape:
            cut = True

        # the mood of the whole picture: brightness-weighted mean hue, followed slowly
        dt = 0.0 if self._last is None else float(np.clip(now - self._last, 0.0, 1.0))
        total = float(y.sum())
        mood_now = (y[:, None] * u_own).sum(axis=0) / total if total > 1e-6 else (
            self._mood if self._mood is not None else np.ones(3))
        mood_now = mood_now / max(float(mood_now.max()), 1e-9)
        if self._mood is None or cut:
            self._mood = mood_now
        else:
            self._mood = self._mood + (1.0 - math.exp(-dt / TAU_MOOD)) * (mood_now - self._mood)
            self._mood = self._mood / max(float(self._mood.max()), 1e-9)

        # the hue of the area around every LED: wide, along the strip, bright neighbours count more
        sigma = max(2.0, LOCAL_SIGMA * n)
        radius = int(math.ceil(3.0 * sigma))
        kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
        kernel /= kernel.sum()
        weight = _spread(y, kernel)                                  # sum of kernel * luma
        mass = np.maximum(_spread(np.ones(n), kernel), 1e-9)         # how much of the kernel lies on the strip
        around = weight / mass                                       # mean luma around the LED
        local = _spread(y[:, None] * u_own, kernel) / np.maximum(weight, 1e-9)[:, None]
        trust = _smoothstep(around / LOCAL_FLOOR)                    # 0 = everything around is black → whole picture
        anchor = _unit(trust[:, None] * local + (1.0 - trust)[:, None] * self._mood)

        u_own = np.where(has_color[:, None], u_own, anchor)          # an LED that is off has no hue of its own
        target = _unit((1.0 - w)[:, None] * u_own + w[:, None] * anchor)

        # dark LEDs change their hue slowly, bright ones at once
        if cut or self._u is None:
            self._u = target
        else:
            tau = TAU_FAST + (TAU_SLOW - TAU_FAST) * w
            alpha = 1.0 - np.exp(-dt / tau)
            self._u = _unit(self._u + alpha[:, None] * (target - self._u))
        self._luma, self._last = y.copy(), now

        # same brightness (luma) as before, the hue from above; blended by how dark the LED is
        shown = self._u * (y / np.maximum(self._u @ LUMA, 1e-9))[:, None]
        over = shown.max(axis=1) > 255.0
        shown[over] *= (255.0 / shown.max(axis=1)[over])[:, None]
        return np.clip(x + w[:, None] * (shown - x), 0.0, 255.0)
