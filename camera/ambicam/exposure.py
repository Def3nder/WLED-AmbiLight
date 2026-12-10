"""Find the exposure time and gain that use the camera best, and check how well it sees pastel colors.

Started by a button, never automatically. With the TV showing white and black the Pi measures what the camera
makes of them and searches:

1. the **exposure time** first (longer is better than more gain: less noise), so that white lands on a target level
   without any color channel clipping. Below one refresh of the 120-Hz panel (1/120 s) any time is allowed, above it
   only whole multiples, which avoids stripes in the picture;
2. the **gain** only if the exposure alone cannot reach the target (TV too dim, or the exposure steps are too coarse).

Pastels are bright and hardly saturated: all their channels lie close together, and what the LEDs have to reproduce
is the small difference between them. At every candidate the six pastel colors are shown and the *chroma ratio*
is measured: the spread between the channels as the camera sees it, divided by what the TV sent. 1.0 is ideal, below
about 0.75 the camera sees pastels washed out. The candidate whose pastels are separated best wins; the choice is
only between white targets, so the HDR headroom stays reasonable. It is a comparison between candidates, not an
absolute quality: the exact correction of the colors is the job of the color profile.
"""

from __future__ import annotations

import dataclasses
import logging
import time

import numpy as np

from .calibration import PATTERN_BLACK, PATTERN_WHITE, CalibrationError, measure_screen, tv_session
from .colorprofile import PATCHES

log = logging.getLogger("ambicam.exposure")

PANEL_US = 1e6 / 120.0  # one refresh of the 120-Hz panel
E_MIN_US = 200
CLIP = 250.0  # a channel at or above this is treated as clipped
TARGETS = (190, 210, 230)  # white levels (of 255) that are compared; lower = more room for HDR highlights
TOLERANCE = 4.0
PASTELS = [p for p in PATCHES if p.group == "Pastell"]


def quantize_exposure(us: float, limit_us: float, unit_us: int = 100) -> int:
    """A usable exposure time: free below 1/120 s, whole multiples of it above, never longer than a frame.

    Rounded to the camera's unit (100 µs for a webcam); the cap is applied after rounding.
    """
    us = max(float(us), E_MIN_US)
    if us > PANEL_US:
        n = max(1, round(us / PANEL_US))
        us = min(n, max(int(limit_us / PANEL_US + 1e-6), 1)) * PANEL_US
    else:
        us = min(us, limit_us)
    cap = max(int(limit_us / unit_us) * unit_us, unit_us)
    return min(max(int(round(us / unit_us)) * unit_us, unit_us), cap)


class Prober:
    """Sets exposure and gain on the camera (without saving them) and measures the screen."""

    def __init__(self, app) -> None:
        self.app = app
        self.src = app.source
        self.gain_key = self.src.gain_key
        self.gmin, self.gmax = self.src.gain_range()
        cfg = app.cfg
        fps = cfg.fps if self.src.kind == "pi" else cfg.usb_fps
        self.limit_us = 1e6 / max(fps, 1)
        self.integer_gain = self.src.kind == "usb"

    def gain(self, g: float) -> float:
        g = min(max(g, self.gmin), self.gmax)
        return float(round(g)) if self.integer_gain else round(g, 3)

    def measure(self, e: int, g: float, frames: int = 5) -> np.ndarray:
        cfg = dataclasses.replace(self.app.cfg, exposure_us=int(e), **{self.gain_key: self.gain(g)})
        self.src.apply_controls(cfg)
        time.sleep(self.app.cfg.exposure_settle_s + 6 * e / 1e6)  # frames in flight still have the old settings
        return measure_screen(self.app, frames)

    def restore(self) -> None:
        self.src.apply_controls(self.app.cfg)


