"""LED calibration: what the LED strip really shows on the wall, and what it has to be told to show the right colour.

The strip is not neutral: its white is tinted, its three colours are not the primaries of the TV, the brightness does not follow
the value linearly, and the wall adds its own colour. The camera sees the lit wall around the TV (the "halo"), so the strip can be
measured the same way as the TV: show known colours, measure, fit.

Model (what the camera sees of the wall for a command `c` = (r, g, b) in 0..255, in linear light, white of the TV = 1):

    x = (c / 255) ** gamma                    how much each LED channel really shines (WLED and the LEDs are not linear)
    appearance = M @ x + b                    the three LED colours as the wall shows them (M), and what stays (b)

LED light adds up, so a 3×3 matrix and one curve describe it with few numbers (a table of 46 measured colours is plenty).
The measurement is the light the LEDs ADD (the picture with the LEDs off is taken off), so `b` is fitted as 0: a free offset would
only soak up measurement noise, and then dark colours could not be reached.

Correction (what to send for a colour `d` that should be shown, 0..255 as the TV would send it):

    want = scale * (d / 255) ** 2.2           the colour in linear light, scaled to the brightest NEUTRAL white the strip can make
    x = M⁻¹ @ (want - b), clipped to 0..1     colours outside what the three LED colours reach are clipped
    command = 255 * x ** (1 / gamma)

    lift = max(1, (m / 255) ** gamma / (m / 255) ** 2.2)     with m = the largest channel of d; `want` is multiplied by it

Without the lift a strip with a flatter curve than the TV's (gamma below 2.2) would get far smaller values than without the correction
(gray 64 → 23): right in theory, but the ambient light then nearly disappears in dark scenes. With it a gray of level m is sent with
its strongest channel at m, as without the correction. It is one factor for all three channels in linear light, so the colour on the
wall stays the corrected one; only the brightness changes. Full level (m = 255) is not changed, and nothing is ever made darker.

`scale` is chosen so that white (255, 255, 255) comes out neutral with the strongest LED channel at its maximum: a strip whose white
is bluish gives up some brightness in the blue (and green) to get a white that is white.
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


@dataclass(frozen=True)
class LedModel:
    gamma: float
    matrix: np.ndarray   # (3, 3): column k = how the wall shows LED channel k at full power
    offset: np.ndarray   # (3,)

    def appearance(self, commands) -> np.ndarray:
        """Linear light the wall shows for LED commands (n, 3) in 0..255."""
        x = (np.clip(np.atleast_2d(np.asarray(commands, dtype=np.float64)), 0.0, 255.0) / 255.0) ** self.gamma
        return x @ self.matrix.T + self.offset


def _solve(x: np.ndarray, appearance: np.ndarray, weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    w = np.sqrt(weights)[:, None]
    coef, *_ = np.linalg.lstsq(x * w, appearance * w, rcond=None)
    return coef.T, np.zeros(3)


def fit_led_model(commands, appearance, weights=None) -> tuple[LedModel, float]:
    """Fit gamma, the matrix and the offset to measured (command, appearance) pairs. Returns (model, residual).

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

    def attempt(gamma: float) -> tuple[float, np.ndarray, np.ndarray]:
        x = (np.clip(cmd, 0.0, 255.0) / 255.0) ** gamma
        matrix, offset = _solve(x, app, w)
        pred = np.power(np.clip((x @ matrix.T + offset) / ref, 0.0, None), 1.0 / TV_GAMMA)
        return float((w[:, None] * np.abs(pred - target)).sum() / (w.sum() * 3)), matrix, offset

    grid = np.arange(GAMMA_MIN, GAMMA_MAX + 1e-9, 0.1)
    best = min(grid, key=lambda g: attempt(float(g))[0])
    fine = np.arange(max(GAMMA_MIN, best - 0.1), min(GAMMA_MAX, best + 0.1) + 1e-9, 0.02)
    best = float(min(fine, key=lambda g: attempt(float(g))[0]))
    residual, matrix, offset = attempt(best)
    return LedModel(best, matrix, offset), residual


