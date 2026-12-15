"""Does the color profile still fit the way the camera is set now?

The profile maps what the camera sees to the colors the TV sent. It is only valid for the camera settings it was measured
with: with twice the exposure every raw value is larger, and the profile reads it as a brighter color (the dark ones most:
the black of the screen suddenly looks like gray). So the profile remembers the settings of its calibration (`conditions`),
and this module compares them with the current ones, tells what differs, and can even out a difference of exposure.
"""

from __future__ import annotations

import numpy as np

EXPOSURE_TOLERANCE = 1.15  # a difference of the sensitivity (exposure x analogue gain) up to this factor counts as the same
GAIN_TOLERANCE = 1.10      # the same for the red/blue gains of the white balance and for the USB gain
GAMMA = 2.2                # the camera's picture is about gamma-encoded: a factor of light is a factor^(1/2.2) in the values


def capture_conditions(cfg) -> dict:
    """The camera settings that decide what the camera makes of a color (stored with the profile)."""
    cond: dict = {"camera": cfg.camera, "exposure_us": int(cfg.exposure_us)}
    if cfg.camera == "usb":
        cond.update(usb_gain=int(cfg.usb_gain), usb_white_balance_k=int(cfg.usb_white_balance_k))
    else:
        cond.update(analogue_gain=float(cfg.analogue_gain), colour_gains=[float(g) for g in cfg.colour_gains],
                    sensor_hdr=bool(cfg.sensor_hdr))
    return cond


def _sensitivity(cond: dict) -> float:
    """How much light the sensor turns into values: exposure time times the analogue gain."""
    return float(cond["exposure_us"]) * float(cond.get("analogue_gain") or 1.0)


def _shutter(us: float) -> str:
    return f"1/{round(1e6 / max(float(us), 1.0))} s"


def _describe(cond: dict) -> str:
    gain = cond.get("analogue_gain")
    return _shutter(cond["exposure_us"]) + (f", Verstärkung {float(gain):.2f}" if gain else "")


def profile_black(stored: dict) -> np.ndarray:
    """The camera RGB of the black patch the profile was built with (0, 0, 0 when it is not in the table)."""
    for patch in stored.get("patches") or []:
        if patch.get("name") == "Schwarz" and len(patch.get("measured", [])) == 3:
            return np.asarray(patch["measured"], dtype=np.float64)
    return np.zeros(3)


def check_profile(cfg) -> dict:
    """`state`: none (no profile) | unknown (it does not know its settings) | ok | mismatch; `messages`: what differs;
    `ratio`: how much more light the sensor gets now than at the calibration (None when unknown)."""
    stored = cfg.color_profile
    if not stored:
        return {"state": "none", "messages": [], "ratio": None}
    cond = stored.get("conditions")
    source = "gespeichert"
    if not cond:
        if cfg.profile_exposure_us > 0:
            cond = {"camera": cfg.camera, "exposure_us": int(cfg.profile_exposure_us)}
            if cfg.camera != "usb":
                cond["analogue_gain"] = float(cfg.analogue_gain)  # not known: assume the exposure was the only thing that changed
            source = "eingetragen"
        else:
            return {"state": "unknown", "ratio": None, "messages": [
                "Das Profil kennt seine Belichtung nicht (es ist älter als diese Prüfung). Nach der nächsten Farbkalibrierung "
                "merkt es sie sich; bis dahin lässt sich unter „Farben“ die Belichtung eintragen, bei der es entstand."]}
    now = capture_conditions(cfg)
    messages: list[str] = []
    if cond.get("camera") not in (None, now["camera"]):
        messages.append(f"Das Profil wurde mit einer anderen Kamera gemessen ({cond['camera']}, jetzt {now['camera']}).")
    ratio = _sensitivity(now) / max(_sensitivity(cond), 1e-9)
    if ratio > EXPOSURE_TOLERANCE or ratio < 1.0 / EXPOSURE_TOLERANCE:
        more = f"{ratio:.1f}× so viel Licht" if ratio > 1 else f"{1.0 / ratio:.1f}× weniger Licht"
        messages.append(f"Belichtung: Das Profil wurde bei {_describe(cond)} ({source}) gemessen, jetzt läuft die Kamera mit "
                        f"{_describe(now)} – {more}. Das Profil liest die Werte dadurch zu hell, besonders die dunklen.")
    if bool(cond.get("sensor_hdr", False)) != bool(now.get("sensor_hdr", False)):
        was = "an" if cond.get("sensor_hdr") else "aus"
        messages.append(f"Sensor-HDR war beim Profil {was}, jetzt ist er {'aus' if was == 'an' else 'an'}: die Kamera zeichnet "
                        "dann mit einer ganz anderen Tonkurve, das Profil passt nicht mehr.")
    for name, label in (("colour_gains", "Kamera-Weißabgleich (Rot/Blau)"),):
        a, b = cond.get(name), now.get(name)
        if a and b and any(max(x, y) / max(min(x, y), 1e-9) > GAIN_TOLERANCE for x, y in zip(a, b)):
            messages.append(f"{label} hat sich geändert: beim Profil {[round(x, 2) for x in a]}, jetzt {[round(y, 2) for y in b]}.")
    for name, label in (("usb_gain", "USB-Verstärkung"), ("usb_white_balance_k", "Farbtemperatur")):
        a, b = cond.get(name), now.get(name)
        if a and b and max(a, b) / max(min(a, b), 1e-9) > GAIN_TOLERANCE:
            messages.append(f"{label} hat sich geändert: beim Profil {a}, jetzt {b}.")
    return {"state": "mismatch" if messages else "ok", "messages": messages, "ratio": ratio}


def exposure_scale(check: dict) -> float:
    """Factor for the raw camera values that brings them to what they would have been at the calibration (an
    approximation: the camera's tone curve is only assumed to be a gamma). 1.0 when nothing is known."""
    ratio = check.get("ratio")
    if not ratio or ratio <= 0:
        return 1.0
    return float(np.clip((1.0 / ratio) ** (1.0 / GAMMA), 0.1, 10.0))
