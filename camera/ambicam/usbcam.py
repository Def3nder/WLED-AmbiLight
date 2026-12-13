"""USB webcam (UVC) with fixed settings, driven through `v4l2-ctl` (package v4l-utils, preinstalled on Raspberry Pi OS).

A webcam normally regulates exposure, white balance and brightness by itself. For an ambilight that is
wrong: dark film scenes would be brightened and the colors would drift. This source switches the automatics
off and pins the values; whatever a particular camera does not offer is skipped and reported (a C310 has
no focus control, for example).

Linux only. Elsewhere (or without v4l2-ctl) the camera still delivers frames, with its automatics on,
and the web UI says so.
"""

from __future__ import annotations

import os
import re
import subprocess

import cv2
import numpy as np

from .config import Config
from .sources import FrameSource
from .stderrfilter import shared as stderr_filter

_CTRL = re.compile(r"^\s*(\w+)\s+0x[0-9a-fA-F]+\s+\((\w+)\)\s*:\s*(.*)$")
_PAIR = re.compile(r"(\w+)=(-?\d+)")

# UVC auto_exposure menu: 1 = manual (the other values are shutter/aperture priority or auto)
MANUAL_EXPOSURE = 1
IS_WINDOWS = os.name == "nt"  # a constant, so that tests can exercise both code paths
# controls that change colors or sharpness inside the camera: pinned to the camera's own default
PINNED_TO_DEFAULT = ("brightness", "contrast", "saturation", "sharpness", "backlight_compensation")


