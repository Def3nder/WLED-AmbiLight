"""Tuning by eye: the TV shows a colour, the strip shows the same one, and the user moves two sliders until the wall fits for them.

The camera does not see LED light as the eye does: LEDs shine in narrow bands, so a wall that fits the screen for the camera can look
too orange to a person. No measurement with this camera can tell. What the eye says is stored with the LED correction (`eye`, see
ledcal.EyeAdjust) and acts around the tuned colours only.

The session runs in a thread of its own, because the TV and the strip have to be held for as long as the user looks. Everything else that
measures is locked out meanwhile (it counts as a running calibration), and it ends by itself when nobody touches it for a while.
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np

from . import calibration
from .colorprofile import PATCHES
from .ledcal import EyeAdjust, LedCorrection, LedFitError

log = logging.getLogger("ambicam.eyetune")

COLOURS = ("Gold", "Bernstein", "Kerzenlicht", "Haut mittel", "Weiß", "Creme", "Pastell Hellblau", "Pastell Rosa", "Pastell Flieder")
IDLE_S = 900.0  # without a touch for so long the session ends and nothing is saved


class EyeTuning:
    def __init__(self, app) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self.active = False
        self.colours: list[dict] = []
        self.index = 0
        self._base: LedCorrection | None = None
        self._finish: str | None = None  # "save" | "cancel"
        self._touched = 0.0

    # --- called from the web server -------------------------------------------------------------------------------------

    def start(self) -> None:
        app, cfg = self.app, self.app.cfg
        if app.calibration.get("running"):
            raise calibration.CalibrationError("Es läuft schon eine Messung")
        if not cfg.wled_host.strip():
            raise calibration.CalibrationError("Die WLED-Adresse fehlt (Einstellungen → WLED)")
        if not cfg.tv_adb_host.strip():
            raise calibration.CalibrationError("TV-Adresse für adb fehlt (Einstellungen → Ein-Knopf-Einmessen)")
        if app.layout.count == 0:
            raise calibration.CalibrationError("Es sind keine LEDs eingestellt")
        if not cfg.led_profile:
            raise calibration.CalibrationError("Erst „LEDs kalibrieren“: der Abgleich nach Auge verfeinert diese Korrektur")
        try:
            base = LedCorrection.from_dict(cfg.led_profile)
        except LedFitError as e:
            raise calibration.CalibrationError(f"{e}: bitte „LEDs kalibrieren“ wiederholen") from None
        saved = base.eye
        by_name = {p.name: p.rgb for p in PATCHES}
        with self._lock:
            if self.active:
                raise calibration.CalibrationError("Der Abgleich nach Auge läuft schon")
            self.colours = []
            for name in COLOURS:
                green, blue = (0.0, 0.0) if saved is None else saved.value_at(by_name[name])
                self.colours.append({"name": name, "rgb": list(by_name[name]), "green": green, "blue": blue})
            self._base, self.index, self._finish, self.active = base, 0, None, True
            self._touched = time.monotonic()
        app.calibration = {"running": True, "kind": "eye", "step": "Starte …", "started": time.time()}
        threading.Thread(target=self._run, name="eyetune", daemon=True).start()

    def set(self, index: int, green=None, blue=None) -> None:
        """Choose the colour `index` and, if given, move its sliders (-1..1)."""
        with self._lock:
            self._need()
            if not 0 <= int(index) < len(self.colours):
                raise ValueError("Diese Farbe gibt es nicht")
            values = {}
            for key, value in (("green", green), ("blue", blue)):
                if value is not None:
                    v = float(value)
                    if not np.isfinite(v):
                        raise ValueError("Ungültiger Wert")
                    values[key] = round(max(-1.0, min(v, 1.0)), 3)
            self.index = int(index)
            self.colours[self.index].update(values)
            self._touched = time.monotonic()
        self._wake.set()

    def finish(self, save: bool) -> None:
        with self._lock:
            self._need()
            self._finish = "save" if save else "cancel"
        self._wake.set()

    def _need(self) -> None:
        if not self.active:
            raise calibration.CalibrationError("Der Abgleich nach Auge läuft nicht")

    def state(self) -> dict:
        with self._lock:
            return {"active": self.active, "index": self.index, "colours": [dict(c) for c in self.colours] if self.active else []}

    # --- the session ----------------------------------------------------------------------------------------------------

    def _eye(self) -> EyeAdjust:
        return EyeAdjust([c["rgb"] for c in self.colours], [[c["green"], c["blue"]] for c in self.colours])

    def _run(self) -> None:
        app = self.app
        result, error = {"saved": False}, None
        try:
            result = self._session()
        except Exception as e:  # report every failure in the UI
            log.warning("Abgleich nach Auge: %s", e)
            error = str(e)
        finally:
            with self._lock:
                self.active = False
            app.calibration = {"running": False, "kind": "eye", "finished": time.time(),
                               **({"error": error} if error else {"result": result})}

    def _session(self) -> dict:
        app, cfg = self.app, self.app.cfg

        def progress(step: str) -> None:
            app.calibration["step"] = step

        tv = app.tv_factory()
        with calibration.tv_session(tv, cfg.tv_wake_wait_s, progress), app.led_test():
            on_tv = None
            while True:
                self._wake.clear()
                with self._lock:
                    finish, index = self._finish, self.index
                    colour = dict(self.colours[index])
                    eye = self._eye()
                    idle = time.monotonic() - self._touched
                if finish or idle > IDLE_S:
                    break
                command = self._base.with_eye(eye).apply(np.array(colour["rgb"], dtype=np.float64))[0]
                app.set_leds(command)
                if on_tv != index:  # slow (adb), so after the LEDs; what was moved meanwhile is picked up in the next round
                    tv.show_color(tuple(colour["rgb"]))
                    on_tv = index
                progress(f"{colour['name']} ({index + 1} von {len(self.colours)}): Wand und Bildschirm vergleichen")
                self._wake.wait(1.0)
        if finish != "save":
            return {"saved": False, "idle": finish is None}
        profile = {**cfg.led_profile}
        profile.pop("eye", None)
        if any(c["green"] or c["blue"] for c in self.colours):  # all sliders in the middle = no tuning
            profile["eye"] = eye.to_dict()
        app.update_config({"led_profile": profile, "led_profile_enabled": True})
        return {"saved": True, "colours": [dict(c) for c in self.colours]}