class LedCorrection:
    """The inverse of a LedModel for colours: desired TV colours → LED commands."""

    def __init__(self, gamma: float, matrix, offset, scale: float | None = None) -> None:
        self.gamma = float(gamma)
        self.matrix = np.asarray(matrix, dtype=np.float64)
        self.offset = np.asarray(offset, dtype=np.float64)
        if self.matrix.shape != (3, 3) or self.offset.shape != (3,):
            raise LedFitError("LED-Korrektur hat die falsche Form")
        if not (np.isfinite(self.matrix).all() and np.isfinite(self.offset).all() and np.isfinite(self.gamma)):
            raise LedFitError("LED-Korrektur enthält ungültige Zahlen")
        if not GAMMA_MIN <= self.gamma <= GAMMA_MAX:
            raise LedFitError("LED-Korrektur hat einen unplausiblen Gamma-Wert")
        if abs(np.linalg.det(self.matrix)) < 1e-12:
            raise LedFitError("Die drei LED-Farben sind an der Wand nicht zu unterscheiden")
        self.inverse = np.linalg.inv(self.matrix)
        self.scale = self.neutral_white_scale() if scale is None else float(scale)
        if not self.scale > 0.0:
            raise LedFitError("Ein neutrales Weiß ist mit diesen LEDs nicht möglich")

    def neutral_white_scale(self) -> float:
        """The brightness of the brightest neutral white: the strongest LED channel at its maximum, the others as low as they must be."""
        w = self.inverse @ np.ones(3)          # LED drive for a unit white, without the offset
        c = self.inverse @ self.offset
        if not np.all(w > 0.0):
            raise LedFitError("Ein neutrales Weiß ist mit diesen LEDs nicht möglich (eine LED-Farbe müsste negativ leuchten)")
        return float(np.min((1.0 + c) / w))

    def lift(self, desired) -> np.ndarray:
        """Brightness factor (linear light, >= 1) per colour that keeps dark and medium tones as bright as without the correction."""
        d = np.atleast_2d(np.asarray(desired, dtype=np.float64))
        level = np.clip(d.max(axis=1), 1e-3, 255.0) / 255.0  # (not 0: black stays black anyway, its light is 0)
        return np.maximum(level ** (self.gamma - TV_GAMMA), 1.0)

    def drive(self, desired) -> np.ndarray:
        """Linear LED drive x in 0..1 for desired TV colours (n, 3) in 0..255."""
        want = self.scale * lin(np.atleast_2d(desired)) * self.lift(desired)[:, None]
        return np.clip((want - self.offset) @ self.inverse.T, 0.0, 1.0)

    def reachable(self, desired, tolerance: float = 0.02) -> np.ndarray:
        """Per colour: can the three LED colours show it? Colours more saturated than the strip's own primaries need an LED to
        shine negatively; those are clipped (the nearest the strip can do) and are not counted in the quality figure."""
        want = self.scale * lin(np.atleast_2d(desired))
        x = (want - self.offset) @ self.inverse.T
        return np.all((x >= -tolerance) & (x <= 1.0 + tolerance), axis=1)

    def apply(self, desired) -> np.ndarray:
        """LED commands (float, 0..255) that show the desired TV colours."""
        return 255.0 * self.drive(desired) ** (1.0 / self.gamma)

    def target(self, desired) -> np.ndarray:
        """The linear light the wall should show for the desired colours (without the `lift`: it is the yardstick for the hue, and
        chroma_error takes the brightness out)."""
        return self.scale * lin(np.atleast_2d(desired))

    def to_dict(self) -> dict:
        return {"gamma": round(self.gamma, 4), "matrix": self.matrix.tolist(), "offset": self.offset.tolist(),
                "scale": float(self.scale)}

    @classmethod
    def from_dict(cls, d: dict) -> "LedCorrection":
        """Raises LedFitError (a ValueError) for something that cannot be applied."""
        try:
            return cls(d["gamma"], d["matrix"], d["offset"], d.get("scale"))
        except (KeyError, TypeError) as e:
            raise LedFitError("LED-Korrektur ist unvollständig") from e


def correction_from_model(model: LedModel) -> LedCorrection:
    return LedCorrection(model.gamma, model.matrix, model.offset)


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
                "Pastell Rosa", "Pastell Mint", "Haut mittel", "Haut gebräunt", "Glut")
MIN_GAIN = 0.9            # the correction is only taken over if the colours of the verification pass are at least this much better


_LIN_TABLE = ((np.arange(256) / 255.0) ** TV_GAMMA).astype(np.float32)


def _lin_frame(frame: np.ndarray) -> np.ndarray:
    return _LIN_TABLE[frame]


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


