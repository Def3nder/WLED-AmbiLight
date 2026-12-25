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
import dataclasses
import logging
import re
import subprocess
import threading
import time

import numpy as np

from . import geometry
from .colorprofile import GRAY, PATCHES, WHITE_INDEX, build_profile, make_stored
from .colors import ColorPipeline, white_gains
from .profilecheck import capture_conditions

log = logging.getLogger("ambicam.calibration")

PACKAGE = "dev.ambilight.probe"
PATTERN_WHITE, PATTERN_BLACK, PATTERN_EDGES = 0, 1, 2
OVERLAY_SERVICE = f"{PACKAGE}/.OverlayService"
OVERLAY_WINDOW = "AmbiCamOverlay"  # the title of the overlay window (OverlayService.WINDOW_TITLE)
OVERLAY_TIMEOUT_S = 60  # the picture removes itself after this long unless it is sent again
OVERLAY_REFRESH_S = 20.0  # ... so it is refreshed this often while a measurement runs
OVERLAY_WINDOW_WAIT_S = 3.0  # how long to wait for the overlay window to appear before giving up on it
EXPECTED_EDGES = {"top": "red", "right": "green", "bottom": "blue", "left": "yellow"}
DETECT_METHODS = {"hell": "heller Bildschirm", "dunkel": "TV aus, dunkel vor heller Wand",
                  "hell+lang": "heller Bildschirm, mit verlängerter Belichtung",
                  "dunkel+lang": "TV aus, mit verlängerter Belichtung"}


class CalibrationError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class TvState:
    """What the TV was doing before a measurement, so that it can be put back afterwards."""

    wakefulness: str = "Awake"  # Android's own word: Awake, Asleep, Dozing or Dreaming (screensaver)
    component: str = ""  # "package/activity" of the window in front ("" = unknown)
    dream: bool = False  # a screensaver is running

    @property
    def asleep(self) -> bool:
        return self.wakefulness in ("Asleep", "Dozing")

    @property
    def dreaming(self) -> bool:
        return not self.asleep and (self.dream or self.wakefulness == "Dreaming")

    @property
    def package(self) -> str:
        return self.component.split("/")[0]


_WINDOW = re.compile(r"\bu\d+ ([A-Za-z0-9_.]+)/([A-Za-z0-9_.$]+)")


def parse_tv_state(text: str) -> TvState:
    """Read the combined output of `dumpsys power`, `dumpsys window` and `dumpsys dreams` (see AdbTv.state)."""
    wakefulness, component, dream = "Awake", "", False
    focused_app = ""
    for line in text.splitlines():
        if "mWakefulness=" in line:
            m = re.search(r"mWakefulness=(\w+)", line)
            wakefulness = m.group(1) if m else wakefulness
        elif "mCurrentDream=" in line:
            dream = line.split("mCurrentDream=", 1)[1].strip() not in ("", "null")
        elif "mCurrentFocus=" in line or "mFocusedApp=" in line:
            m = _WINDOW.search(line)
            if not m:
                continue
            package, activity = m.groups()
            full = f"{package}/{package + activity if activity.startswith('.') else activity}"
            if "mCurrentFocus=" in line:
                component = component or full
            else:
                focused_app = focused_app or full
    return TvState(wakefulness, component or focused_app, dream)


