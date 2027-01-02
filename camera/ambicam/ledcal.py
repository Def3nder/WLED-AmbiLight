"""LED calibration: what the LED strip really shows on the wall, and what it has to be told to show the right colour.

The strip is not neutral: its white is tinted, its three colours are not the primaries of the TV, the brightness does not follow
the value linearly, and the wall adds its own colour. The camera sees the lit wall around the TV (the "halo"), so the strip can be
measured the same way as the TV: show known colours, measure, fit.

Model (what the camera sees of the wall for a command `c` = (r, g, b) in 0..255, in linear light, white of the TV = 1):

    x = ((c - dead) / (255 - dead)) ** gamma  how much each LED channel really shines: a curve of its own for every channel, and
                                              some channels stay dark up to a small value (`dead`)
    appearance = M @ x + b                    the three LED colours as the wall shows them (M), and what stays (b)

LED light adds up, so a 3×3 matrix and a curve per channel describe it with few numbers (a table of 60 measured colours is plenty).
The measurement is the light the LEDs ADD (the picture with the LEDs off is taken off), so `b` is fitted as 0: a free offset would
only soak up measurement noise, and then dark colours could not be reached.

Correction (what to send for a colour `d` that should be shown, 0..255 as the TV would send it):

    want = scale * (d / 255) ** 2.2           the colour in linear light, scaled to the brightest NEUTRAL white the strip can make
    x = M⁻¹ @ (want - b), clipped to 0..1     colours outside what the three LED colours reach are clipped
    command = dead + (255 - dead) * x ** (1 / gamma)

    lift = max(1, (m / 255) ** gamma / (m / 255) ** 2.2)     with m = the largest channel of d; `want` is multiplied by it

Without the lift a strip with a flatter curve than the TV's (gamma below 2.2) would get far smaller values than without the correction
(gray 64 → 23): right in theory, but the ambient light then nearly disappears in dark scenes. With it a gray of level m is sent with
its strongest channel at m, as without the correction. It is one factor for all three channels in linear light, so the colour on the
wall stays the corrected one; only the brightness changes. Full level (m = 255) is not changed, and nothing is ever made darker.

`scale` is chosen so that white (255, 255, 255) comes out neutral with the strongest LED channel at its maximum: a strip whose white
is bluish gives up some brightness in the blue (and green) to get a white that is white.

Direct comparison (needs the TV): what the model does not know stays as an error, above all in the yellows, where the eye is strict. So
TV and wall then show the same colour, the camera looks at both, and what the correction is asked for is changed until the wall looks
like the screen. The light of the TV on the wall is measured first and taken off. Both are seen by the same camera, so what it sees
wrongly cancels out to a large part. The result is kept as small local changes (`LocalAdjust`), and only if a second pass confirms it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from .colorprofile import delta_e

log = logging.getLogger("ambicam.ledcal")

TV_GAMMA = 2.2          # the colours to show are TV colours (gamma encoded); the target is their linear light
GAMMA_MIN, GAMMA_MAX = 1.0, 4.5
FIT_FLOOR = 0.01        # colours the wall shows with less than this fraction of the brightest light are left out of the fit: the camera
                        # measures them with a few levels only, and their quantisation would pull the curve (gamma) steeper
LUMA = np.array([0.2126, 0.7152, 0.0722])


def lin(v) -> np.ndarray:
    return (np.clip(np.asarray(v, dtype=np.float64), 0.0, 255.0) / 255.0) ** TV_GAMMA


def enc(v) -> np.ndarray:
    return 255.0 * np.clip(np.asarray(v, dtype=np.float64), 0.0, None) ** (1.0 / TV_GAMMA)


class LedFitError(ValueError):
    """The measurement cannot be turned into a correction (the message says why, in German, for the user)."""


DEAD_MAX = 24.0         # largest command (0..255) up to which an LED channel may stay dark in the model
DEAD_COST = 5e-5        # residual a dead zone has to gain per step of 1, so that noise does not invent one
RAMP_IN = 0.002         # linear light below which the command fades to 0, instead of jumping from 0 over the dead zone


def _three(v) -> np.ndarray:
    """One value for all channels, or one per channel (older corrections have a single gamma)."""
    return np.broadcast_to(np.asarray(v, dtype=np.float64), (3,)).copy()


def led_light(commands, gamma, dead) -> np.ndarray:
    """How much each LED channel shines (0..1, linear) for commands (n, 3) in 0..255."""
    c = np.clip(np.atleast_2d(np.asarray(commands, dtype=np.float64)), 0.0, 255.0)
    return np.clip((c - dead) / (255.0 - dead), 0.0, 1.0) ** gamma


@dataclass(frozen=True)
class LedModel:
    gamma: np.ndarray    # (3,) curve of each LED channel (a single number = the same for all)
    matrix: np.ndarray   # (3, 3): column k = how the wall shows LED channel k at full power
    offset: np.ndarray   # (3,)
    dead: np.ndarray = 0.0  # (3,) commands up to this value give no light

    def appearance(self, commands) -> np.ndarray:
        """Linear light the wall shows for LED commands (n, 3) in 0..255."""
        return led_light(commands, _three(self.gamma), _three(self.dead)) @ self.matrix.T + self.offset


def _solve(x: np.ndarray, appearance: np.ndarray, weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The matrix, without negative shares: an LED adds light and never takes any away. (Where a channel gets weaker under load, a free
    fit gives the others a negative share of it, and then colours seem possible that the strip cannot show.)"""
    w = np.sqrt(weights)[:, None]
    a, b = x * w, appearance * w
    coef, *_ = np.linalg.lstsq(a, b, rcond=None)
    for row in np.nonzero((coef < 0.0).any(axis=0))[0]:
        use = np.ones(3, bool)
        while use.any():
            part, *_ = np.linalg.lstsq(a[:, use], b[:, row], rcond=None)
            coef[:, row] = 0.0
            coef[use, row] = part
            if (part >= 0.0).all():
                break
            use &= coef[:, row] > 0.0
        coef[~use, row] = 0.0
    return coef.T, np.zeros(3)


