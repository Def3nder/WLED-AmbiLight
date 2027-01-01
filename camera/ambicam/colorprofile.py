"""Color profile: what the camera sees → what the TV was actually sending.

The Pi shows known reference colors on the TV and measures what the camera makes of them
(see calibration.run_color_calibration). From the pairs (sent, measured) this module fits

  1. one monotone curve per color channel from the gray ramp (undoes the camera's tone curve,
     exposure and black level in one step), then
  2. a 3×3 matrix on top, fitted on all patches (undoes color crosstalk and the camera's
     different color primaries), skin tones and pastels weighted higher, with a small pull
     towards "no change" so that measurement noise cannot produce wild matrices.

A second model is fitted next to it for cameras whose tone mapping lifts every pixel by a gain that depends on the
brightness of the *pixel* (the sensor HDR of the Camera Module 3 does that: dark things are lifted a lot, bright ones hardly):

  1. the pixel's brightness (luminance in linear light) is mapped back through the table the gray ramp gives (camera
     brightness → TV brightness) and all three channels are scaled by the same factor, then
  2. the same 3×3 matrix as above.

Both are fitted, the one that predicts the left-out patches better is kept (`report["model"]`).

The honest quality measure is leave-one-out: every patch is left out once, the profile is
fitted on the others and has to predict the one that was left out. Only that figure is reported
as "after". All errors are ΔE76 in CIELAB, computed on the sRGB values as the TV was driven.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Patch:
    name: str
    group: str
    rgb: tuple[int, int, int]
    weight: float = 1.0


def _build_patches() -> tuple[Patch, ...]:
    out: list[Patch] = []
    # the gray ramp is dense at the dark end (8, 16, 24, 32): that is where the camera's black level, its noise and the leaking
    # backlight of the TV decide what a dark scene looks like, and a profile that only knows 16 there has to guess below it
    for v in (0, 8, 16, 24, 32, 48, 64, 96, 128, 160, 192, 224, 255):
        out.append(Patch("Schwarz" if v == 0 else "Weiß" if v == 255 else f"Grau {v}", "Grau", (v, v, v)))
    out += [
        Patch("Rot", "Grundfarbe", (255, 0, 0)), Patch("Grün", "Grundfarbe", (0, 255, 0)),
        Patch("Blau", "Grundfarbe", (0, 0, 255)), Patch("Cyan", "Grundfarbe", (0, 255, 255)),
        Patch("Magenta", "Grundfarbe", (255, 0, 255)), Patch("Gelb", "Grundfarbe", (255, 255, 0)),
        Patch("Dunkelrot", "Dunkel", (128, 0, 0)), Patch("Dunkelgrün", "Dunkel", (0, 128, 0)),
        Patch("Dunkelblau", "Dunkel", (0, 0, 128)), Patch("Orange", "Dunkel", (255, 128, 0)),
        Patch("Himmelblau", "Natur", (115, 170, 230)), Patch("Blattgrün", "Natur", (90, 140, 70)),
    ]
    out += [Patch(n, "Pastell", rgb, 1.5) for n, rgb in (
        ("Pastell Rosa", (255, 182, 193)), ("Pastell Hellblau", (173, 216, 230)),
        ("Pastell Mint", (152, 255, 152)), ("Pastell Flieder", (200, 162, 200)),
        ("Pastell Pfirsich", (255, 218, 185)), ("Pastell Gelb", (255, 250, 170)))]
    out += [Patch(n, "Haut", rgb, 2.0) for n, rgb in (
        ("Haut sehr hell", (255, 219, 172)), ("Haut rosig", (240, 200, 180)),
        ("Haut hell", (241, 194, 125)), ("Haut mittel", (224, 172, 105)),
        ("Haut gebräunt", (198, 134, 66)), ("Haut dunkel", (141, 85, 36)),
        ("Haut sehr dunkel", (92, 56, 30)))]
    # dark scenes (a fire at night, a dark room): colors a film shows for most of its time, but measured far too rarely by
    # the brighter reference colors above. Weighted up, because the dark end is where the profile is weakest.
    out += [Patch(n, "Nacht", rgb, 1.5) for n, rgb in (
        ("Glut hell", (150, 70, 15)), ("Glut", (96, 44, 10)), ("Glut dunkel", (56, 24, 6)),
        ("Braun dunkel", (64, 40, 24)), ("Rot tief", (72, 10, 10)), ("Nachtblau", (16, 28, 64)),
        ("Waldgrün", (16, 56, 28)), ("Violett dunkel", (56, 24, 72)))]
    # yellows, from lemon to olive and from cream to dark gold: common in films (lamps, sand, wood, autumn), easily seen when they
    # are off, and with a single pure yellow above hardly measured. (New colors go to the end: stored measurements keep their order.)
    out += [Patch(n, "Gelb", rgb, 1.5) for n, rgb in (
        ("Zitronengelb", (255, 240, 40)), ("Sonnengelb", (255, 215, 0)), ("Bernstein", (255, 190, 0)),
        ("Gold", (230, 180, 40)), ("Maisgelb", (250, 215, 95)), ("Ocker", (190, 140, 50)),
        ("Oliv", (120, 115, 40)), ("Gelbgrün", (195, 225, 60)), ("Creme", (255, 245, 215)),
        ("Kerzenlicht", (255, 200, 110)), ("Strohgelb", (225, 205, 135)), ("Sand", (205, 185, 145)),
        ("Dunkelgelb", (130, 110, 10)), ("Goldbraun", (75, 60, 15)))]
    return tuple(out)


PATCHES = _build_patches()
GRAY = [i for i, p in enumerate(PATCHES) if p.group == "Grau"]
WHITE_INDEX = GRAY[-1]

_SRGB_TO_XYZ = np.array([[0.4124564, 0.3575761, 0.1804375],
                         [0.2126729, 0.7151522, 0.0721750],
                         [0.0193339, 0.1191920, 0.9503041]])
_WHITE = np.array([0.95047, 1.0, 1.08883])


def srgb_to_lab(rgb) -> np.ndarray:
    c = np.clip(np.asarray(rgb, dtype=np.float64), 0, 255) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = (lin @ _SRGB_TO_XYZ.T) / _WHITE
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16.0 / 116.0)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], axis=-1)


def delta_e(a, b) -> np.ndarray:
    """ΔE76 between two sRGB colors (0..255)."""
    return np.linalg.norm(srgb_to_lab(a) - srgb_to_lab(b), axis=-1)


CLIP = 245.0  # a camera value this high may be cut off: what the TV sent can no longer be told apart from the value alone
_GAMMA = 2.2
_LUMA = np.array([0.2126, 0.7152, 0.0722])


def _lin(v) -> np.ndarray:
    return (np.clip(np.asarray(v, dtype=np.float64), 0, 255) / 255.0) ** _GAMMA


def _enc(v) -> np.ndarray:
    return 255.0 * np.clip(v, 0, None) ** (1.0 / _GAMMA)


class BrightnessProfile:
    """Brightness table followed by a 3×3 matrix: camera RGB (0..255) → TV RGB (0..255).

    The table maps the pixel's luminance (linear light) from what the camera shows to what the TV was showing, and every channel
    of the pixel is scaled by the same factor (that is what a tone mapping that works on the pixel's brightness does)."""

    kind = "brightness"

    def __init__(self, cam_y: np.ndarray, tv_y: np.ndarray, matrix: np.ndarray) -> None:
        self.cam_y, self.tv_y, self.matrix = np.asarray(cam_y, float), np.asarray(tv_y, float), np.asarray(matrix, float)

    def stage1(self, rgb) -> np.ndarray:
        """The brightness table alone (0..255 in, 0..255 out)."""
        x = np.atleast_2d(np.asarray(rgb, dtype=np.float64))
        lin = _lin(x)
        y = lin @ _LUMA
        ratio = np.interp(y, self.cam_y, self.tv_y) / np.maximum(y, 1e-9)
        return _enc(lin * ratio[:, None])

    def apply(self, rgb) -> np.ndarray:
        return np.clip(self.stage1(rgb) @ self.matrix.T, 0.0, 255.0)

    def to_dict(self) -> dict:
        return {"model": self.kind, "table": [self.cam_y.round(6).tolist(), self.tv_y.round(6).tolist()],
                "matrix": self.matrix.round(5).tolist()}

    @classmethod
    def from_dict(cls, d: dict) -> "BrightnessProfile":
        """Raises ValueError for a profile that cannot be applied."""
        table, matrix = np.asarray(d["table"], dtype=np.float64), np.asarray(d["matrix"], dtype=np.float64)
        if table.ndim != 2 or table.shape[0] != 2 or table.shape[1] < 2 or matrix.shape != (3, 3):
            raise ValueError("Farbprofil hat die falsche Form")
        if not (np.isfinite(table).all() and np.isfinite(matrix).all()) or np.any(np.diff(table[0]) <= 0):
            raise ValueError("Farbprofil enthält ungültige Zahlen")
        return cls(table[0], table[1], matrix)


def profile_from_dict(d: dict):
    """The profile as it was stored: the older per-channel kind, or the brightness kind (`"model": "brightness"`)."""
    return BrightnessProfile.from_dict(d) if d.get("model") == BrightnessProfile.kind else ColorProfile.from_dict(d)


class ColorProfile:
    """Per-channel curves followed by a 3×3 matrix: camera RGB (0..255) → TV RGB (0..255)."""

    kind = "channels"

    def __init__(self, xs: np.ndarray, ys: np.ndarray, matrix: np.ndarray) -> None:
        self.xs, self.ys, self.matrix = np.asarray(xs, float), np.asarray(ys, float), np.asarray(matrix, float)

    def apply(self, rgb) -> np.ndarray:
        x = np.atleast_2d(np.asarray(rgb, dtype=np.float64))
        lin = np.stack([np.interp(x[:, c], self.xs[c], self.ys[c]) for c in range(3)], axis=1)
        return np.clip(lin @ self.matrix.T, 0.0, 255.0)

    def to_dict(self) -> dict:
        return {"xs": self.xs.round(3).tolist(), "ys": self.ys.round(3).tolist(),
                "matrix": self.matrix.round(5).tolist()}

    @classmethod
    def from_dict(cls, d: dict) -> "ColorProfile":
        """Raises ValueError for a profile that cannot be applied (wrong shapes, too few points, not finite)."""
        xs, ys, matrix = (np.asarray(d[k], dtype=np.float64) for k in ("xs", "ys", "matrix"))
        if xs.ndim != 2 or xs.shape[0] != 3 or xs.shape[1] < 2 or xs.shape != ys.shape or matrix.shape != (3, 3):
            raise ValueError("Farbprofil hat die falsche Form")
        if not (np.isfinite(xs).all() and np.isfinite(ys).all() and np.isfinite(matrix).all()):
            raise ValueError("Farbprofil enthält ungültige Zahlen")
        return cls(xs, ys, matrix)


def _fit(sent: np.ndarray, meas: np.ndarray, weights: np.ndarray, exclude: int | None = None) -> ColorProfile:
    ramp = sorted((i for i in GRAY if i != exclude), key=lambda i: sent[i, 0])
    ys_one = sent[ramp, 0]
    xs, ys = [], []
    for c in range(3):
        x = np.maximum.accumulate(meas[ramp, c])  # noise must not bend the curve backwards
        xs.append(x + np.arange(len(x)) * 1e-3)  # strictly increasing for interp
        ys.append(ys_one)
    curves = ColorProfile(np.array(xs), np.array(ys), np.eye(3))
    keep = [i for i in range(len(sent)) if i != exclude]
    lin = curves.apply(meas[keep])
    w = weights[keep][:, None]
    ltl = lin.T @ (w * lin)
    lam = 1e-3 * np.trace(ltl) / 3.0
    matrix_t = np.linalg.solve(ltl + lam * np.eye(3), lin.T @ (w * sent[keep]) + lam * np.eye(3))
    return ColorProfile(curves.xs, curves.ys, matrix_t.T)


def _fit_brightness(sent: np.ndarray, meas: np.ndarray, weights: np.ndarray, exclude: int | None = None) -> BrightnessProfile:
    ramp = sorted((i for i in GRAY if i != exclude), key=lambda i: sent[i, 0])
    cam_y = np.maximum.accumulate(_lin(meas[ramp]) @ _LUMA)  # noise must not bend the table backwards
    cam_y = cam_y + np.arange(len(cam_y)) * 1e-6  # strictly increasing for interp
    tv_y = _lin(sent[ramp, 0])
    table = BrightnessProfile(cam_y, tv_y, np.eye(3))
    keep = [i for i in range(len(sent)) if i != exclude]
    stage1 = table.stage1(meas[keep])
    # a camera value at its limit says "at least this bright": such a patch must not pull the matrix around
    w = weights[keep] * (meas[keep].max(axis=1) < CLIP)
    w = w[:, None]
    ltl = stage1.T @ (w * stage1)
    lam = 1e-3 * max(np.trace(ltl), 1.0) / 3.0
    matrix_t = np.linalg.solve(ltl + lam * np.eye(3), stage1.T @ (w * sent[keep]) + lam * np.eye(3))
    return BrightnessProfile(cam_y, tv_y, matrix_t.T)


def _held_out(fit, sent: np.ndarray, meas: np.ndarray, weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(fitted on everything, predicted for each patch from the others) of one model."""
    profile = fit(sent, meas, weights)
    fitted = profile.apply(meas)
    held_out = fitted.copy()
    for i in range(len(sent)):
        if i in (GRAY[0], GRAY[-1]):
            continue  # the two end points define the curves; they cannot be predicted from the others
        held_out[i] = fit(sent, meas, weights, exclude=i).apply(meas[i:i + 1])[0]
    return profile, fitted, held_out


def build_profile(measured, patches: tuple[Patch, ...] = PATCHES) -> tuple[ColorProfile | None, dict]:
    """Fit the profile; `measured` is the camera RGB of every patch, in patch order.

    Returns (profile or None, report). The profile is None when it would not help.
    """
    sent = np.array([p.rgb for p in patches], dtype=np.float64)
    meas = np.asarray(measured, dtype=np.float64)
    if meas.shape != sent.shape:
        raise ValueError("Zu wenige Messwerte")
    weights = np.array([p.weight for p in patches])
    black, white = meas[GRAY[0]], meas[GRAY[-1]]
    if float((white - black).min()) < 30.0:
        raise ValueError("Zu wenig Unterschied zwischen Schwarz und Weiß – Belichtung oder Verstärkung erhöhen")
    warnings: list[str] = []
    if float(white.max()) > 250.0:
        warnings.append("Weiß ist überbelichtet – Verstärkung auf das Minimum und/oder eine kürzere Belichtungszeit wählen, dann erneut kalibrieren")

    before = np.clip((meas - black) * (255.0 / np.maximum(white - black, 1.0)), 0, 255)
    candidates = {}
    for kind, fit in (("channels", _fit), ("brightness", _fit_brightness)):
        try:
            candidates[kind] = _held_out(fit, sent, meas, weights)
        except np.linalg.LinAlgError:
            continue
    errors = {kind: delta_e(c[2], sent) for kind, c in candidates.items()}
    # the simple model wins a tie: the brightness model has to be clearly better to be preferred
    kind = "channels" if "brightness" not in errors or errors["brightness"].mean() > 0.95 * errors["channels"].mean() else "brightness"
    profile, fitted, held_out = candidates[kind]
    err_before, err_after = delta_e(before, sent), errors[kind]
    clipped = [p.name for i, p in enumerate(patches) if p.group != "Grau" and meas[i].max() >= CLIP]
    if len(clipped) >= 3:
        warnings.append(f"Bei {len(clipped)} Farben ({', '.join(clipped[:4])}{', …' if len(clipped) > 4 else ''}) ist ein Kanal der Kamera am Anschlag: "
                        "was der TV dort gesendet hat, lässt sich nicht mehr erkennen. Eine kürzere Belichtung wählen, dann erneut kalibrieren")

    def stats(mask) -> dict:
        m = np.array(mask)
        return {"before": round(float(err_before[m].mean()), 2), "after": round(float(err_after[m].mean()), 2)}

    groups = {g: stats([p.group == g for p in patches]) for g in dict.fromkeys(p.group for p in patches)}
    worst = np.argsort(-err_after)[:3]
    report = {
        "model": kind, "models": {k: round(float(e.mean()), 2) for k, e in errors.items()},
        "mean": stats([True] * len(patches)),
        "max": {"before": round(float(err_before.max()), 2), "after": round(float(err_after.max()), 2)},
        "groups": groups,
        "worst": [{"name": patches[i].name, "error": round(float(err_after[i]), 2)} for i in worst],
        "warnings": warnings,
        "patches": [{
            "name": p.name, "group": p.group, "sent": list(p.rgb),
            "measured": [round(float(v), 1) for v in meas[i]],
            "corrected": [round(float(v), 1) for v in fitted[i]],
            "error_before": round(float(err_before[i]), 2), "error_after": round(float(err_after[i]), 2),
        } for i, p in enumerate(patches)],
    }
    report["improved"] = report["mean"]["after"] < 0.9 * report["mean"]["before"]
    if float(np.abs(profile.matrix).max()) > 3.0:
        report["improved"] = False
        warnings.append("Farbmatrix unplausibel (extreme Werte) – Messung wiederholen")
    return (profile if report["improved"] else None), report


def make_stored(profile: ColorProfile, report: dict, conditions: dict | None = None) -> dict:
    """What goes into config.json: the profile plus the table the web UI shows, and the camera settings it was measured with
    (`conditions`, see profilecheck.py): the profile is only valid for them."""
    summary = {k: report[k] for k in ("mean", "max", "groups", "worst", "warnings", "model", "models") if k in report}
    stored = {"version": 1, "created": round(time.time()), **profile.to_dict(), "summary": summary,
              "patches": report["patches"]}
    if conditions:
        stored["conditions"] = conditions
    return stored