class AdbTv:
    """The TV as adb sees it. `adb` may be a path or a command list (tests use a stub)."""

    def __init__(self, host: str, adb: str | list[str] = "adb", timeout: float = 15.0, overlay: bool = True) -> None:
        self.use_overlay = overlay  # test pictures as a window above the running app (it keeps playing)
        self.overlay_active = False
        self._overlay_broken = False  # no overlay possible on this TV (permission, old app): the full-screen picture is used
        self._overlay_args = ""
        self._keepalive: threading.Event | None = None
        self._overlay_lock = threading.RLock()  # a refresh of an old picture must never arrive after a new one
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
        self.hide_overlay()
        self.shell("input keyevent KEYCODE_HOME")

    def show(self, pattern: int, overlay: bool = False) -> None:
        """Show a test picture. `overlay`: as a window above the running app (80 % opaque at most: enough to find the
        bright screen, not for measuring black or colors) instead of the full-screen activity that stops the app."""
        if overlay and self._show_overlay(f"--ei pattern {int(pattern)}", keepalive=True):
            return
        self.hide_overlay()
        self.shell(f"am start -n {PACKAGE}/.PatternActivity --ei pattern {pattern} --ez caption false")

    def show_color(self, rgb: tuple[int, int, int]) -> None:
        r, g, b = (int(v) for v in rgb)
        self.hide_overlay()
        self.shell(f"am start -n {PACKAGE}/.PatternActivity --ei color {(r << 16) | (g << 8) | b}")

    # --- the test picture as a window above the running app --------------------------------------

    def _overlay_permitted(self) -> bool:
        """"Display over other apps" for the test app; the adb shell may grant it itself."""
        def allowed() -> bool:
            return "allow" in self.shell(f"appops get {PACKAGE} SYSTEM_ALERT_WINDOW")

        if allowed():
            return True
        self.shell(f"appops set {PACKAGE} SYSTEM_ALERT_WINDOW allow")
        return allowed()

    def _overlay_command(self, args: str) -> str:
        return self.shell(f"am start-foreground-service -n {OVERLAY_SERVICE} {args}")

    def _overlay_window_there(self) -> bool:
        end = time.monotonic() + OVERLAY_WINDOW_WAIT_S
        while True:
            out = self.shell(f"dumpsys window windows | grep -c {OVERLAY_WINDOW}")
            if out.strip().isdigit() and int(out.strip()) > 0:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.25)

    def _show_overlay(self, args: str, keepalive: bool) -> bool:
        """True if the picture is shown as an overlay. The first time it is checked that the window really exists."""
        if not self.use_overlay or self._overlay_broken:
            return False
        with self._overlay_lock:
            return self._show_overlay_locked(args, keepalive)

    def _show_overlay_locked(self, args: str, keepalive: bool) -> bool:
        self._stop_keepalive()  # first: a refresh of the old picture that is still running is waited for, none starts after this
        try:
            if not self.overlay_active:
                if not self._overlay_permitted():
                    raise CalibrationError("„Über anderen Apps anzeigen“ ist für die Test-App nicht erlaubt")
                out = self._overlay_command(f"{args} --ei timeout {OVERLAY_TIMEOUT_S}")
                if "Error" in out or "Exception" in out:
                    raise CalibrationError(f"Der Overlay-Dienst startet nicht ({out.splitlines()[0] if out else '?'}); "
                                           "die Test-App auf dem TV ist vermutlich zu alt")
                if not self._overlay_window_there():
                    raise CalibrationError("Das Overlay-Fenster erscheint nicht")
                self.overlay_active = True
            else:
                self._overlay_command(f"{args} --ei timeout {OVERLAY_TIMEOUT_S}")
        except CalibrationError as e:
            self._overlay_broken = True
            log.warning("Testbild als Overlay nicht möglich, es wird als Vollbild gezeigt: %s", e)
            self.hide_overlay()
            return False
        self._overlay_args = args
        if keepalive:
            self._start_keepalive()
        return True

    def _start_keepalive(self) -> None:
        stop = threading.Event()
        self._keepalive = stop

        def loop() -> None:
            while not stop.wait(OVERLAY_REFRESH_S):
                with self._overlay_lock:
                    if stop.is_set():  # a new picture or hiding came first
                        return
                    try:
                        self._overlay_command(f"{self._overlay_args} --ei timeout {OVERLAY_TIMEOUT_S}")
                    except CalibrationError:
                        pass  # the next round tries again; the picture goes away by itself if the TV cannot be reached

        threading.Thread(target=loop, name="overlay-keepalive", daemon=True).start()

    def _stop_keepalive(self) -> None:
        if self._keepalive is not None:
            self._keepalive.set()
            self._keepalive = None

    def hide_overlay(self) -> None:
        with self._overlay_lock:
            self._stop_keepalive()
            if self.overlay_active:
                self.overlay_active = False
                try:
                    self._overlay_command("--ez hide true")
                except CalibrationError as e:
                    log.warning("Overlay entfernen: %s", e)

    # --- what the TV is doing, and putting it back -------------------------------------------

    def state(self) -> TvState:
        """Power state, the window in front and whether a screensaver runs: one adb call."""
        out = self.shell("dumpsys power | grep -m1 mWakefulness=; dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'; "
                         "dumpsys dreams | grep -m1 mCurrentDream=")
        return parse_tv_state(out)

    def neutral_packages(self) -> set[str]:
        """Windows that are not worth going back to: our own test pictures, the system UI and the launcher."""
        if getattr(self, "_home", None) is None:
            out = self.shell("cmd package resolve-activity --brief -a android.intent.action.MAIN "
                             "-c android.intent.category.HOME | tail -1")
            last = (out.strip().splitlines() or [""])[-1].strip()  # the component is the last line
            self._home = last.split("/")[0] if "/" in last else ""
        return {PACKAGE, "com.android.systemui", "android", self._home} - {""}

    def resume(self, component: str) -> None:
        """Bring an app back to the front (the app that was in front before the measurement)."""
        out = self.shell(f"am start -n {component}")
        if "Error" in out or "Exception" in out:
            self.shell(f"monkey -p {component.split('/')[0]} -c android.intent.category.LAUNCHER 1")

    def stop_probe(self) -> None:
        """Remove our test picture from the recent apps (nothing else uses it)."""
        self.shell(f"am force-stop {PACKAGE}")

    def restore(self, state: TvState) -> None:
        restore_tv(self, state)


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