def fit_led_model(commands, appearance, weights=None) -> tuple[LedModel, float]:
    """Fit the curve of every channel (gamma, dead zone) and the matrix to measured (command, appearance) pairs.
    Returns (model, residual).

    The residual is the mean error in encoded (gamma) values relative to the brightest measurement, 0..1: it weighs dark
    colours the way the eye does, which a fit in linear light would not. Colours that came out nearly black on the wall (below
    `FIT_FLOOR` of the brightest) are not used: the curve continues through them.
    """
    cmd = np.asarray(commands, dtype=np.float64)
    app = np.maximum(np.asarray(appearance, dtype=np.float64), 0.0)
    if cmd.shape != app.shape or cmd.ndim != 2 or cmd.shape[1] != 3 or len(cmd) < 8:
        raise LedFitError("Zu wenige Messwerte für die LEDs")
    w = np.ones(len(cmd)) if weights is None else np.asarray(weights, dtype=np.float64)
    ref = float(app.max())
    if ref <= 0.0:
        raise LedFitError("Von den LEDs kam nichts an der Wand an")
    keep = app.max(axis=1) >= FIT_FLOOR * ref
    if int(keep.sum()) < 8:
        raise LedFitError("Zu wenige LED-Farben waren an der Wand hell genug zum Messen")
    cmd, app, w = cmd[keep], app[keep], w[keep]
    target = np.power(np.clip(app / ref, 0.0, None), 1.0 / TV_GAMMA)

    def attempt(gamma: np.ndarray, dead: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        x = led_light(cmd, gamma, dead)
        matrix, offset = _solve(x, app, w)
        pred = np.power(np.clip((x @ matrix.T + offset) / ref, 0.0, None), 1.0 / TV_GAMMA)
        return float((w[:, None] * np.abs(pred - target)).sum() / (w.sum() * 3)), matrix, offset

    # one curve for all channels first, then every channel on its own, in smaller and smaller steps
    gamma = _three(min(np.arange(GAMMA_MIN, GAMMA_MAX + 1e-9, 0.1), key=lambda g: attempt(_three(g), np.zeros(3))[0]))
    dead = np.zeros(3)

    def cost(g, d) -> float:
        return attempt(g, d)[0] + DEAD_COST * float(d.sum())

    best = cost(gamma, dead)
    for step_g, step_d in ((0.3, 8.0), (0.1, 4.0), (0.1, 2.0), (0.04, 1.0), (0.02, 1.0)):
        for _ in range(12):
            before = best
            for values, step, low, high in ((gamma, step_g, GAMMA_MIN, GAMMA_MAX), (dead, step_d, 0.0, DEAD_MAX)):
                for k in range(3):
                    for delta in (-step, step):
                        old = values[k]
                        values[k] = min(max(old + delta, low), high)
                        now = cost(gamma, dead)
                        if now < best - 1e-9:
                            best = now
                        else:
                            values[k] = old
            if best >= before - 1e-9:
                break
    residual, matrix, offset = attempt(gamma, dead)
    return LedModel(gamma, matrix, offset, dead), residual


ADJUST_SIGMA = 0.12     # how far (in normalised colour, 0..1 per channel) a directly compared colour pulls its neighbours along
ADJUST_PRIOR = 0.08     # pull towards "no adjustment" where no compared colour is near
ADJUST_LIMIT = 1.2      # largest adjustment of a channel, as a natural logarithm of its linear light (about 3.3 times)


class LocalAdjust:
    """What the direct comparison of TV and wall found: small changes of the wanted colour around the compared colours.

    `points`: the compared colours (0..255), `logs`: the logarithm of the factor per channel in linear light. In between, the factors
    are blended smoothly, and far away from every compared colour they fade to 1."""

    def __init__(self, points, logs) -> None:
        self.points, self.logs = np.asarray(points, dtype=np.float64), np.asarray(logs, dtype=np.float64)
        if self.points.ndim != 2 or self.points.shape[1] != 3 or self.points.shape != self.logs.shape or not len(self.points):
            raise LedFitError("LED-Feinabgleich hat die falsche Form")
        if not (np.isfinite(self.points).all() and np.isfinite(self.logs).all()):
            raise LedFitError("LED-Feinabgleich enthält ungültige Zahlen")
        self.logs = np.clip(self.logs, -ADJUST_LIMIT, ADJUST_LIMIT)
        self._where = self._place(self.points)

    @staticmethod
    def _place(rgb: np.ndarray) -> np.ndarray:
        """Hue and saturation count fully, the brightness a little."""
        top = np.maximum(rgb.max(axis=1, keepdims=True), 1.0)
        return np.hstack([rgb / top, 0.3 * top / 255.0])

    def apply(self, desired: np.ndarray) -> np.ndarray:
        """Colours (n, 3) in 0..255 → the colours to ask the correction for. The largest channel stays as large as it was."""
        d = np.clip(np.atleast_2d(np.asarray(desired, dtype=np.float64)), 0.0, 255.0)
        dist = ((self._place(d)[:, None, :] - self._where[None, :, :]) ** 2).sum(axis=2)
        near = np.exp(-0.5 * dist / ADJUST_SIGMA ** 2)
        logs = near @ self.logs / (near.sum(axis=1, keepdims=True) + ADJUST_PRIOR)
        out = d * np.exp(logs / TV_GAMMA)
        return out * (d.max(axis=1) / np.maximum(out.max(axis=1), 1e-9))[:, None]

    def to_dict(self) -> dict:
        return {"points": self.points.round(1).tolist(), "logs": self.logs.round(4).tolist()}


EYE_SIGMA = 0.16        # how far (in normalised colour) a colour tuned by eye acts on its neighbours
EYE_GREEN = 1.2         # slider at +1: green shines exp(1.2) = 3.3 times as much (at -1 a 3.3th)
EYE_BLUE = 0.8          # slider at +1: so much blue light is added, as a part of the strongest channel


class EyeAdjust:
    """What the user tuned by eye (eyetune.py): per colour a shift of green and of blue, both -1..1.

    It acts on the light of the LEDs (not on the wanted colour, as `LocalAdjust` does): for yellows the blue LED is off, and a factor
    could never switch it on. At a tuned colour its own shift counts, in between they blend, far away nothing changes. The brightness of
    a colour does not matter, so a dark gold is shifted like a bright one and dark gray like white."""

    def __init__(self, points, shifts) -> None:
        self.points, self.shifts = np.asarray(points, dtype=np.float64), np.asarray(shifts, dtype=np.float64)
        if self.points.ndim != 2 or self.points.shape[1] != 3 or not len(self.points) or self.shifts.shape != (len(self.points), 2):
            raise LedFitError("LED-Abgleich nach Auge hat die falsche Form")
        if not (np.isfinite(self.points).all() and np.isfinite(self.shifts).all()):
            raise LedFitError("LED-Abgleich nach Auge enthält ungültige Zahlen")
        self.shifts = np.clip(self.shifts, -1.0, 1.0)
        self._where = self._place(self.points)

    @staticmethod
    def _place(rgb: np.ndarray) -> np.ndarray:
        return rgb / np.maximum(rgb.max(axis=1, keepdims=True), 1.0)

    def value_at(self, rgb) -> tuple[float, float]:
        """The shift of a tuned colour as it was set, of any other what it gets from its neighbours: tuning goes on from there."""
        for point, shift in zip(self.points, self.shifts):
            if np.abs(point - np.asarray(rgb, dtype=np.float64)).max() < 0.5:
                return float(shift[0]), float(shift[1])
        green, blue = self.shift_at(np.atleast_2d(np.asarray(rgb, dtype=np.float64)))[0]
        return round(float(green), 2), round(float(blue), 2)

    def shift_at(self, desired: np.ndarray) -> np.ndarray:
        d2 = ((self._place(desired)[:, None, :] - self._where[None, :, :]) ** 2).sum(axis=2)
        share = 1.0 / (d2 + 1e-4) ** 2  # nearly all of it goes to the closest one
        blend = share @ self.shifts / share.sum(axis=1, keepdims=True)
        reach = 1.0 - np.prod(1.0 - np.exp(-0.5 * d2 / EYE_SIGMA ** 2), axis=1)
        return blend * reach[:, None]

    def apply(self, desired: np.ndarray, x: np.ndarray) -> np.ndarray:
        """LED light (n, 3) in 0..1 for the desired colours → shifted; the strongest channel stays as strong as it was."""
        shift = self.shift_at(np.clip(np.atleast_2d(np.asarray(desired, dtype=np.float64)), 0.0, 255.0))
        top = x.max(axis=1)
        out = x.copy()
        out[:, 1] *= np.exp(EYE_GREEN * shift[:, 0])
        out[:, 2] = np.maximum(out[:, 2] + EYE_BLUE * shift[:, 1] * np.abs(shift[:, 1]) * top, 0.0)  # fine in the middle, wide at the ends
        return out * (top / np.maximum(out.max(axis=1), 1e-12))[:, None]

    def to_dict(self) -> dict:
        return {"points": self.points.round(1).tolist(), "shifts": self.shifts.round(3).tolist()}


class LedCorrection:
    """The inverse of a LedModel for colours: desired TV colours → LED commands."""

    def __init__(self, gamma, matrix, offset, scale: float | None = None, dead=0.0, adjust: LocalAdjust | None = None,
                 eye: EyeAdjust | None = None) -> None:
        self.gamma, self.dead = _three(gamma), _three(dead)
        self.matrix = np.asarray(matrix, dtype=np.float64)
        self.offset = np.asarray(offset, dtype=np.float64)
        self.adjust, self.eye = adjust, eye
        if self.matrix.shape != (3, 3) or self.offset.shape != (3,):
            raise LedFitError("LED-Korrektur hat die falsche Form")
        if not all(np.isfinite(v).all() for v in (self.matrix, self.offset, self.gamma, self.dead)):
            raise LedFitError("LED-Korrektur enthält ungültige Zahlen")
        if not ((self.gamma >= GAMMA_MIN) & (self.gamma <= GAMMA_MAX)).all():
            raise LedFitError("LED-Korrektur hat einen unplausiblen Gamma-Wert")
        if not ((self.dead >= 0.0) & (self.dead <= DEAD_MAX)).all():
            raise LedFitError("LED-Korrektur hat eine unplausible Anlaufschwelle")
        if abs(np.linalg.det(self.matrix)) < 1e-12:
            raise LedFitError("Die drei LED-Farben sind an der Wand nicht zu unterscheiden")
        self.inverse = np.linalg.inv(self.matrix)
        self.scale = self.neutral_white_scale() if scale is None else float(scale)
        if not self.scale > 0.0:
            raise LedFitError("Ein neutrales Weiß ist mit diesen LEDs nicht möglich")
        self._white_drive = np.maximum(self.scale * (self.inverse @ np.ones(3)), 1e-9)
        self._lead = int(np.argmax(self._white_drive))  # the channel that runs fully for white

    def neutral_white_scale(self) -> float:
        """The brightness of the brightest neutral white: the strongest LED channel at its maximum, the others as low as they must be."""
        w = self.inverse @ np.ones(3)          # LED drive for a unit white, without the offset
        c = self.inverse @ self.offset
        if not np.all(w > 0.0):
            raise LedFitError("Ein neutrales Weiß ist mit diesen LEDs nicht möglich (eine LED-Farbe müsste negativ leuchten)")
        return float(np.min((1.0 + c) / w))

    def lift(self, desired) -> np.ndarray:
        """Brightness factor (linear light, >= 1) per colour that keeps dark and medium tones as bright as without the correction:
        a gray of level m gets m on its strongest LED channel."""
        level = np.clip(np.atleast_2d(np.asarray(desired, dtype=np.float64)).max(axis=1), 1e-3, 255.0)
        k = self._lead
        plain = np.clip((level - self.dead[k]) / (255.0 - self.dead[k]), 0.0, 1.0) ** self.gamma[k]
        return np.maximum(plain / (lin(level) * self._white_drive[k]), 1.0)

    def drive(self, desired) -> np.ndarray:
        """Linear LED drive x in 0..1 for desired TV colours (n, 3) in 0..255."""
        want = self.scale * lin(np.atleast_2d(desired)) * self.lift(desired)[:, None]
        return np.clip((want - self.offset) @ self.inverse.T, 0.0, 1.0)

    def reachable(self, desired, tolerance: float = 0.02) -> np.ndarray:
        """Per colour: can the three LED colours show it? Colours more saturated than the strip's own primaries need an LED to
        shine negatively; those are clipped (the nearest the strip can do) and are not counted in the quality figure."""
        want = self.scale * lin(np.atleast_2d(desired))
        x = (want - self.offset) @ self.inverse.T
        slack = tolerance * np.maximum(x.max(axis=1, keepdims=True), 1e-9)  # relative: a dark colour is not easier to reach than a bright one
        return np.all((x >= -slack) & (x <= 1.0 + tolerance), axis=1)

    def apply(self, desired) -> np.ndarray:
        """LED commands (float, 0..255) that show the desired TV colours."""
        x = self.drive(desired)
        if self.adjust is not None:  # changes the hue only: the strongest LED channel stays as strong as it was
            tuned = self.drive(self.adjust.apply(desired))
            x = tuned * (x.max(axis=1) / np.maximum(tuned.max(axis=1), 1e-12))[:, None]
        if self.eye is not None:
            x = self.eye.apply(desired, x)
        dead = self.dead * np.clip(x / RAMP_IN, 0.0, 1.0)
        return dead + (255.0 - dead) * x ** (1.0 / self.gamma)

    def target(self, desired) -> np.ndarray:
        """The linear light the wall should show for the desired colours (without the `lift`: it is the yardstick for the hue, and
        chroma_error takes the brightness out)."""
        return self.scale * lin(np.atleast_2d(desired))

    def to_dict(self) -> dict:
        d = {"gamma": self.gamma.round(4).tolist(), "dead": self.dead.round(2).tolist(), "matrix": self.matrix.tolist(),
             "offset": self.offset.tolist(), "scale": float(self.scale)}
        if self.adjust is not None:
            d["adjust"] = self.adjust.to_dict()
        if self.eye is not None:
            d["eye"] = self.eye.to_dict()
        return d

    def with_eye(self, eye: EyeAdjust | None) -> "LedCorrection":
        return LedCorrection(self.gamma, self.matrix, self.offset, self.scale, self.dead, self.adjust, eye)

    @classmethod
    def from_dict(cls, d: dict) -> "LedCorrection":
        """Raises LedFitError (a ValueError) for something that cannot be applied."""
        try:
            adjust, eye = d.get("adjust"), d.get("eye")
            return cls(d["gamma"], d["matrix"], d["offset"], d.get("scale"), d.get("dead", 0.0),
                       LocalAdjust(adjust["points"], adjust["logs"]) if adjust else None,
                       EyeAdjust(eye["points"], eye["shifts"]) if eye else None)
        except LedFitError:
            raise
        except (KeyError, TypeError, ValueError) as e:
            raise LedFitError("LED-Korrektur ist unvollständig") from e


def correction_from_model(model: LedModel) -> LedCorrection:
    return LedCorrection(model.gamma, model.matrix, model.offset, dead=model.dead)


def chroma_error(appearance, target, scale: float) -> np.ndarray:
    """ΔE between what the wall shows and what it should show, with the brightness taken out: how far off the *colour* is.

    Both are encoded relative to `scale` (the neutral white of the strip); the appearance is first brought to the brightness of the target.
    Near black both are invisible, so they count as equal.
    """
    a = np.maximum(np.atleast_2d(np.asarray(appearance, dtype=np.float64)), 0.0)
    t = np.maximum(np.atleast_2d(np.asarray(target, dtype=np.float64)), 0.0)
    ya, yt = a @ LUMA, t @ LUMA
    floor = 1e-4 * scale
    either_dark = (ya < floor) | (yt < floor)
    both_dark = (ya < floor) & (yt < floor)
    k = np.where(either_dark, 1.0, yt / np.maximum(ya, 1e-12))
    err = delta_e(enc(np.clip(a * k[:, None] / scale, 0.0, 1.0)), enc(np.clip(t / scale, 0.0, 1.0)))
    return np.where(both_dark, 0.0, err)


# ---------------------------------------------------------------------------------------------------------------------
# The measurement: LEDs show known colours, the camera looks at the lit wall around the TV.
# ---------------------------------------------------------------------------------------------------------------------

LED_SETTLE_S = 0.8        # WLED and the camera need a moment after a new colour
LED_FRAMES = 4            # camera frames averaged per colour
HALO_EXPOSURE_FACTORS = (1, 2, 4, 8, 16, 32, 64)   # tried in this order, times the normal exposure, until the lit wall is bright enough
HALO_PEAK_MIN = 80.0      # the lit wall must reach at least this camera value (0..255) at the brightest, or the measurement is noise
HALO_CLIP = 245.0         # ... and must stay below this, or the brightest channel is cut off
HALO_MIN_PIXELS = 300     # the lit wall must be at least this many camera pixels
HALO_LEVEL = 0.35         # the measured wall is where the white LEDs add at least this fraction of the strongest light (the dim
                          # outer parts would only add quantisation noise: a dim colour changes them by less than a camera level)
TV_GROW = 1.06            # the TV area is left out of the measurement, a little larger than the screen (bezel, reflections)
VERIFY_NAMES = ("Grau 32", "Grau 64", "Grau 128", "Grau 192", "Weiß", "Rot", "Grün", "Blau", "Gelb", "Orange", "Himmelblau",
                "Pastell Rosa", "Pastell Mint", "Haut mittel", "Haut gebräunt", "Glut",
                "Zitronengelb", "Gold", "Ocker", "Kerzenlicht", "Dunkelgelb")
DIM_LEVEL = 96            # LED colours up to this value are measured with a longer exposure: the camera hardly sees them otherwise
DIM_FACTORS = (8, 4, 2)   # ... so many times longer, the longest at which nothing is cut off
COMPARE_NAMES = ("Weiß", "Grau 128", "Gelb", "Pastell Gelb", "Haut mittel", "Haut gebräunt")  # and all of the group "Gelb"
COMPARE_ROUNDS = 2        # corrections per colour in the direct comparison of TV and wall
COMPARE_NOISE = 0.5       # ΔE a colour has to gain in it: less is measurement noise and changes nothing
COMPARE_MIN = 3           # fewer compared colours are not enough for an adjustment
COMPARE_GAIN = 0.95       # its result is only kept if the second pass is at least this much better than without it
ROOM_CHANGED = "Das Raumlicht hat sich während der Messung geändert (Lampe, Sonne, Fernseher): Messung wiederholen."
SCREEN_ODD = 30.0         # ΔE between what the TV should show and what the camera sees of it: above, it is not showing the colour
MIN_GAIN = 0.9            # the correction is only taken over if the colours of the verification pass are at least this much better


def light_table(profile) -> np.ndarray:
    """(3, 256) for R, G, B: camera value → linear light, 1 = the white of the TV at the colour calibration.

    The colour profile knows the camera's real curve (from the gray ramp); a plain gamma would make dark light far too dark. Values
    above the white of the calibration continue with the gamma. The brightness kind of profile has no curve per channel."""
    v = np.arange(256, dtype=np.float64)
    if getattr(profile, "kind", "") != "channels":
        return np.tile((v / 255.0) ** TV_GAMMA, (3, 1))
    out = []
    for xs, ys in zip(profile.xs, profile.ys):
        top = max(float(xs[-1]), 1.0)
        light = (np.interp(v, xs, ys) / 255.0) ** TV_GAMMA
        out.append(np.where(v > top, (float(ys[-1]) / 255.0 * v / top) ** TV_GAMMA, light))
    return np.array(out)


def light_frame(frame: np.ndarray, table: np.ndarray) -> np.ndarray:
    """A camera picture (BGR, 0..255) in linear light (BGR)."""
    import cv2

    return cv2.LUT(frame, table[::-1].T.astype(np.float32).reshape(1, 256, 3))


def tv_area(shape, corners, grow: float = TV_GROW) -> np.ndarray:
    """Boolean image: the screen (a little grown), where the wall cannot be measured."""
    import cv2

    pts = np.asarray(corners, dtype=np.float64)
    centre = pts.mean(axis=0)
    mask = np.zeros(shape[:2], np.uint8)
    cv2.fillPoly(mask, [np.rint(centre + (pts - centre) * grow).astype(np.int32)], 1)
    return mask.astype(bool)


def halo_mask(white_lin: np.ndarray, off_lin: np.ndarray, corners) -> np.ndarray:
    """The part of the camera picture that the LEDs light: where the picture with white LEDs is brighter than the one with them off.

    The same pixels are used for every colour (the mask comes from white, the colour that lights the most of the wall), so the
    comparison between colours does not depend on where the light falls.
    """
    import cv2

    diff = (white_lin - off_lin).mean(axis=2)
    diff = cv2.GaussianBlur(diff, (0, 0), 5)
    tv = tv_area(diff.shape, corners)
    outside = diff[~tv]
    if outside.size == 0 or float(np.percentile(outside, 99.5)) <= 1e-5:
        raise LedFitError("Das Licht der LEDs ist an der Wand nicht zu sehen. Ist der Streifen angeschlossen und die WLED-Adresse richtig, "
                          "und sieht die Kamera die Wand um den TV?")
    mask = (diff > HALO_LEVEL * float(np.percentile(outside, 99.5))) & ~tv
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)).astype(bool)
    if int(mask.sum()) < HALO_MIN_PIXELS:
        raise LedFitError("Das Licht der LEDs ist an der Wand nur auf einer sehr kleinen Fläche zu sehen. Länger belichten ist nicht möglich: "
                          "den Raum abdunkeln oder die Kamera näher an den TV bringen.")
    return mask