def appearance(profile, lin_diff_rgb: np.ndarray, ratio: float) -> np.ndarray:
    """What the wall shows, as the linear light of the TV colour that looks the same to the camera.

    `lin_diff_rgb`: the light the LEDs add, in the camera's linear values (RGB) at the exposure used for the measurement.
    `ratio`: sensitivity at the colour calibration / sensitivity now: that brings the values to what the colour profile knows.
    """
    cal = np.maximum(np.asarray(lin_diff_rgb, dtype=np.float64) * ratio, 0.0)
    raw = 255.0 * cal ** (1.0 / TV_GAMMA)
    return lin(profile.apply(raw[None, :])[0])


def run_led_calibration(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0, progress=lambda step: None) -> dict:
    """Measure the strip with the camera and store a correction. See the module docstring for the idea."""
    import contextlib
    import time

    from . import calibration
    from .colorprofile import PATCHES, WHITE_INDEX, profile_from_dict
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
            ratio = sensitivity(cond, cfg.exposure_us, gain_now) / sensitivity(None, exposure, gain_now)

            # 2. the measurement, all at that one exposure
            with app.exposure_override(exposure):
                progress("Messe die Wand ohne LED-Licht …")
                lights((0, 0, 0))
                off_lin = _lin_frame(capture(5))
                lights((255, 255, 255))
                white_lin = _lin_frame(capture(5))
                try:
                    mask = halo_mask(white_lin, off_lin, cfg.corners)
                except LedFitError as e:
                    raise calibration.CalibrationError(str(e)) from None
                white_level = float((white_lin - off_lin)[mask].mean())  # the light of white LEDs on the wall, camera-linear: the yardstick for drift

                def halo(rgb) -> np.ndarray:
                    """What the wall shows for one LED colour (linear light, TV scale)."""
                    lights(rgb)
                    diff = (_lin_frame(capture()) - off_lin)[mask]
                    return appearance(profile, diff.mean(axis=0)[::-1], ratio)

                shown = []
                for n, patch in enumerate(PATCHES, 1):
                    progress(f"LED-Farbe {n} von {len(PATCHES)}: {patch.name}")
                    shown.append(halo(patch.rgb))
                shown = np.array(shown)

                lights((0, 0, 0))
                drift = float(np.abs((_lin_frame(capture(5)) - off_lin)[mask].mean()))
                if drift > 0.03 * white_level:
                    warnings.append("Das Raumlicht hat sich während der Messung geändert (Lampe, Sonne, Fernseher): Messung wiederholen.")

                # 3. fit, and look whether the corrected colours really come out right
                try:
                    model, residual = fit_led_model(commands, shown, weights)
                    correction = correction_from_model(model)
                except LedFitError as e:
                    raise calibration.CalibrationError(str(e)) from None
                index = {p.name: i for i, p in enumerate(PATCHES)}
                check = [index[n] for n in VERIFY_NAMES if n in index]
                wanted = commands[check]
                target = correction.target(wanted)
                reach = correction.reachable(wanted)
                before = chroma_error(shown[check], target, correction.scale)
                sent = np.clip(np.rint(correction.apply(wanted)), 0, 255)
                after_shown = []
                for k, i in enumerate(check):
                    progress(f"Prüfung {k + 1} von {len(check)}: {PATCHES[i].name}")
                    after_shown.append(halo(sent[k]))
                after = chroma_error(np.array(after_shown), target, correction.scale)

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
        "gamma": round(model.gamma, 2), "residual": round(residual, 4),
        "white_cast": [round(float(v), 3) for v in cast],           # the strip's white, as red/green/blue relative to its strongest channel
        "white_loss": round(float(loss), 3),                        # brightness given up for a neutral white (0..1)
        "mean": {"before": round(float(b.mean()), 2), "after": round(float(a.mean()), 2)},
        "max": {"before": round(float(b.max()), 2), "after": round(float(a.max()), 2)},
        "outside": outside,
        "exposure_us": exposure, "halo_pixels": int(mask.sum()), "warnings": warnings,
    }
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
        app.update_config({"led_profile": stored, "led_profile_enabled": True})
    else:
        result["note"] = (f"Kein Gewinn: Farbabweichung vorher {summary['mean']['before']}, mit der Korrektur {summary['mean']['after']}. "
                          "Die Korrektur wurde nicht übernommen.")
    return result