def restore_tv(tv, state: TvState) -> None:
    """Put the TV back as it was: standby, the app that was running, or the home screen.

    * the test picture was a window above the app: it is just removed, the app (or the screensaver) went on;
    * in standby: home screen, then standby again;
    * an app in front (YouTube, ...): that app is brought back to the front (Netflix and Prime Video start over);
    * screensaver: the home screen. A screensaver cannot be started again without root (`cmd dreams` and the
      Somnambulator both fail); it comes back by itself after the idle time;
    * otherwise (home screen, our own test picture, system UI): the home screen.
    """
    overlay = getattr(tv, "overlay_active", False)
    if overlay:
        tv.hide_overlay()  # it was only a window above the app: the app (or the screensaver) just goes on
    if state.asleep:
        tv.home()
        tv.sleep()
        tv.stop_probe()
        return
    if overlay:
        return
    package = state.package
    if state.dreaming or not package or package in tv.neutral_packages():
        tv.home()
    else:
        tv.resume(state.component)
    tv.stop_probe()


@contextlib.contextmanager
def tv_session(tv, wake_wait_s: float, progress):
    """Connect, wake the TV if needed, and afterwards put it back as it was (standby, screensaver, the app in front)."""
    progress("Verbinde mit dem TV …")
    tv.connect()
    state = tv.state()
    if state.asleep:
        progress("Schalte den TV ein …")
        tv.wake()
        time.sleep(wake_wait_s)
    try:
        yield
    finally:
        try:
            progress("Stelle den vorherigen Zustand des TV wieder her …")
            restore_tv(tv, state)
        except CalibrationError as e:
            log.warning("TV zurücksetzen: %s", e)


def run_calibration(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0, progress=lambda step: None) -> dict:
    """Runs synchronously; `app` is the running Ambilight, `tv` an AdbTv (or a stand-in)."""
    result: dict = {}
    with tv_session(tv, wake_wait_s, progress):
        progress("Weißes Testbild …")
        tv.show(PATTERN_WHITE)
        time.sleep(settle_s)
        white = app.capture_average(8)

        progress("Schwarzes Testbild …")
        tv.show(PATTERN_BLACK)
        time.sleep(settle_s)
        black = app.capture_average(8)

        progress("Suche den Bildschirm …")
        corners = geometry.detect_screen_from_difference(white, black)
        if corners is None:
            raise CalibrationError("Bildschirm nicht gefunden – sieht die Kamera den TV, und zeigt er die Testbilder?")
        if app.source.supports_colour_gains:
            # the white balance of the camera is set on the screen only, so the corners have to be known first; the camera
            # changes with it, so white and black are measured again afterwards
            app.set_corners(corners)
            progress("Kamera-Weißabgleich (nur Bildschirm) …")
            tv.show(PATTERN_WHITE)
            time.sleep(settle_s)
            app.camera_auto_white()
            white = app.capture_average(8)
            progress("Schwarzes Testbild …")
            tv.show(PATTERN_BLACK)
            time.sleep(settle_s)
            black = app.capture_average(8)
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


def with_test_picture(app, pattern: int, action, progress=lambda step: None, overlay: bool = False):
    """Run `action` while the TV shows a test picture. Returns (result, shown).

    With a TV address in the settings the Pi shows the picture itself (waking the TV if needed and sending
    it back afterwards). Without one it only runs `action`: then whoever measures has to show the picture.
    """
    if not app.cfg.tv_adb_host.strip():
        return action(), False
    tv = app.tv_factory()
    with tv_session(tv, app.cfg.tv_wake_wait_s, progress):
        tv.show(pattern, overlay=overlay)
        time.sleep(app.cfg.calibration_settle_s)
        return action(), True


def measure_screen(app, frames: int = 5) -> np.ndarray:
    """Raw camera RGB of the middle of the screen (average of a few fresh frames)."""
    frame = app.capture_average(frames)
    return _inner_mean(geometry.rectify(frame, geometry.homography(app.cfg.corners)))


HDR_ERROR_LIMIT = 8.0  # mean ΔE after the profile above which a calibration with sensor HDR gets the warning below