def run_v4l2(*args: str) -> tuple[int, str]:
    """Run v4l2-ctl; (returncode, stdout+stderr). 127 when the program does not exist."""
    try:
        r = subprocess.run(["v4l2-ctl", *args], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        return 127, "v4l2-ctl nicht gefunden"
    except subprocess.TimeoutExpired:
        return 124, "v4l2-ctl antwortet nicht"
    return r.returncode, (r.stdout + r.stderr)


def parse_controls(text: str) -> dict[str, dict]:
    """`v4l2-ctl --list-ctrls` → {name: {type, min, max, step, default, value, inactive}}."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        m = _CTRL.match(line)
        if not m:
            continue
        name, kind, rest = m.groups()
        info: dict = {"type": kind, "inactive": "inactive" in rest}
        info.update({k: int(v) for k, v in _PAIR.findall(rest)})
        out[name] = info
    return out


def parse_devices(text: str) -> list[tuple[str, str, list[str]]]:
    """`v4l2-ctl --list-devices` → [(name, bus, [device nodes])]."""
    blocks: list[tuple[str, str, list[str]]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            m = re.match(r"^(.*?)\s*\(([^)]*)\):?\s*$", line.strip())
            blocks.append((m.group(1), m.group(2), []) if m else (line.strip(" :"), "", []))
        elif blocks and line.strip().startswith("/dev/video"):
            blocks[-1][2].append(line.strip())
    return blocks


def find_usb_device(run=run_v4l2) -> str:
    """First video node of the first USB camera (the Pi's own codec/ISP devices sit on the platform bus)."""
    code, text = run("--list-devices")
    if code == 127:
        raise RuntimeError("v4l2-ctl fehlt – auf dem Pi: sudo apt install v4l-utils")
    for _name, bus, nodes in parse_devices(text):
        if bus.startswith("usb-") and nodes:
            return nodes[0]
    raise RuntimeError("Keine USB-Kamera gefunden. `v4l2-ctl --list-devices` zeigt, was erkannt wird; "
                       "bei Bedarf --source usb:/dev/video0 angeben.")


class UsbCameraSource(FrameSource):
    supports_controls = True
    kind = "usb"
    gain_key = "usb_gain"

    def gain_range(self) -> tuple[float, float]:
        info = self._controls().get("gain", {})
        return float(info.get("min", 0)), float(info.get("max", 255))

    can_power_down = True
    cap = None  # None while the camera is switched off

    def __init__(self, cfg: Config, device: str | None = None, run=run_v4l2, filter_stderr: bool = True) -> None:
        self.run = run
        self._notes: list[str] = []
        if device is None:
            device = "0" if IS_WINDOWS else find_usb_device(run)
        self.device = device
        # libjpeg prints "Corrupt JPEG data" for every disturbed frame straight to the terminal; filter and count it
        self._filtering = filter_stderr
        if filter_stderr:
            stderr_filter.install()
        self._open(cfg)

    def _open(self, cfg: Config) -> None:
        self._notes = []
        device = self.device
        if IS_WINDOWS:  # no v4l2: open by index; the controls cannot be set
            self.cap = cv2.VideoCapture(int(device) if device.isdigit() else 0, cv2.CAP_DSHOW)
        else:
            self.cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        if not self.cap.isOpened():
            raise RuntimeError(f"USB-Kamera {device} lässt sich nicht öffnen (belegt? Rechte? "
                               "Benutzer in der Gruppe „video“?)")
        # MJPEG is the only way a webcam delivers 720p at 30 fps over USB 2. If the stream is disturbed
        # ("Corrupt JPEG data"), YUYV avoids the compression, at 10 fps for 720p or 30 fps for 640×480.
        self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*cfg.usb_format))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.usb_width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.usb_height)
        self.cap.set(cv2.CAP_PROP_FPS, cfg.usb_fps)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # always the newest frame, not a queue of old ones
        self.apply_controls(cfg)
        got = (int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        if got != (0, 0) and got != (cfg.usb_width, cfg.usb_height):
            self._notes.append(f"Die Kamera liefert {got[0]}×{got[1]} statt {cfg.usb_width}×{cfg.usb_height}. "
                              "Gespeicherte Bildschirmecken gelten für die Bildgröße, mit der sie gesetzt wurden.")
        fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 0)
        if 0 < fps < 0.8 * cfg.usb_fps:  # e.g. a C310 delivers 1280×720 uncompressed (YUYV) at only 7.5 fps
            self._notes.append(f"Die Kamera liefert nur {fps:g} statt {cfg.usb_fps} Bildern pro Sekunde. "
                              "Kleinere Bildgröße oder Format MJPG wählen (v4l2-ctl --list-formats-ext zeigt, was geht).")

    @property
    def notes(self) -> list[str]:
        """What could not be set, plus how disturbed the stream currently is."""
        broken = stderr_filter.count_last(60) if self._filtering else 0
        if not broken:
            return list(self._notes)
        return [*self._notes, f"{broken} beschädigte JPEG-Bilder in der letzten Minute (die Warnung im Terminal "
                              "ist ausgeblendet). Die Verbindung ist gestört: kurzes Kabel, kein Hub, andere Bildgröße "
                              "oder Format YUYV probieren."]

    # --- controls ---------------------------------------------------------------------------

    def _controls(self) -> dict[str, dict]:
        code, text = self.run("-d", self.device, "--list-ctrls")
        return parse_controls(text) if code == 0 else {}

    def _set(self, name: str, value: int) -> bool:
        code, _ = self.run("-d", self.device, f"--set-ctrl={name}={int(value)}")
        return code == 0

    @staticmethod
    def _fit(info: dict, value: int) -> int:
        """Clamp to the camera's range and snap to its step."""
        lo, hi, step = info.get("min", value), info.get("max", value), max(info.get("step", 1), 1)
        value = min(max(int(value), lo), hi)
        return lo + round((value - lo) / step) * step

    def apply_controls(self, cfg: Config) -> None:
        if self.cap is None:
            return  # switched off: the settings are applied when it is switched on again
        notes: list[str] = []
        ctrls = self._controls()
        if not ctrls:
            self._notes = ["Die Kamera-Regler lassen sich nicht setzen (v4l2-ctl fehlt oder die Kamera meldet keine). "
                          "Die Kamera arbeitet mit ihrer Automatik – Farben und Helligkeit schwanken. "
                          "Auf dem Pi: sudo apt install v4l-utils"]
            return

        def collect(plan: list[tuple[str, int, str]]) -> dict[str, int]:
            wanted: dict[str, int] = {}
            for name, value, label in plan:
                info = ctrls.get(name)
                if info is None:
                    notes.append(f"{label}: nicht einstellbar (diese Kamera hat keinen Regler „{name}“)")
                    continue
                wanted[name] = self._fit(info, value) if info["type"] in ("int", "int64") else int(value)
            return wanted

        # 1. switch the automatics off first: some values only become settable afterwards
        plan = [("auto_exposure", MANUAL_EXPOSURE, "Manuelle Belichtung"),
                ("white_balance_automatic", 0, "Manueller Weißabgleich"),
                # fixed frame rate - unless the exposure is longer than a frame (corner detection): then the camera
                # has to be allowed to slow down, otherwise it caps the exposure at one frame
                ("exposure_dynamic_framerate", 1 if cfg.exposure_us > 1e6 / max(cfg.usb_fps, 1) else 0, "Bildrate"),
                ("power_line_frequency", 1 if cfg.mains_hz == 50 else 2, "Netzfrequenz")]
        if "focus_automatic_continuous" in ctrls:
            plan.append(("focus_automatic_continuous", 0, "Autofokus aus"))
        modes = collect(plan)
        for name, value in modes.items():
            if not self._set(name, value):
                notes.append(f"„{name}“ ließ sich nicht auf {value} setzen")
        ctrls = self._controls() or ctrls  # ranges are now active

        # 2. fixed values; image-processing controls go back to the camera's own defaults
        plan = [("exposure_time_absolute", round(cfg.exposure_us / 100.0), "Belichtungszeit"),  # unit: 100 µs
                ("gain", cfg.usb_gain, "Verstärkung"),
                ("white_balance_temperature", cfg.usb_white_balance_k, "Farbtemperatur")]
        values = collect(plan)
        for name in PINNED_TO_DEFAULT:
            if name in ctrls and "default" in ctrls[name]:
                values[name] = ctrls[name]["default"]
        for name, value in values.items():
            if not self._set(name, value):
                notes.append(f"„{name}“ ließ sich nicht auf {value} setzen")
        if "focus_absolute" not in ctrls and "focus_automatic_continuous" not in ctrls:
            notes.append("Kein Fokusregler: Fixfokus. Bei 4 m Abstand ist das meist scharf genug.")

        # 3. read back what the camera really took over
        now = self._controls()
        for name, value in {**modes, **values}.items():
            got = now.get(name, {}).get("value")
            if got is not None and got != value:
                notes.append(f"„{name}“: gewünscht {value}, die Kamera hat {got} übernommen")
        self._notes = notes

    # --- frames --------------------------------------------------------------------------------

    def read(self) -> np.ndarray | None:
        if self.cap is None:
            return None
        ok, frame = self.cap.read()
        return frame if ok else None

    def power_down(self) -> None:
        cap, self.cap = self.cap, None
        if cap is not None:
            cap.release()  # the device is free again and the camera's LED goes out

    def power_up(self, cfg: Config) -> None:
        if self.cap is None:
            self._open(cfg)

    def close(self) -> None:
        self.power_down()
        if self._filtering:
            stderr_filter.remove()