def halo_peak(white: np.ndarray, off: np.ndarray, corners) -> tuple[float, float]:
    """(how much brighter the lit wall is with white LEDs, how bright the brightest lit pixels are), camera values 0..255, outside the TV."""
    tv = tv_area(white.shape, corners)
    diff = white.astype(np.float32).max(axis=2) - off.astype(np.float32).max(axis=2)
    top = float(np.percentile(diff[~tv], 99.5))
    return top, float(np.percentile(white.max(axis=2)[~tv], 99.5))


def judge(before, after, reachable) -> tuple[np.ndarray, np.ndarray, bool]:
    """(errors before, errors after, is the correction taken over?) for the verification colours the strip can reach.

    It is only taken over if the colours really come out better, as the verification pass measured them: a correction that looks
    good in the fit but is not better on the wall (a bad measurement, a moved lamp) must not replace the plain colours."""
    reach = np.asarray(reachable, dtype=bool)
    if not reach.any():
        raise LedFitError("Keine der Prüffarben liegt in dem, was der Streifen zeigen kann: die Messung ist unbrauchbar")
    b, a = np.asarray(before, dtype=float)[reach], np.asarray(after, dtype=float)[reach]
    return b, a, bool(a.mean() <= MIN_GAIN * b.mean())


def sensitivity(cond: dict | None, exposure_us: float, gain: float) -> float:
    """Exposure times analogue gain: how much light the camera turns into values."""
    if cond and cond.get("exposure_us"):
        return float(cond["exposure_us"]) * float(cond.get("analogue_gain") or 1.0)
    return float(exposure_us) * float(gain or 1.0)