def search(prober: Prober, target: float, e_start: float, black: float, progress) -> dict:
    """Exposure first, then gain. Returns {exposure_us, gain, level} where level is the brightest channel of white."""
    e = quantize_exposure(e_start, prober.limit_us)
    g = prober.gain(prober.gmin)
    level = float(prober.measure(e, g).max())
    for _ in range(6):
        wanted = e * 0.5 if level >= CLIP else e * (target - black) / max(level - black, 1.0)
        new = quantize_exposure(wanted, prober.limit_us)
        if new == e or abs(level - target) <= TOLERANCE:
            break
        e = new
        progress(f"Ziel {target}: Belichtung {e / 1000:.1f} ms …")
        level = float(prober.measure(e, g).max())
    if level < target - 12 and prober.gmax > prober.gmin:
        # exposure alone is not enough (TV dim, or only coarse steps above 1/120 s): raise the gain, bisecting
        lo, hi = g, prober.gain(prober.gmax)
        progress(f"Ziel {target}: Verstärkung …")
        top = float(prober.measure(e, hi).max())
        if top <= target:
            g, level = hi, top
        else:
            best = (abs(level - target), g, level)
            for _ in range(7):
                mid = prober.gain((lo + hi) / 2)
                if mid in (lo, hi):
                    break
                got = float(prober.measure(e, mid).max())
                if abs(got - target) < best[0]:
                    best = (abs(got - target), mid, got)
                if got >= target:
                    hi = mid
                else:
                    lo = mid
                if abs(got - target) <= TOLERANCE:
                    break
            _, g, level = best
    return {"exposure_us": int(e), "gain": g, "level": level}


def pastel_measure(app, tv, white: np.ndarray, black: np.ndarray, settle_s: float) -> list[dict]:
    """Show every pastel color and compare what the camera sees with what was sent."""
    out = []
    span = np.maximum(white - black, 1.0)
    for patch in PASTELS:
        tv.show_color(patch.rgb)
        time.sleep(settle_s)
        raw = measure_screen(app, 4)
        norm = np.clip((raw - black) * 255.0 / span, 0, 255)
        sent_chroma = max(patch.rgb) - min(patch.rgb)
        out.append({"name": patch.name, "sent": list(patch.rgb),
                    "measured": [round(float(v), 1) for v in raw], "normalized": [round(float(v), 1) for v in norm],
                    "chroma_ratio": round(float((norm.max() - norm.min()) / max(sent_chroma, 1)), 3),
                    "clipped": bool(raw.max() >= CLIP)})
    return out


def mean_ratio(pastel: list[dict]) -> float:
    return round(float(np.mean([p["chroma_ratio"] for p in pastel])), 3)


def pastel_advice(ratio: float) -> str:
    if ratio >= 0.9:
        return "Pastelltöne werden gut getrennt."
    if ratio >= 0.75:
        return "Pastelltöne werden brauchbar getrennt. Die Farbkalibrierung gleicht den Rest aus."
    return ("Die Kamera sieht Pastelltöne blass: Die Kanäle liegen zu dicht beieinander. Mögliche Ursachen: Raumlicht, "
            "das sich im Bildschirm spiegelt (Raum abdunkeln), Farbsättigung oder dynamischer Kontrast des TV, "
            "Farbverarbeitung der Kamera. Danach „Farben automatisch kalibrieren“ ausführen, das korrigiert "
            "Pastelltöne gezielt.")


