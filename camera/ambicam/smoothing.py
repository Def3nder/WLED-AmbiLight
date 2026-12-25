"""Configurable smoothing between camera and LEDs, modelled on HyperHDR's "Infinite" smoothing.

Every analysed camera frame only sets new *target* colors. A separate output clock
(`output_fps`) moves the current LED colors towards the targets and sends them, so the
light stays fluid even when the camera delivers fewer frames, and all time constants
are independent of the camera frame rate.

Modes
  off          the targets are sent as they are
  exponential  first-order lag with time constant `time_ms`
  spring       mass–spring–damper per channel (HyperHDR's default "HybridRgbInterpolator":
               stiffness 150, damping 26 ≈ critically damped)
  adaptive     exponential, but large jumps (scene cuts, ≥ `scene_cut`) are followed at once
               while small changes – mostly camera noise – settle slowly
"""

from __future__ import annotations

import numpy as np

MODES = ("off", "exponential", "spring", "adaptive")
MAX_DT = 0.1  # s; longer gaps are treated like 100 ms, as HyperHDR does
SETTLE_COLOR = 0.25  # 8-bit units
SETTLE_SPEED = 0.5  # 8-bit units per second


class Smoother:
    def __init__(self, mode: str = "spring", time_ms: float = 150.0, prefilter: float = 0.0,
                 stiffness: float = 150.0, damping: float = 26.0, scene_cut: float = 96.0) -> None:
        if mode not in MODES:
            raise ValueError(f"Glättung {mode!r} unbekannt, erlaubt: {', '.join(MODES)}")
        self.mode = mode
        self.time_s = max(float(time_ms), 1.0) / 1000.0
        self.prefilter = float(np.clip(prefilter, 0.0, 0.95))
        self.stiffness = max(float(stiffness), 0.1)
        self.damping = max(float(damping), 0.1)
        self.scene_cut = max(float(scene_cut), 1.0)
        self.current: np.ndarray | None = None
        self.target: np.ndarray | None = None
        self.velocity: np.ndarray | None = None
        self.settled = True
        self._last: float | None = None

    def seed(self, current: np.ndarray | None) -> "Smoother":
        """Continue from the colors of a previous smoother (after a settings change)."""
        if current is not None:
            self.current = current.astype(np.float64).copy()
            self.target = self.current.copy()
            self.velocity = np.zeros_like(self.current)
        return self

    def set_target(self, colors: np.ndarray, now: float) -> None:
        colors = np.asarray(colors, dtype=np.float64)
        if self.current is None or self.current.shape != colors.shape:
            self.current = colors.copy()
            self.target = colors.copy()
            self.velocity = np.zeros_like(colors)
            self.settled = True
            self._last = now
            return
        if self.prefilter > 0.0:
            self.target = self.target * self.prefilter + colors * (1.0 - self.prefilter)
        else:
            self.target = colors.copy()
        if self.settled:
            self._last = now  # nothing moved while settled: start the clock fresh
        self.settled = False

    def update(self, now: float) -> np.ndarray | None:
        if self.current is None:
            return None
        if self._last is None:
            self._last = now
        dt = float(np.clip(now - self._last, 0.0, MAX_DT))
        self._last = now
        if self.settled or dt == 0.0:
            return self.current
        diff = self.target - self.current
        if self.mode == "off":
            self.current = self.target.copy()
        elif self.mode == "exponential":
            self.current += (1.0 - np.exp(-dt / self.time_s)) * diff
        elif self.mode == "adaptive":
            k = 1.0 - np.exp(-dt / self.time_s)
            jump = np.clip(np.abs(diff).max(axis=1, initial=0.0) / self.scene_cut, 0.0, 1.0)
            self.current += (k + (1.0 - k) * jump)[:, None] * diff
        else:  # spring, in normalised 0..1 units like HyperHDR
            acc = self.stiffness * (diff / 255.0) - self.damping * self.velocity
            self.velocity += acc * dt
            self.current += self.velocity * dt * 255.0
            clipped = (self.current < 0.0) | (self.current > 255.0)
            self.velocity[clipped] = 0.0
        np.clip(self.current, 0.0, 255.0, out=self.current)
        remaining = np.abs(self.target - self.current).max(initial=0.0)
        speed = np.abs(self.velocity).max(initial=0.0) * 255.0
        if remaining < SETTLE_COLOR and speed < SETTLE_SPEED:
            self.current = self.target.copy()
            self.velocity[:] = 0.0
            self.settled = True
        return self.current


class OutputStage:
    """Brightness and flicker protection on the 8-bit LED values.

    While colors are moving, a channel only changes when it differs from what the LED
    shows by at least `flicker_threshold` – camera noise of ±1 no longer makes the LEDs
    shimmer. Values that round to 0 always pass, and once settled the exact target is shown.
    """

    def __init__(self, brightness: float = 0.8, flicker_threshold: float = 2.0,
                 weights: np.ndarray | None = None, correction=None) -> None:
        self.brightness = float(np.clip(brightness, 0.0, 1.0))
        self.threshold = max(float(flicker_threshold), 0.0)
        self.weights = None if weights is None else np.asarray(weights, dtype=np.float64)  # brightness factor per LED
        self.shown: np.ndarray | None = None
        self.correction = correction  # LED calibration (ledcal.LedCorrection): desired colors → what to send, before the brightness

    def apply(self, current: np.ndarray, settled: bool) -> np.ndarray:
        x = np.asarray(current)
        if self.correction is not None and x.ndim == 2 and x.shape[1] == 3 and len(x):
            x = self.correction.apply(x)
        scaled = x * self.brightness
        if self.weights is not None and scaled.ndim == 2 and scaled.shape[0] == self.weights.shape[0]:
            scaled = scaled * self.weights[:, None]
        want = np.clip(np.rint(scaled), 0, 255)
        if self.shown is None or self.shown.shape != want.shape or settled or self.threshold <= 1.0:
            self.shown = want
        else:
            change = (np.abs(want - self.shown) >= self.threshold) | (want == 0)
            self.shown = np.where(change, want, self.shown)
        return self.shown.astype(np.uint8)