def appearance(profile, light_rgb: np.ndarray, ratio: float) -> np.ndarray:
    """What the camera sees, as the linear light of the TV colour that looks the same to it.

    `light_rgb`: linear light (see `light_table`). `ratio`: sensitivity at the colour calibration / sensitivity now."""
    coded = 255.0 * np.maximum(np.asarray(light_rgb, dtype=np.float64) * ratio, 0.0) ** (1.0 / TV_GAMMA)
    if getattr(profile, "kind", "") == "channels":  # the curves are in the light already, the matrix is left
        return (np.maximum(coded @ profile.matrix.T, 0.0) / 255.0) ** TV_GAMMA
    return lin(profile.apply(coded[None, :])[0])


def same_brightness(colour: np.ndarray, like: np.ndarray) -> np.ndarray:
    """`colour` (linear light) at the luminance of `like`: only its hue and saturation are left."""
    return np.asarray(colour) * float(like @ LUMA) / max(float(colour @ LUMA), 1e-12)


def next_try(asked: np.ndarray, wall: np.ndarray, screen: np.ndarray, colour: np.ndarray) -> np.ndarray:
    """One step of the direct comparison: ask for more of what the wall lacks against the screen, for less of what it has too much.

    `asked`: what the correction was asked for (0..255), `wall`/`screen`: linear light, `colour`: the colour in question (0..255), whose
    largest channel the result keeps and from which it may differ by `ADJUST_LIMIT` at most."""
    w, t = same_brightness(wall, screen), np.asarray(screen, dtype=np.float64)
    floor = 0.003 * float(t.max())
    step = np.clip(np.log(np.maximum(t, floor) / np.maximum(w, floor)), -0.9, 0.9)
    start = np.maximum(np.asarray(colour, dtype=np.float64), 1e-6)
    total = TV_GAMMA * np.log(np.maximum(asked, 1e-6) / start) + step
    total -= total[int(np.argmax(start))]
    out = start * np.exp(np.clip(total, -ADJUST_LIMIT, ADJUST_LIMIT) / TV_GAMMA)
    return np.where(np.asarray(colour) > 0, out * float(start.max()) / float(out.max()), 0.0)


