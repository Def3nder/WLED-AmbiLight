"""One-button calibration: the Pi shows test pictures on the TV via adb and measures everything.

1. connect to the TV (and switch it on if it is in standby)
2. white and black test picture → the screen is what changes between them (independent of room light)
3. black level and white balance from the same two pictures
4. colored edges as a self-test (also notices a camera mounted upside down and corrects it)
5. back to the home screen, and into standby again if the TV was off before

Needs adb on the Pi (`sudo apt install adb`) and the AmbiLight-Test app on the TV, which shows
the pictures (PatternActivity). The first connection must be confirmed once on the TV.
"""

from __future__ import annotations

import contextlib
import logging
import subprocess
import threading
import time

import numpy as np

from . import geometry
from .colorprofile import GRAY, PATCHES, WHITE_INDEX, build_profile, make_stored
from .colors import ColorPipeline, white_gains

log = logging.getLogger("ambicam.calibration")

PACKAGE = "dev.ambilight.probe"
PATTERN_WHITE, PATTERN_BLACK, PATTERN_EDGES = 0, 1, 2
EXPECTED_EDGES = {"top": "red", "right": "green", "bottom": "blue", "left": "yellow"}


class CalibrationError(Exception):
    pass


class AdbTv:
    """The TV as adb sees it. `adb` may be a path or a command list (tests use a stub)."""

    def __init__(self, host: str, adb: str | list[str] = "adb", timeout: float = 15.0) -> None:
        host = host.strip()
        if not host:
            raise CalibrationError("TV-Adresse für adb fehlt (Einstellungen → Ein-Knopf-Einmessen)")
        self.target = host if ":" in host else f"{host}:5555"
        self.cmd = list(adb) if isinstance(adb, (list, tuple)) else [adb]
        self.timeout = timeout

    def _run(self, *args: str) -> str:
        try:
            r = subprocess.run(self.cmd + list(args), capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError:
            raise CalibrationError("adb nicht gefunden – auf dem Pi: sudo apt install adb") from None
        except subprocess.TimeoutExpired:
            raise CalibrationError(f"adb antwortet nicht ({' '.join(args[:3])})") from None
        return (r.stdout + r.stderr).strip()

    def shell(self, command: str) -> str:
        return self._run("-s", self.target, "shell", command)

    def connect(self) -> None:
        out = self._run("connect", self.target)
        state = self._run("-s", self.target, "get-state")
        if "unauthorized" in (out + state):
            raise CalibrationError("Am TV die Abfrage „USB-Debugging zulassen?“ für den Pi bestätigen "
                                   "(„Immer zulassen“) und das Einmessen erneut starten")
        if state.strip() != "device":
            raise CalibrationError(f"TV per adb nicht erreichbar ({out or state}). "
                                   "Am TV Entwickleroptionen → USB-Debugging einschalten.")
        if PACKAGE not in self.shell(f"pm list packages {PACKAGE}"):
            raise CalibrationError("Die Test-App „AmbiLight-Test“ ist auf dem TV nicht installiert")

    def is_awake(self) -> bool:
        return "mWakefulness=Awake" in self.shell("dumpsys power | grep mWakefulness=")

    def wake(self) -> None:
        self.shell("input keyevent KEYCODE_WAKEUP")

    def sleep(self) -> None:
        self.shell("input keyevent KEYCODE_SLEEP")

    def home(self) -> None:
        self.shell("input keyevent KEYCODE_HOME")

    def show(self, pattern: int) -> None:
        self.shell(f"am start -n {PACKAGE}/.PatternActivity --ei pattern {pattern} --ez caption false")

    def show_color(self, rgb: tuple[int, int, int]) -> None:
        r, g, b = (int(v) for v in rgb)
        self.shell(f"am start -n {PACKAGE}/.PatternActivity --ei color {(r << 16) | (g << 8) | b}")


def _inner_mean(rect: np.ndarray) -> np.ndarray:
    h, w = rect.shape[:2]
    return rect[h // 10: h - h // 10, w // 10: w - w // 10].reshape(-1, 3).mean(axis=0)[::-1]


def _classify(rgb) -> str:
    r, g, b = (float(v) + 1.0 for v in rgb)
    if r > 1.6 * b and g > 1.6 * b and 0.55 < g / r < 1.4:
        return "yellow"
    if r > 1.6 * g and r > 1.6 * b:
        return "red"
    if g > 1.6 * r and g > 1.6 * b:
        return "green"
    if b > 1.6 * r and b > 1.6 * g:
        return "blue"
    return "unklar"


def edge_colors(rect: np.ndarray, pipeline: ColorPipeline) -> dict[str, str]:
    """Color seen in the middle third of each edge band of the rectified test picture."""
    h, w = rect.shape[:2]
    d = max(2, int(h * 0.08))
    regions = {
        "top": rect[1:1 + d, w // 3: 2 * w // 3],
        "bottom": rect[h - 1 - d:h - 1, w // 3: 2 * w // 3],
        "left": rect[h // 3: 2 * h // 3, 1:1 + d],
        "right": rect[h // 3: 2 * h // 3, w - 1 - d:w - 1],
    }
    return {side: _classify(pipeline.correct(region.reshape(-1, 3).mean(axis=0)[::-1][None])[0])
            for side, region in regions.items()}


@contextlib.contextmanager
def tv_session(tv, wake_wait_s: float, progress):
    """Connect, wake the TV if needed, and afterwards go back to the home screen (and to standby)."""
    progress("Verbinde mit dem TV …")
    tv.connect()
    was_awake = tv.is_awake()
    if not was_awake:
        progress("Schalte den TV ein …")
        tv.wake()
        time.sleep(wake_wait_s)
    try:
        yield
    finally:
        try:
            tv.home()
            if not was_awake:
                tv.sleep()
        except CalibrationError as e:
            log.warning("TV zurücksetzen: %s", e)


def run_calibration(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0, progress=lambda step: None) -> dict:
    """Runs synchronously; `app` is the running Ambilight, `tv` an AdbTv (or a stand-in)."""
    result: dict = {}
    with tv_session(tv, wake_wait_s, progress):
        progress("Weißes Testbild …")
        tv.show(PATTERN_WHITE)
        time.sleep(settle_s)
        if hasattr(app.source, "auto_white_balance"):
            progress("Kamera-Weißabgleich …")
            app.camera_auto_white()
        white = app.capture_average(8)

        progress("Schwarzes Testbild …")
        tv.show(PATTERN_BLACK)
        time.sleep(settle_s)
        black = app.capture_average(8)

        progress("Suche den Bildschirm …")
        corners = geometry.detect_screen_from_difference(white, black)
        if corners is None:
            raise CalibrationError("Bildschirm nicht gefunden – sieht die Kamera den TV, und zeigt er die Testbilder?")
        matrix = geometry.homography(corners)
        black_rgb = _inner_mean(geometry.rectify(black, matrix))
        white_rgb = _inner_mean(geometry.rectify(white, matrix))
        if float((white_rgb - black_rgb).max()) < 30:
            raise CalibrationError("Kaum Unterschied zwischen Weiß und Schwarz – Belichtung oder Verstärkung erhöhen")
        if float(white_rgb.max()) > 250:
            result["warning"] = "Weiß ist überbelichtet – Verstärkung auf das Minimum und/oder eine kürzere Belichtungszeit wählen, dann erneut einmessen"
        gains = white_gains(white_rgb, black_rgb)
        app.set_corners(corners)
        app.update_config({"black_level_rgb": [round(float(v), 1) for v in black_rgb],
                           "white_gains_rgb": [round(g, 3) for g in gains]})

        progress("Selbsttest mit farbigen Rändern …")
        tv.show(PATTERN_EDGES)
        time.sleep(settle_s)
        edges = app.capture_average(5)
        pipeline = ColorPipeline(app.cfg.black_level_rgb, app.cfg.white_gains_rgb, 1.0, 0.0)
        seen = edge_colors(geometry.rectify(edges, matrix), pipeline)
        if seen != EXPECTED_EDGES:
            # camera upside down? then the corner order is rotated by 180°
            rotated = np.roll(np.asarray(corners), 2, axis=0)
            seen_rot = edge_colors(geometry.rectify(edges, geometry.homography(rotated)), pipeline)
            if seen_rot == EXPECTED_EDGES:
                corners, seen = rotated, seen_rot
                app.update_config({"corners": rotated.tolist()})
                result["note"] = "Kamera hängt kopfüber – Ecken wurden um 180° gedreht"
        result.update({
            "ok": seen == EXPECTED_EDGES,
            "edges": seen,
            "corners": np.round(np.asarray(corners), 1).tolist(),
            "black_level_rgb": app.cfg.black_level_rgb,
            "white_gains_rgb": app.cfg.white_gains_rgb,
        })
        if not result["ok"]:
            result["warning"] = "Selbsttest: Randfarben stimmen nicht – Kamerabild und Ecken prüfen"
        app.drift = {"moved": False, "deviation_percent": 0.0, "checked": time.time()}
        return result


def with_test_picture(app, pattern: int, action, progress=lambda step: None):
    """Run `action` while the TV shows a test picture. Returns (result, shown).

    With a TV address in the settings the Pi shows the picture itself (waking the TV if needed and sending
    it back afterwards). Without one it only runs `action`: then whoever measures has to show the picture.
    """
    if not app.cfg.tv_adb_host.strip():
        return action(), False
    tv = app.tv_factory()
    with tv_session(tv, app.cfg.tv_wake_wait_s, progress):
        tv.show(pattern)
        time.sleep(app.cfg.calibration_settle_s)
        return action(), True


def measure_screen(app, frames: int = 5) -> np.ndarray:
    """Raw camera RGB of the middle of the screen (average of a few fresh frames)."""
    frame = app.capture_average(frames)
    return _inner_mean(geometry.rectify(frame, geometry.homography(app.cfg.corners)))


def run_color_calibration(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0,
                          progress=lambda step: None) -> dict:
    """Show reference colors (gray ramp, primaries, pastels, skin tones …), measure them, build the profile."""
    with tv_session(tv, wake_wait_s, progress):
        progress("Suche den Bildschirm …")
        tv.show(PATTERN_WHITE)
        time.sleep(settle_s)
        white = app.capture_average(5)
        tv.show(PATTERN_BLACK)
        time.sleep(settle_s)
        corners = geometry.detect_screen_from_difference(white, app.capture_average(5))
        if corners is not None:
            app.set_corners(corners)
        elif len(app.cfg.corners) != 4:
            raise CalibrationError("Bildschirm nicht gefunden – sieht die Kamera den TV?")

        settle = max(min(0.6, settle_s), settle_s * 0.7)  # a solid color settles faster than a pattern change
        measured = []
        for n, patch in enumerate(PATCHES, 1):
            progress(f"Farbe {n} von {len(PATCHES)}: {patch.name}")
            tv.show_color(patch.rgb)
            time.sleep(settle)
            measured.append(measure_screen(app))

        progress("Kontrolle: Weiß noch einmal …")
        tv.show_color((255, 255, 255))
        time.sleep(settle)
        white_again = measure_screen(app)

        try:
            profile, report = build_profile(np.array(measured))
        except ValueError as e:
            raise CalibrationError(str(e)) from None
        span = float((measured[WHITE_INDEX] - measured[GRAY[0]]).max())
        if float(np.abs(white_again - measured[WHITE_INDEX]).max()) > 0.05 * span:
            report["warnings"].append("Die Helligkeit hat sich während der Messung geändert (Raumlicht, "
                                      "Helligkeitssensor oder dynamischer Kontrast des TV?) – Messung wiederholen")
        saturation_before = app.cfg.saturation
        if profile is not None:
            # The default saturation boost (1.25) makes up for a washed-out camera; the profile already
            # corrects that, so keep the boost off unless the user raises it again.
            app.update_config({"color_profile": make_stored(profile, report), "color_profile_enabled": True,
                               "saturation": 1.0})
        app.letterbox.reset()
        mean = report["mean"]
        result = {"applied": profile is not None, "mean": mean, "max": report["max"], "groups": report["groups"],
                  "worst": report["worst"], "warnings": report["warnings"]}
        if profile is not None and abs(saturation_before - 1.0) > 1e-9:
            result["saturation_reset"] = saturation_before
        if profile is None and not report["warnings"]:
            result["note"] = (f"Kein Gewinn: Fehler vorher {mean['before']}, nachher {mean['after']}. "
                              "Das Profil wurde nicht übernommen – die Kamera ist schon farbrichtig genug.")
        return result


def start(app, tv=None, kind: str = "basic") -> None:
    """Start a calibration in the background; progress and result appear in app.calibration.

    kind: "basic" (corners, black level, white balance), "colors" (reference colors → color profile),
    "exposure" (best exposure time and gain) or "pastel" (how well the camera sees pastels, measuring only).
    """
    from . import exposure  # imported late: exposure itself imports this module

    runners = {"basic": run_calibration, "colors": run_color_calibration,
               "exposure": exposure.run_exposure_optimization, "pastel": exposure.run_pastel_check}
    if kind not in runners:
        raise ValueError(f"unbekannte Art des Einmessens: {kind!r}")
    if app.calibration.get("running"):
        raise CalibrationError("Einmessen läuft bereits")
    tv = tv or app.tv_factory()
    app.calibration = {"running": True, "kind": kind, "step": "Starte …", "started": time.time()}

    def progress(step: str) -> None:
        app.calibration["step"] = step
        log.info("Einmessen: %s", step)

    def work() -> None:
        try:
            result = runners[kind](app, tv, app.cfg.calibration_settle_s, app.cfg.tv_wake_wait_s, progress=progress)
            app.calibration = {"running": False, "kind": kind, "finished": time.time(), "result": result}
        except Exception as e:  # report every failure in the UI
            log.warning("Einmessen fehlgeschlagen: %s", e)
            app.calibration = {"running": False, "kind": kind, "finished": time.time(), "error": str(e)}

    threading.Thread(target=work, name="calibration", daemon=True).start()
