"""Sensor HDR of the Raspberry Pi Camera Module 3 (IMX708).

The sensor can merge a long and a short exposure on the chip. That is the `wide_dynamic_range` control of its V4L2 sub-device
(`/dev/v4l-subdevN`); it is switched with `v4l2-ctl`, and it has to be switched BEFORE the camera is opened (libcamera/Picamera2
read the sensor modes when they start). In this mode the sensor only offers its 2304 x 1296 mode, and the frame rate is lower.

This module only does the switching, carefully:

* The sub-device is found by asking each `/dev/v4l-subdev*` for its controls; none of them having `wide_dynamic_range` (another
  camera) is an answer, not an error.
* While the camera is open the control is "grabbed" (locked): `v4l2-ctl -l` shows `flags=grabbed, modify-layout, ...`. It can only
  be changed while no program has the camera open, which is why it is switched before the camera opens. If it is locked anyway
  (somebody else has the camera), nothing is attempted and that is said in words.
* Whatever goes wrong (no `v4l2-ctl`, no permission, a sensor that does not take it) is reported in words and never raises: the
  camera then simply runs in its normal mode.
* HDR is switched off again when the camera is released, but only if we switched it on. And when HDR is NOT wanted but the sensor
  was left in HDR mode (a crash, another program), it is switched off: normal mode is what a normal setting must give.

The three outside things (running a program, finding devices, finding `v4l2-ctl`) can be replaced, for tests.
"""

from __future__ import annotations

import glob
import re
import shutil
import subprocess
from typing import Callable

CONTROL = "wide_dynamic_range"


class SensorHdr:
    def __init__(self, run: Callable = subprocess.run, find_devices: Callable = glob.glob,
                 which: Callable = shutil.which, timeout: float = 5.0) -> None:
        self._run, self._find_devices, self._which, self._timeout = run, find_devices, which, timeout
        self.device: str | None = None      # the sub-device with the control, once found
        self.enabled_by_us = False
        self.problem = ""                   # the last thing that went wrong, in words

    # ------------------------------------------------------------------ v4l2-ctl
    def _v4l2(self, *args: str):
        """Run `v4l2-ctl`; the CompletedProcess, or None when it cannot be run at all (the reason is in `problem`)."""
        if not self._which("v4l2-ctl"):
            self.problem = "v4l2-ctl fehlt (auf dem Pi: sudo apt install v4l-utils)"
            return None
        try:
            return self._run(["v4l2-ctl", *args], capture_output=True, text=True, timeout=self._timeout)
        except subprocess.TimeoutExpired:
            self.problem = "v4l2-ctl antwortet nicht (Zeitüberschreitung)"
        except OSError as e:
            self.problem = f"v4l2-ctl lässt sich nicht starten: {e}"
        return None

    def find(self) -> str | None:
        """The sub-device that has the control (cached once found)."""
        if self.device:
            return self.device
        devices = sorted(self._find_devices("/dev/v4l-subdev*"))
        for dev in devices:
            out = self._v4l2("-d", dev, "-l")
            if out is None:
                return None  # the tool itself is the problem (and says so in `problem`)
            if out.returncode == 0 and CONTROL in (out.stdout or ""):
                self.device = dev
                return dev
        if not devices:
            self.problem = "Keine Sensor-Geräte (/dev/v4l-subdev*) gefunden: ist die Kamera angeschlossen und erkannt?"
        else:
            self.problem = ("Diese Kamera hat keinen Sensor-HDR-Modus (an keinem Sensor-Gerät gibt es den Regler „wide_dynamic_range“; "
                            "ihn hat die Camera Module 3).")
        return None

    def read(self) -> int | None:
        """The current value (0 or 1) of the control, None if it cannot be read."""
        if not self.device:
            return None
        out = self._v4l2("-d", self.device, "-C", CONTROL)
        if out is None or out.returncode != 0:
            return None
        m = re.search(rf"{CONTROL}\s*[:=]\s*(\d+)", out.stdout or "")
        return int(m.group(1)) if m else None

    def is_grabbed(self) -> bool:
        """Is the control locked right now (the camera is open in some program)? Asked every time: it changes."""
        if not self.device:
            return False
        out = self._v4l2("-d", self.device, "-l")
        if out is None or out.returncode != 0:
            return False
        for line in (out.stdout or "").splitlines():
            if CONTROL in line:
                return "grabbed" in line.split("flags=", 1)[-1] if "flags=" in line else False
        return False

    def _set(self, value: int) -> bool:
        out = self._v4l2("-d", self.device, "--set-ctrl", f"{CONTROL}={value}")
        if out is None:
            return False
        if out.returncode != 0:
            detail = ((out.stderr or out.stdout or "").strip().splitlines() or ["unbekannter Fehler"])[0][:140]
            self.problem = f"{CONTROL}={value} ließ sich nicht setzen: {detail}"
            return False
        return True

    # ------------------------------------------------------------------ what the camera calls
    def apply(self, want: bool) -> dict:
        """Bring the sensor to the wanted mode, before the camera is opened. Returns the state for the web page:
        {"requested", "active", "device", "note"}; `note` says why it is not as requested."""
        state = {"requested": bool(want), "active": False, "device": None, "note": ""}
        self.problem = ""
        dev = self.find()
        if dev is None:
            if want:
                state["note"] = self.problem
            return state
        state["device"] = dev
        current = self.read()
        if self.is_grabbed() and (current == 1) != bool(want):
            # nothing to change at all if it is as wanted; but if it would have to change and is locked: the camera is in use
            if want:
                state["note"] = ("Der HDR-Regler ist gesperrt, weil die Kamera gerade in einem Programm geöffnet ist. Er lässt sich nur "
                                 "bei geschlossener Kamera ändern; ein anderes Programm (z. B. rpicam) benutzt sie.")
            state["active"] = current == 1
            return state
        if want:
            if current != 1:
                if not self._set(1):
                    state["note"] = self.problem
                    return state
                self.enabled_by_us = True
                current = self.read()
            state["active"] = current == 1
            if not state["active"]:
                state["note"] = "Der Sensor hat den HDR-Modus nicht übernommen" + (
                    " (er ließ sich nicht zurücklesen)." if current is None else ".")
        elif current == 1:  # left on by a crash or another program: normal mode is what a normal setting has to give
            if self._set(0):
                self.enabled_by_us = False
        return state

    def release(self) -> None:
        """Back to the normal mode, if it was us who switched HDR on. Call after the camera is closed."""
        if self.enabled_by_us and self.device:
            self._set(0)
        self.enabled_by_us = False
