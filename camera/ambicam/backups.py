"""Dated backups of the calibration (corners, black/white, colour gains, colour profile).

Every time the calibration file is about to be replaced, the state that is replaced is kept in `config.backups/` next to the
settings, named after the local date and time (2026-12-15_22-41-07.json). A new calibration can therefore never destroy a good
one: the old one is restored from the page (the restore itself is backed up too, so it can be undone).

Rules (so that the folder stays useful and small):
  * a replaced colour profile is always kept;
  * other changes (corners moved, black/white measured again) are kept only if the last backup is older than `MIN_GAP_S`,
    so that dragging a corner does not produce a backup per pixel;
  * nothing is kept for a calibration that was empty anyway;
  * at most `KEEP` backups, the oldest are removed.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time

log = logging.getLogger("ambicam.backups")

KEEP = 60
MIN_GAP_S = 600
NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(_\d+)?\.json$")
CALIBRATION_FILE_KEYS = ("corners", "black_level_rgb", "white_gains_rgb", "colour_gains", "color_profile", "led_profile")


def backups_dir(config_path: str) -> str:
    """config.json → config.backups"""
    root, _ = os.path.splitext(config_path)
    return f"{root}.backups"


def _names(folder: str) -> list[str]:
    try:
        return sorted(n for n in os.listdir(folder) if NAME_RE.match(n))
    except OSError:
        return []


def _write(path: str, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _worth_keeping(old: dict) -> bool:
    return bool(old.get("color_profile")) or bool(old.get("led_profile")) or bool(old.get("corners"))


def make_backup(config_path: str, old: dict, new: dict, now: float | None = None) -> str | None:
    """Keep `old` (the calibration that is about to be replaced by `new`). Returns the file name, or None if nothing was kept."""
    if not _worth_keeping(old):
        return None
    profile_replaced = any(old.get(k) and old.get(k) != new.get(k) for k in ("color_profile", "led_profile"))
    folder = backups_dir(config_path)
    names = _names(folder)
    now = time.time() if now is None else now
    if not profile_replaced and names:
        try:
            last = os.path.getmtime(os.path.join(folder, names[-1]))
        except OSError:
            last = 0.0
        if now - last < MIN_GAP_S:
            return None
    os.makedirs(folder, exist_ok=True)
    stem = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(now))
    name, n = f"{stem}.json", 1
    while os.path.exists(os.path.join(folder, name)):
        n += 1
        name = f"{stem}_{n}.json"
    reason = "Farbprofil ersetzt" if profile_replaced else "Kalibrierung geändert"
    if profile_replaced and not new.get("color_profile"):
        reason = "Farbprofil gelöscht"
    if profile_replaced and old.get("color_profile") == new.get("color_profile"):  # only the LED correction changed
        reason = "LED-Korrektur gelöscht" if not new.get("led_profile") else "LED-Korrektur ersetzt"
    doc = {"version": 1, "saved": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), "reason": reason,
           "calibration": {k: old[k] for k in CALIBRATION_FILE_KEYS if k in old}}
    path = os.path.join(folder, name)
    _write(path, json.dumps(doc, indent=2, ensure_ascii=False))
    os.utime(path, (now, now))
    for stale in _names(folder)[:-KEEP]:
        try:
            os.unlink(os.path.join(folder, stale))
        except OSError:
            pass
    log.info("Sicherung der Kalibrierung angelegt: %s (%s)", name, reason)
    return name


def _conditions_text(cond: dict | None) -> str:
    if not cond:
        return ""
    text = f"1/{round(1e6 / max(float(cond.get('exposure_us') or 1), 1.0))} s"
    if cond.get("analogue_gain"):
        text += f", Verstärkung {float(cond['analogue_gain']):.2f}"
    if cond.get("sensor_hdr"):
        text += ", Sensor-HDR"
    return text


def list_backups(config_path: str) -> list[dict]:
    """The backups, newest first, with what the page shows."""
    folder = backups_dir(config_path)
    out = []
    for name in reversed(_names(folder)):
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                doc = json.load(f)
            cal = doc["calibration"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        profile = cal.get("color_profile") or {}
        mean = (profile.get("summary") or {}).get("mean") or {}
        out.append({"name": name, "saved": doc.get("saved", ""), "reason": doc.get("reason", ""),
                    "has_profile": bool(profile), "created": profile.get("created"),
                    "mean_after": mean.get("after"), "camera": _conditions_text(profile.get("conditions")),
                    "has_corners": bool(cal.get("corners"))})
    return out


def read_backup(config_path: str, name: str) -> dict:
    """The calibration stored in a backup. Raises ValueError for a bad name, KeyError if it does not exist."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValueError("Ungültiger Name der Sicherung")
    path = os.path.join(backups_dir(config_path), name)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        cal = doc["calibration"]
    except FileNotFoundError:
        raise KeyError("Diese Sicherung gibt es nicht (mehr)") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("Die Sicherung ist unlesbar") from None
    if not isinstance(cal, dict):
        raise ValueError("Die Sicherung ist unlesbar")
    return cal


def restore_changes(cfg, calibration: dict) -> tuple[dict, list[str]]:
    """What to apply to bring a backup back: its calibration, and the camera settings its colour profile was measured with
    (the profile is only valid for them). Returns (changes, notes)."""
    changes = {k: calibration[k] for k in CALIBRATION_FILE_KEYS if k in calibration}
    if calibration.get("led_profile"):
        changes["led_profile_enabled"] = True
    notes: list[str] = []
    profile = calibration.get("color_profile") or {}
    if profile:
        changes["color_profile_enabled"] = True
    cond = profile.get("conditions") or {}
    if cond:
        if cond.get("camera") == cfg.camera:
            keys = (("usb_gain", "usb_white_balance_k") if cfg.camera == "usb" else ("analogue_gain", "sensor_hdr"))
            if cond.get("exposure_us"):
                changes["exposure_us"] = cond["exposure_us"]
            for k in keys:
                if k in cond:
                    changes[k] = cond[k]
            if "colour_gains" in cond and cfg.camera != "usb":
                changes.setdefault("colour_gains", cond["colour_gains"])
        else:
            notes.append("Das Profil wurde mit einer anderen Kamera gemessen (" + str(cond.get("camera")) +
                         "): die Kamera-Einstellungen blieben unverändert.")
    elif profile:
        notes.append("Das Profil kennt seine Kamera-Einstellungen nicht: sie blieben unverändert.")
    return changes, notes