def run_led_calibration(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0, progress=lambda step: None) -> dict:
    """Measure the strip with the camera and store a correction. See the module docstring for the idea."""
    import contextlib
    import time

    from . import calibration
    from .colorprofile import CLIP, PATCHES, WHITE_INDEX, profile_from_dict
    from .pipeline import MAX_BOOSTED_EXPOSURE_US

    cfg = app.cfg
    if not cfg.wled_host.strip():
        raise calibration.CalibrationError("Die WLED-Adresse fehlt (Einstellungen → WLED)")
    if not app.send_enabled:
        raise calibration.CalibrationError("Das Senden an WLED ist abgeschaltet")
    if len(cfg.corners) != 4:
        raise calibration.CalibrationError("Erst die Bildschirmecken festlegen")
    if app.layout.count == 0:
        raise calibration.CalibrationError("Es sind keine LEDs eingestellt")
    if not cfg.color_profile:
        raise calibration.CalibrationError("Erst „Farben automatisch kalibrieren“: Die Kamera muss Farben richtig sehen, "
                                           "bevor sie die LEDs messen kann")
    try:
        profile = profile_from_dict(cfg.color_profile)
    except (KeyError, ValueError, TypeError):
        raise calibration.CalibrationError("Das Farbprofil ist unbrauchbar: bitte „Farben automatisch kalibrieren“ wiederholen") from None
    table = light_table(profile)
    cond = cfg.color_profile.get("conditions") or {}
    gain_now = float(getattr(cfg, "analogue_gain", 1.0) or 1.0) if cfg.camera != "usb" else 1.0
    commands = np.array([p.rgb for p in PATCHES], dtype=np.float64)
    weights = np.array([p.weight for p in PATCHES], dtype=np.float64)
    warnings: list[str] = []
    settle = max(min(0.8, settle_s), LED_SETTLE_S * 0.75)
    use_tv = bool(cfg.tv_adb_host.strip())
    if not use_tv:
        warnings.append("Ohne TV-Adresse konnte der TV nicht auf Schwarz gestellt werden: Er musste während der Messung schwarz oder aus sein.")
    session = calibration.tv_session(tv, wake_wait_s, progress) if use_tv else contextlib.nullcontext()

    def capture(n: int = LED_FRAMES) -> np.ndarray:
        return app.capture_average(n)

    def lights(rgb) -> None:
        app.set_leds(rgb)
        time.sleep(settle)

    with session:
        if use_tv:
            progress("Der TV zeigt Schwarz …")
            tv.show(calibration.PATTERN_BLACK)
            time.sleep(settle_s)
        with app.led_test():
            # 1. an exposure at which the lit wall is bright enough but not cut off
            exposure = int(cfg.exposure_us)
            chosen = None
            ladder = sorted({min(int(cfg.exposure_us * f), MAX_BOOSTED_EXPOSURE_US) for f in HALO_EXPOSURE_FACTORS})
            if not app.source.supports_controls:
                ladder = [exposure]
            top = 0.0
            for e in ladder:
                progress(f"Suche die richtige Belichtung für das Wandlicht (1/{round(1e6 / e)} s) …")
                with app.exposure_override(e):
                    lights((0, 0, 0))
                    off = capture(3)
                    lights((255, 255, 255))
                    white = capture(3)
                top, peak = halo_peak(white, off, cfg.corners)
                chosen = e
                if top >= HALO_PEAK_MIN:
                    if peak >= HALO_CLIP:
                        warnings.append("Das helle Wandlicht ist bei der kürzesten Belichtung schon an der Grenze der Kamera; "
                                        "die Helligkeit des Streifens in WLED senken, wenn das Ergebnis schlecht ist.")
                    break
            if top < HALO_PEAK_MIN:
                warnings.append(f"Das Wandlicht ist sehr schwach (nur {top:.0f} von 255 bei der längsten Belichtung): "
                                "das Ergebnis ist ungenau. Raum abdunkeln, wenn es geht.")
            exposure = int(chosen)

            def ratio(e: int) -> float:
                return sensitivity(cond, cfg.exposure_us, gain_now) / sensitivity(None, e, gain_now)

            def wall_light(frame: np.ndarray, off: np.ndarray, e: int) -> np.ndarray:
                """What the LEDs add on the wall (linear light, TV scale)."""
                diff = (light_frame(frame, table) - off)[mask]
                return appearance(profile, diff.mean(axis=0)[::-1], ratio(e))

            # 2. which part of the picture is the lit wall, and how much longer dim colours can be exposed
            with app.exposure_override(exposure):
                progress("Messe die Wand ohne LED-Licht …")
                lights((0, 0, 0))
                off_light = light_frame(capture(5), table)
                lights((255, 255, 255))
                white_light = light_frame(capture(5), table)
                try:
                    mask = halo_mask(white_light, off_light, cfg.corners)
                except LedFitError as e:
                    raise calibration.CalibrationError(str(e)) from None
                white_level = float((white_light - off_light)[mask].mean())  # the light of white LEDs: the yardstick for a change of the room light
            dim_exposure = exposure
            for factor in DIM_FACTORS if app.source.supports_controls else ():
                e = min(exposure * factor, MAX_BOOSTED_EXPOSURE_US)
                if e <= exposure:
                    continue
                with app.exposure_override(e):
                    progress(f"Suche die Belichtung für dunkle LED-Farben (1/{round(1e6 / e)} s) …")
                    lights((DIM_LEVEL,) * 3)
                    if float(np.percentile(capture(3).max(axis=2)[mask], 99.5)) < HALO_CLIP:
                        dim_exposure = e
                        break

            def measure(colours: np.ndarray, label) -> np.ndarray:
                """What the wall shows for LED commands, dim ones with the longer exposure."""
                out = np.zeros((len(colours), 3))
                dim = np.asarray(colours).max(axis=1) <= DIM_LEVEL
                groups = [(exposure, np.ones(len(colours), bool))] if dim_exposure == exposure else [(exposure, ~dim), (dim_exposure, dim)]
                count = 0
                for e, members in groups:
                    if not members.any():
                        continue
                    with app.exposure_override(e):
                        lights((0, 0, 0))
                        off = light_frame(capture(5), table)
                        for i in np.nonzero(members)[0]:
                            count += 1
                            progress(label(count, i))
                            lights(colours[i])
                            out[i] = wall_light(capture(), off, e)
                        lights((0, 0, 0))
                        change = float(np.abs((light_frame(capture(5), table) - off)[mask].mean())) * ratio(e) / ratio(exposure)
                        if change > 0.03 * white_level and ROOM_CHANGED not in warnings:
                            warnings.append(ROOM_CHANGED)
                return out

            # 3. the measurement and the fit
            shown = measure(commands, lambda n, i: f"LED-Farbe {n} von {len(PATCHES)}: {PATCHES[i].name}")
            try:
                model, residual = fit_led_model(commands, shown, weights)
                correction = correction_from_model(model)
            except LedFitError as e:
                raise calibration.CalibrationError(str(e)) from None

            # 4. TV and wall next to each other: both show the same colour, the LEDs are changed until the camera sees no difference
            def side_by_side(patch, corr: LedCorrection, rounds: int) -> dict | None:
                """Show one colour on both, and change the LEDs `rounds` times towards the screen. None when it cannot be judged."""
                colour = np.array(patch.rgb, dtype=np.float64)
                nominal = corr.target(colour)[0]
                app.set_leds((0, 0, 0))
                tv.show_color(patch.rgb)
                time.sleep(tv_settle)
                raw = calibration.measure_screen(app, 5)  # with the normal exposure: the one the colour profile was made for
                light = np.array([np.interp(raw[k], np.arange(256), table[k]) for k in range(3)])
                screen = same_brightness(appearance(profile, light, ratio(int(cfg.exposure_us))), nominal)
                if float(raw.max()) >= CLIP or float(chroma_error(screen, nominal, corr.scale)[0]) > SCREEN_ODD:
                    return None
                e = dim_exposure if colour.max() <= DIM_LEVEL else exposure
                while True:
                    with app.exposure_override(e):
                        off = light_frame(capture(5), table)  # the wall in the light of the TV alone
                        asked, found = colour, []
                        for _ in range(rounds + 1):
                            lights(np.rint(corr.apply(asked)[0]))
                            frame = capture()
                            if float(np.percentile(frame.max(axis=2)[mask], 99.5)) >= HALO_CLIP:
                                break  # the TV lights the wall too: together they are too bright for this exposure
                            wall = wall_light(frame, off, e)
                            found.append((float(chroma_error(wall, screen, corr.scale)[0]), asked))
                            asked = next_try(asked, wall, screen, colour)
                        app.set_leds((0, 0, 0))
                    if found:
                        break
                    if not app.source.supports_controls or e <= 200:
                        return None
                    e //= 2
                best = min(found, key=lambda f: f[0])
                return {"patch": patch, "first": found[0][0],
                        "asked": best[1] if best[0] < found[0][0] - COMPARE_NOISE else colour}

            compared, adjusted = [], False
            if use_tv:
                tv_settle = max(min(0.6, settle_s), settle_s * 0.7)
                # only colours the strip can show: for the others blue would be turned down to the limit, and that would spoil their neighbours
                candidates = [p for p in PATCHES if (p.group == "Gelb" or p.name in COMPARE_NAMES)
                              and correction.reachable(np.array(p.rgb, dtype=np.float64))[0]]
                first_pass = []
                for n, patch in enumerate(candidates, 1):
                    progress(f"TV und Wand im Vergleich, {n} von {len(candidates)}: {patch.name}")
                    r = side_by_side(patch, correction, COMPARE_ROUNDS)
                    if r is not None:
                        first_pass.append(r)
                if len(first_pass) >= COMPARE_MIN:
                    points = np.array([r["patch"].rgb for r in first_pass], dtype=np.float64)
                    logs = TV_GAMMA * np.log(np.maximum(np.array([r["asked"] for r in first_pass]), 1e-6) / np.maximum(points, 1e-6))
                    tuned = LedCorrection(correction.gamma, correction.matrix, correction.offset, correction.scale, correction.dead,
                                          LocalAdjust(points, np.where(points > 0, logs, 0.0)))
                    for n, r in enumerate(first_pass, 1):  # once more with the finished correction: does it really fit better?
                        progress(f"TV und Wand, Kontrolle {n} von {len(first_pass)}: {r['patch'].name}")
                        second = side_by_side(r["patch"], tuned, 0)
                        if second is not None:
                            compared.append({"name": r["patch"].name, "sent": [int(v) for v in r["patch"].rgb],
                                             "error_before": round(r["first"], 2), "error_after": round(second["first"], 2)})
                    if compared and (np.mean([p["error_after"] for p in compared])
                                     <= COMPARE_GAIN * np.mean([p["error_before"] for p in compared])):
                        correction, adjusted = tuned, True
                if len(first_pass) < len(candidates):
                    warnings.append(f"{len(candidates) - len(first_pass)} Farben ließen sich am TV und an der Wand nicht vergleichen "
                                    "(Kamera am Anschlag, oder der TV zeigte die Farbe nicht).")
                progress("Der TV zeigt Schwarz …")
                tv.show(calibration.PATTERN_BLACK)
                time.sleep(settle_s)

            # 5. look whether the corrected colours really come out right
            index = {p.name: i for i, p in enumerate(PATCHES)}
            check = [index[n] for n in VERIFY_NAMES if n in index]
            wanted = commands[check]
            target = correction.target(wanted)
            reach = correction.reachable(wanted)
            before = chroma_error(shown[check], target, correction.scale)
            sent = np.clip(np.rint(correction.apply(wanted)), 0, 255)
            after_shown = measure(sent, lambda n, i: f"Prüfung {n} von {len(check)}: {PATCHES[check[i]].name}")
            after = chroma_error(after_shown, target, correction.scale)

    white_before = shown[WHITE_INDEX]
    cast = white_before / max(float(white_before.max()), 1e-12)
    loss = 1.0 - correction.scale / max(float(white_before @ LUMA), 1e-12)
    try:
        b, a, improved = judge(before, after, reach)
    except LedFitError as e:
        raise calibration.CalibrationError(str(e)) from None
    outside = [PATCHES[i].name for i, r in zip(check, reach) if not r]
    if outside:
        warnings.append(f"{len(outside)} Prüffarben ({', '.join(outside[:4])}{', …' if len(outside) > 4 else ''}) sind kräftiger, als die "
                        "drei LED-Farben sie zeigen können. Sie werden so nah wie möglich angenähert und zählen nicht in die Bewertung.")
    summary = {
        "gamma": round(float(np.mean(model.gamma)), 2), "gammas": [round(float(v), 2) for v in model.gamma],
        "dead": [round(float(v)) for v in model.dead], "residual": round(residual, 4),
        "white_cast": [round(float(v), 3) for v in cast],           # the strip's white, as red/green/blue relative to its strongest channel
        "white_loss": round(float(loss), 3),                        # brightness given up for a neutral white (0..1)
        "mean": {"before": round(float(b.mean()), 2), "after": round(float(a.mean()), 2)},
        "max": {"before": round(float(b.max()), 2), "after": round(float(a.max()), 2)},
        "outside": outside,
        "exposure_us": exposure, "halo_pixels": int(mask.sum()), "warnings": warnings,
        "dim_exposure_us": dim_exposure,
    }
    if compared:  # the direct comparison of TV and wall
        summary["compare"] = {"used": adjusted, "count": len(compared), "patches": compared,
                              "before": round(float(np.mean([p["error_before"] for p in compared])), 2),
                              "after": round(float(np.mean([p["error_after"] for p in compared])), 2)}
    patches = [{"name": PATCHES[i].name, "sent": [int(v) for v in commands[i]],
                "wall": [round(float(v), 1) for v in enc(np.clip(shown[i] / correction.scale, 0, 1))],
                "corrected_sent": [int(v) for v in sent[k]],
                "wall_corrected": [round(float(v), 1) for v in enc(np.clip(after_shown[k] / correction.scale, 0, 1))],
                "target": [round(float(v), 1) for v in enc(np.clip(target[k] / correction.scale, 0, 1))],
                "error_before": round(float(before[k]), 2), "error_after": round(float(after[k]), 2),
                "reachable": bool(reach[k])}
               for k, i in enumerate(check)]
    result = {"applied": bool(improved), **summary, "patches": patches}
    if improved:
        import time as _t

        stored = {"version": 1, "created": round(_t.time()), **correction.to_dict(), "summary": summary, "patches": patches}
        if cfg.led_profile.get("eye"):  # what the user tuned by eye is not measured here: it stays
            stored["eye"] = cfg.led_profile["eye"]
            result["eye_kept"] = True
        app.update_config({"led_profile": stored, "led_profile_enabled": True})
    else:
        result["note"] = (f"Kein Gewinn: Farbabweichung vorher {summary['mean']['before']}, mit der Korrektur {summary['mean']['after']}. "
                          "Die Korrektur wurde nicht übernommen.")
    return result