def hdr_warning(sensor_hdr: bool, mean_after: float) -> str | None:
    """With the sensor's HDR mode on, a profile that is much worse than usual is most likely the HDR's fault: its tone mapping
    squeezes the bright tones (white and pastels end up almost alike) and lifts dark colors differently from gray, which a profile
    of one curve per channel and a matrix cannot undo."""
    if sensor_hdr and mean_after > HDR_ERROR_LIMIT:
        return (f"Sensor-HDR ist an und der Fehler ist hoch (ΔE {mean_after:.1f}): die Tonkurve des Sensors lässt sich mit dem Farbprofil "
                "nicht gut ausgleichen. Zum Vergleich einmal ohne Sensor-HDR kalibrieren (Haken unter „Kamera“ aus, danach die "
                "Belichtung wieder auf den früheren Wert).")
    return None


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
        warning = hdr_warning(bool(getattr(app.cfg, "sensor_hdr", False)), float(report["mean"]["after"]))
        if warning:
            report["warnings"].append(warning)
        saturation_before = app.cfg.saturation
        if profile is not None:
            # The default saturation boost (1.25) makes up for a washed-out camera; the profile already
            # corrects that, so keep the boost off unless the user raises it again.
            app.update_config({"color_profile": make_stored(profile, report, capture_conditions(app.cfg)),
                               "color_profile_enabled": True, "saturation": 1.0})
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


def describe_detect_method(method: str | None) -> str:
    """The way the screen was found (the `method` of `autodetect_corners`) in words."""
    if method and method.startswith("weiß@"):
        return f"TV zeigt Weiß, kurze Belichtung 1/{round(1e6 / int(method[5:]))} s"
    return DETECT_METHODS.get(method, method)


def detect_not_found_text(note: str = "") -> str:
    return ("Bildschirm nicht gefunden – " + (note + " " if note else "") +
            "Sieht die Kamera den ganzen TV, und zeigt er das weiße Testbild (adb, Test-App auf dem TV)?")


def run_corner_detection(app, tv, settle_s: float = 1.5, wake_wait_s: float = 8.0,
                         progress=lambda step: None) -> dict:
    """Only find the screen (the "Ecken automatisch erkennen" button), as a background run for Home Assistant.

    `tv` is not used: the detection builds its own connection and shows the white picture as a window above the
    running app. Without a TV address it stops with an error (it rests on that white picture).
    """
    progress("Suche den Bildschirm …")
    corners, method = app.autodetect_corners(progress)
    note = getattr(app, "detect_note", "")
    if corners is None:
        raise CalibrationError(detect_not_found_text(note))
    return {"corners": [[round(float(x), 1), round(float(y), 1)] for x, y in app.cfg.corners],
            "method": describe_detect_method(method), "note": note}


def start(app, tv=None, kind: str = "basic") -> None:
    """Start a calibration in the background; progress and result appear in app.calibration.

    kind: "basic" (corners, black level, white balance), "colors" (reference colors → color profile),
    "exposure" (best exposure time and gain), "pastel" (how well the camera sees pastels, measuring only),
    "corners" (only find the screen) or "leds" (what the LED strip really shows on the wall → a correction, ledcal.py).
    """
    from . import exposure, ledcal  # imported late: these import this module

    runners = {"basic": run_calibration, "colors": run_color_calibration,
               "exposure": exposure.run_exposure_optimization, "pastel": exposure.run_pastel_check,
               "corners": run_corner_detection, "leds": ledcal.run_led_calibration}
    if kind not in runners:
        raise ValueError(f"unbekannte Art des Einmessens: {kind!r}")
    if app.calibration.get("running"):
        raise CalibrationError("Einmessen läuft bereits")
    if kind not in ("corners", "leds"):  # these runs build their own connection (and report a missing TV address themselves)
        tv = tv or app.tv_factory()
    elif kind == "leds" and tv is None and app.cfg.tv_adb_host.strip():
        tv = app.tv_factory()
    app.calibration = {"running": True, "kind": kind, "step": "Starte …", "started": time.time()}

    def progress(step: str) -> None:
        app.calibration["step"] = step
        log.info("Einmessen: %s", step)

    def work() -> None:
        try:
            with app.camera_needed():  # also when the ambilight is off: the camera is on for as long as this runs
                result = runners[kind](app, tv, app.cfg.calibration_settle_s, app.cfg.tv_wake_wait_s, progress=progress)
            app.calibration = {"running": False, "kind": kind, "finished": time.time(), "result": result}
        except Exception as e:  # report every failure in the UI
            log.warning("Einmessen fehlgeschlagen: %s", e)
            app.calibration = {"running": False, "kind": kind, "finished": time.time(), "error": str(e)}

    threading.Thread(target=work, name="calibration", daemon=True).start()
