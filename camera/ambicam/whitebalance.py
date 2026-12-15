"""Find the red/blue gains of a camera that make the white of the screen neutral (R = G = B).

No assumption about the camera: not its tone curve (a gamma of about 2.2 was assumed before) and not that the gains act on their
own channel only. A real camera mixes the channels after the white balance (a color matrix), and the relation between a gain and
what comes out is anything but a straight line. So the solver measures the relation instead of assuming it:

* Unknown: x = (log red gain, log blue gain). What is measured: e = (log R/G, log B/G) of the screen's white; neutral is e = 0.
* Two small test steps (one per gain) give the Jacobian J = de/dx of THIS camera.
* Newton steps x <- x - J^-1 e, with the Jacobian improved by every measurement (Broyden), so it also copes with a camera whose
  response is not a straight line in the logarithm. A step is only taken when it makes the error smaller; otherwise it is halved
  (a color matrix with strong negative terms makes the response very curved far from neutral), and even a step that was not taken
  teaches the Jacobian something.
* A clipped channel is at least as strong as it was measured, so a step against it is always right: such points are not
  taken for "the best so far" and do not teach the Jacobian anything, but they do not stop the search either. Gains stay within
  their limits. The best gains seen are returned, never a worse one than the start.

`measure(gains)` is given by the caller: set the gains, wait, measure the white of the screen, return its RGB.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

DEFAULT_SLOPE = 0.45     # d log(out) / d log(gain) when a column of the Jacobian cannot be measured: about 1/2.2 (gamma)
MIN_SIGNAL_CHANGE = 2e-3  # a probe that changes the log-ratio by less than this (clipped, noise) tells nothing


@dataclass
class BalanceResult:
    gains: list[float]
    converged: bool
    ratios: tuple[float, float]       # R/G and B/G of the white at `gains` (1.0 = neutral)
    measurements: int
    history: list[list[float]] = field(default_factory=list)  # [red gain, blue gain, R/G, B/G] of every measurement


def _error(rgb: np.ndarray) -> np.ndarray:
    r, g, b = (max(float(v), 1e-3) for v in rgb)
    return np.array([math.log(r / g), math.log(b / g)])


def _solve(jac: np.ndarray, err: np.ndarray) -> np.ndarray:
    """The step that cancels `err`; with a Jacobian that cannot be inverted (or points the wrong way) the simple diagonal one."""
    fallback = np.diag([DEFAULT_SLOPE, DEFAULT_SLOPE])
    det = float(np.linalg.det(jac))
    if not np.isfinite(det) or abs(det) < 1e-4 or float(jac[0, 0]) <= 0.0 or float(jac[1, 1]) <= 0.0:
        jac = fallback
    return -np.linalg.solve(jac, err)


def balance_gains(
    measure: Callable[[list[float]], np.ndarray],
    gains: list[float],
    *,
    tolerance: float = 0.02,
    max_measurements: int = 12,
    probe: float = 0.15,
    min_gain: float = 0.3,
    max_gain: float = 8.0,
    max_step: float = 2.0,
    clip_at: float = 250.0,
) -> BalanceResult:
    """See the module text. `tolerance`: R/G and B/G within this of 1. `max_measurements` counts the probes too."""
    lo, hi = math.log(min_gain), math.log(max_gain)
    x = np.clip(np.log(np.asarray(gains, dtype=np.float64)), lo, hi)
    history: list[list[float]] = []
    best: tuple[float, np.ndarray, np.ndarray] | None = None   # (worst error, x, e)

    def look(point: np.ndarray) -> tuple[np.ndarray, bool]:
        """Measure at `point`; returns (error vector, clipped)."""
        g = [float(v) for v in np.exp(point)]
        rgb = np.asarray(measure(g), dtype=np.float64)
        e = _error(rgb)
        history.append([round(g[0], 3), round(g[1], 3), round(math.exp(e[0]), 3), round(math.exp(e[1]), 3)])
        return e, bool(rgb.max() >= clip_at)

    def remember(point: np.ndarray, e: np.ndarray) -> float:
        nonlocal best
        worst = float(np.abs(e).max())
        if best is None or worst < best[0]:
            best = (worst, point.copy(), e.copy())
        return worst

    def result(converged: bool) -> BalanceResult:
        assert best is not None
        _, point, e = best
        return BalanceResult([round(float(v), 4) for v in np.exp(point)], converged,
                             (round(math.exp(e[0]), 4), round(math.exp(e[1]), 4)), len(history), history)

    tol = math.log1p(tolerance)
    e0, e0_clipped = look(x)
    if remember(x, e0) < tol and not e0_clipped:
        return result(True)

    # the two test steps: what does a bit more red, a bit more blue do to the white of THIS camera?
    jac = np.diag([DEFAULT_SLOPE, DEFAULT_SLOPE])
    for column in (0, 1):
        if len(history) >= max_measurements:
            break
        step = np.zeros(2)
        step[column] = probe if x[column] + probe <= hi else -probe  # at the upper limit: probe downwards
        e1, clipped = look(x + step)
        if not clipped:
            remember(x + step, e1)  # a clipped channel only looks better than it is
        change = (e1 - e0) / step[column]
        if not clipped and abs(change[column]) * abs(step[column]) >= MIN_SIGNAL_CHANGE:
            jac[:, column] = change
    if best is not None and best[0] < tol:
        return result(True)

    # Newton with a Jacobian that keeps learning; a step has to make things better (or the point we stand on is clipped, where
    # the measured error is only a lower bound and any step against it is right)
    def worst(err: np.ndarray) -> float:
        return float(np.abs(err).max())

    point, e, point_clipped = x, e0, e0_clipped
    while len(history) < max_measurements:
        taken, scale = False, 1.0
        for _try in range(3):
            if len(history) >= max_measurements:
                break
            dx = _solve(jac, e)
            norm = float(np.abs(dx).max())
            if norm > math.log(max_step):
                dx = dx * (math.log(max_step) / norm)
            new = np.clip(point + scale * dx, lo, hi)
            if np.allclose(new, point, atol=1e-9):
                return result(best is not None and best[0] < tol)  # at the limits and still not neutral
            e_new, clipped = look(new)
            if not clipped:
                if remember(new, e_new) < tol:
                    return result(True)
                moved = new - point
                if not point_clipped and float(moved @ moved) > 1e-12:  # Broyden: learn from what the step really did
                    jac = jac + np.outer((e_new - e) - jac @ moved, moved) / float(moved @ moved)
            if point_clipped or (not clipped and worst(e_new) < worst(e)):
                point, e, point_clipped = new, e_new, clipped
                taken = True
                break
            scale *= 0.5
        if not taken:
            break
    return result(best is not None and best[0] < tol)