def run_exposure_optimization(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0,
                              progress=lambda step: None) -> dict:
    src = app.source
    if not src.supports_controls or not src.gain_key or src.gain_range() is None:
        raise CalibrationError("Diese Kamera lässt sich nicht einstellen")
    if len(app.cfg.corners) != 4:
        raise CalibrationError("Erst die Bildschirmecken festlegen")
    cfg0 = app.cfg
    key = src.gain_key
    previous = {"exposure_us": cfg0.exposure_us, key: getattr(cfg0, key)}
    prober = Prober(app)
    candidates: list[dict] = []
    with app.holding_leds(), tv_session(tv, wake_wait_s, progress):
        try:
            progress("Schwarzes Bild …")
            tv.show(PATTERN_BLACK)
            time.sleep(settle_s)
            black0 = float(measure_screen(app, 5).max())
            tv.show(PATTERN_WHITE)
            time.sleep(settle_s)
            e_start = cfg0.exposure_us
            for target in TARGETS:
                found = search(prober, target, e_start, black0, progress)
                e_start = found["exposure_us"]
                white = prober.measure(found["exposure_us"], found["gain"], 6)
                progress(f"Ziel {target}: Schwarz und Pastelle messen …")
                tv.show(PATTERN_BLACK)
                time.sleep(settle_s)
                black = measure_screen(app, 6)
                pastel = pastel_measure(app, tv, white, black, max(min(0.6, settle_s), settle_s * 0.7))
                clipped = bool(white.max() >= CLIP or any(p["clipped"] for p in pastel))
                candidates.append({"target": target, "exposure_us": found["exposure_us"], "gain": found["gain"],
                                   "white": [round(float(v), 1) for v in white],
                                   "black": [round(float(v), 1) for v in black],
                                   "range": round(float(white.max() - black.max()), 1), "clipped": clipped,
                                   "pastel_ratio": mean_ratio(pastel), "pastel": pastel})
                tv.show(PATTERN_WHITE)
                time.sleep(settle_s)
        finally:
            prober.restore()

    usable = [c for c in candidates if not c["clipped"]]
    if not usable:
        raise CalibrationError("Das Bild ist selbst bei der kürzesten Belichtung und der kleinsten Verstärkung "
                               "überstrahlt: TV-Helligkeit für die Kalibrierung senken oder einen Graufilter vor "
                               "das Objektiv setzen.")
    best = max(c["pastel_ratio"] for c in usable)
    chosen = min((c for c in usable if c["pastel_ratio"] >= best - 0.03), key=lambda c: c["target"])
    app.update_config({"exposure_us": chosen["exposure_us"], key: chosen["gain"]})

    warnings: list[str] = []
    lo, hi = src.gain_range()
    if chosen["gain"] > lo + 0.5 * (hi - lo):
        warnings.append("Hohe Verstärkung nötig: Der TV ist für die Kamera zu dunkel. Mehr Raumlicht aus dem Bild "
                        "nehmen oder die TV-Helligkeit erhöhen.")
    if chosen["range"] < 120:
        warnings.append("Der Unterschied zwischen Schwarz und Weiß ist klein. Raumlicht (Spiegelungen) prüfen.")
    if len(usable) < len(candidates):
        warnings.append("Bei höheren Zielwerten war das Bild überstrahlt und wurde nicht berücksichtigt.")
    if app.cfg.color_profile:
        warnings.append("Die Kamera-Einstellungen haben sich geändert: „Farben automatisch kalibrieren“ erneut "
                        "ausführen, das bestehende Farbprofil passt nicht mehr genau.")
    return {"applied": True, "previous": previous, "chosen": {k: chosen[k] for k in
                                                              ("target", "exposure_us", "gain", "white", "black", "range")},
            "candidates": [{k: c[k] for k in ("target", "exposure_us", "gain", "range", "clipped", "pastel_ratio")}
                           for c in candidates],
            "pastel": chosen["pastel"], "pastel_ratio": chosen["pastel_ratio"],
            "advice": pastel_advice(chosen["pastel_ratio"]), "warnings": warnings}


def run_pastel_check(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0, progress=lambda step: None) -> dict:
    """Measure only: show the pastels and report how well the camera separates them. Changes no setting."""
    if len(app.cfg.corners) != 4:
        raise CalibrationError("Erst die Bildschirmecken festlegen")
    with app.holding_leds(), tv_session(tv, wake_wait_s, progress):
        progress("Schwarzes und weißes Bild …")
        tv.show(PATTERN_BLACK)
        time.sleep(settle_s)
        black = measure_screen(app, 6)
        tv.show(PATTERN_WHITE)
        time.sleep(settle_s)
        white = measure_screen(app, 6)
        if float((white - black).max()) < 30:
            raise CalibrationError("Kaum Unterschied zwischen Weiß und Schwarz – Belichtung prüfen")
        progress("Pastelltöne messen …")
        pastel = pastel_measure(app, tv, white, black, max(min(0.6, settle_s), settle_s * 0.7))
    ratio = mean_ratio(pastel)
    clipped = bool(white.max() >= CLIP or any(p["clipped"] for p in pastel))
    warnings = []
    if clipped:
        warnings.append("Das Bild ist überstrahlt: Pastelltöne lassen sich so nicht trennen. „Belichtung & Verstärkung "
                        "optimieren“ ausführen oder eine kürzere Belichtungszeit wählen.")
    return {"pastel": pastel, "pastel_ratio": ratio, "clipped": clipped, "warnings": warnings,
            "advice": ("Die Messung sagt nichts aus, solange das Bild überstrahlt ist (kein Kanal hat noch Spielraum)."
                       if clipped else pastel_advice(ratio)),
            "white": [round(float(v), 1) for v in white], "black": [round(float(v), 1) for v in black]}
