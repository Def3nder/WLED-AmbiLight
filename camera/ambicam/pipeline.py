"""Camera thread: frame → rectified screen → edge zones → target colors.
Output thread: smoothing at a fixed rate → brightness/flicker protection → WLED."""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import logging
import threading
import time
from typing import Callable

import cv2
import numpy as np

from . import backups, calibration, geometry
from .colorprofile import profile_from_dict
from .colors import ColorPipeline, blur_along_strip, blur_sigma, white_gains, zone_means
from .config import CAMERA_KEYS, FLIP_KEYS, Config
from .darktone import DarkToneStabilizer
from .layout import balance_weights
from .eyetune import EyeTuning
from .ledcal import LedCorrection, LedFitError
from .whitebalance import balance_gains
from .letterbox import LetterboxDetector
from .profilecheck import check_profile, exposure_scale, profile_black
from .smoothing import OutputStage, Smoother
from .sources import FrameSource
from .wled import WledSender, fetch_info, fetch_lit, sides_pattern

log = logging.getLogger("ambicam")

TARGET_TIMEOUT = 2.0  # s without camera colors: stop sending, WLED falls back to its own effect
KEEPALIVE = 1.0  # s between packets once the colors have settled
MAX_BOOSTED_EXPOSURE_US = 250_000  # the longest exposure used for corner detection
DRIFT_INTERVAL = 30.0  # s between checks whether the camera has moved
BALANCE_CLIP = 235.0           # white at the screen may not be brighter than this for the white balance (no clipped channel)
BALANCE_MIN_GREEN = 30.0       # and not darker (green) than this
BALANCE_MIN_EXPOSURE_US = 100  # the shortest exposure tried for it
BALANCE_MEASUREMENTS = 12      # at most so many measurements of the white (two of them are the test steps of the solver)
BALANCE_TOLERANCE = 0.02       # red/green and blue/green of the white within 2 % of each other
BALANCE_MIN_GAIN, BALANCE_MAX_GAIN = 0.3, 8.0
DRIFT_SCREEN_DARK = 30.0  # mean brightness of the rectified screen below which the TV counts as off
DRIFT_LEDS_DARK = 40.0  # mean of the LEDs' strongest channel (0..255) above which their light on the wall spoils the check
CAMERA_OFF_DELAY = 3.0  # s with AmbiCam switched off before the camera is really switched off (no restart on a quick on/off)
CAMERA_IDLE_POLL = 0.5  # s: how often the switched-off camera loop looks whether it should start again (a switch wakes it at once)
RESUME_AFTER = 0.5  # s the screen has to be bright before a released WLED is taken back (a lamp switched on or a flash is no picture)
PICTURE_STALE = 3.0  # s without a camera frame: there is no picture to judge any more ("TV Bild aktiv" goes off)
CAMERA_START_TIMEOUT = 20.0  # s to wait for a camera that is being switched on for a measurement


class Ambilight(threading.Thread):
    def __init__(self, cfg: Config, cfg_path: str | None, source: FrameSource, send: bool = True) -> None:
        super().__init__(name="ambilight", daemon=True)
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.source = source
        self.send_enabled = send
        self.lock = threading.RLock()
        self.sender = WledSender()
        self.letterbox = LetterboxDetector()
        self.dark_tone = DarkToneStabilizer()
        self._led_hold: np.ndarray | None = None  # while set, the strip shows exactly this (LED calibration), whatever the camera sees
        self._picture_level = 0.0  # how bright the screen is in the last picture (black level taken off, 0..255)
        self._picture_seen = float("-inf")  # when the screen last showed something (time.monotonic)
        self.released = False  # WLED is left alone, because the TV shows nothing (setting `wled_release`)
        self._bright_since: float | None = None  # while released: since when the screen is bright enough to take WLED back
        self._picture_frame_at = float("-inf")  # when the camera last delivered a frame (time.monotonic)
        self._reopen_camera = False  # the camera has to be opened again (a setting that is only read when it opens changed)
        self.last_balance: dict | None = None  # how the last white balance of the camera went (see _balance_on_screen)
        self.listeners: list[Callable[[set[str]], None]] = []
        self.mqtt = None  # set by the Home Assistant bridge
        self._halt = threading.Event()
        self._test_until = 0.0
        self._last_target = float("-inf")
        self._last_sent = float("-inf")
        self._last_packet: np.ndarray | None = None
        self.frame: np.ndarray | None = None
        self.rect: np.ndarray | None = None
        self.leds = np.zeros((0, 3), np.uint8)
        self.active = (0, 0, geometry.RECT_W, geometry.RECT_H)
        self.stats = {"fps": 0.0, "frames": 0, "process_ms": 0.0, "output_fps": 0.0, "sent": 0, "error": None}
        self.smoother: Smoother | None = None
        self._frame_seq = 0
        self._arrivals: collections.deque[float] = collections.deque(maxlen=900)  # when each camera frame came in
        self._frame_cond = threading.Condition(self.lock)
        self.drift: dict = {"moved": False}
        self._drift_hits = 0
        self._exposure_boost = False  # while True the LEDs keep their last colors
        self._tv = None  # the TV connection that the color table's rows use
        self._tv_checked = 0.0
        self.calibration: dict = {"running": False}
        # builds the connection to the TV for the calibration (replaced by a stand-in in tests)
        self.detect_note = ""
        self._camera_off = False  # True while the camera is switched off ("AmbiCam" is off)
        self.eye_tuning = EyeTuning(self)
        self._holds = 0  # measurements that need the camera even though the ambilight is off
        self._wake = threading.Event()
        self.tv_factory: Callable[[], object] = lambda: calibration.AdbTv(self.cfg.tv_adb_host, self.cfg.adb_path, overlay=self.cfg.tv_overlay)
        self._rebuild()

    # --- configuration ------------------------------------------------------------------

    def _rebuild(self) -> None:
        c = self.cfg
        self.layout = c.layout()
        self.led_to_zone = self.layout.led_to_zone() if self.layout.count else np.zeros(0, np.int64)
        self.matrix = geometry.homography(c.corners) if len(c.corners) == 4 else None
        profile = None
        if c.color_profile_enabled and c.color_profile:
            try:
                profile = profile_from_dict(c.color_profile)
            except (KeyError, ValueError, TypeError):
                log.warning("Farbprofil in der Einstellung ist unbrauchbar und wird ignoriert")
        self.profile_check = check_profile(c)  # does the profile still fit the camera settings (exposure, gains)?
        scale = exposure_scale(self.profile_check) if c.exposure_compensation else 1.0
        self.colors = ColorPipeline(c.black_level_rgb, c.white_gains_rgb, c.saturation, c.black_threshold, profile,
                                    c.vibrance, c.color_gain, gain_knee=c.gain_knee, input_scale=scale,
                                    profile_black=profile_black(c.color_profile) if c.color_profile else None,
                                    subtract_black=c.profile_black_subtract,
                                    temperature=c.color_temperature, tint=c.color_tint, mood_range=c.color_mood_range)
        previous = None if self.smoother is None else self.smoother.current
        self.smoother = Smoother(c.smoothing_mode, c.smoothing_time_ms, c.smoothing_prefilter,
                                 c.spring_stiffness, c.spring_damping, c.scene_cut).seed(previous)
        weights = None
        if self.layout.count and abs(c.brightness_balance) > 1e-9:
            weights = balance_weights(self.layout.led_heights(), c.brightness_balance)
        led = None
        if c.led_profile_enabled and c.led_profile:
            try:
                led = LedCorrection.from_dict(c.led_profile)
            except LedFitError:
                log.warning("LED-Korrektur in der Einstellung ist unbrauchbar und wird ignoriert")
        self.led_correction = led
        self.output = OutputStage(c.brightness, c.flicker_threshold, weights, correction=led)
        self.dark_tone.configure(c.dark_tone, self.layout.count)  # keeps its state, so changing another setting does not make it jump
        self._zones_key = None
        self.letterbox.delay_s = max(float(c.letterbox_delay_s), 0.0)
        if not c.letterbox:
            self.letterbox.reset()

    def save(self) -> None:
        if self.cfg_path:
            self.cfg.save(self.cfg_path)

    def list_backups(self) -> list[dict]:
        return backups.list_backups(self.cfg_path) if self.cfg_path else []

    def restore_backup(self, name: str) -> dict:
        """Bring a backup of the calibration back, with the camera settings its colour profile was measured with. What is
        replaced is backed up itself (see backups.py), so this can be undone."""
        if not self.cfg_path:
            raise RuntimeError("Ohne Konfigurationsdatei gibt es keine Sicherungen")
        calibration = backups.read_backup(self.cfg_path, name)
        changes, notes = backups.restore_changes(self.cfg, calibration)
        changed = self.update_config(changes)
        self.letterbox.reset()
        return {"restored": name, "changed": sorted(changed), "notes": notes,
                "profile": bool(calibration.get("color_profile"))}

    def update_config(self, changes: dict) -> set[str]:
        with self.lock:
            flips_before = (self.cfg.flip_horizontal, self.cfg.flip_vertical)
            changed = self.cfg.update(changes)
            if changed & FLIP_KEYS and "corners" not in changed:
                self._turn_corners_with_flip(flips_before)
                changed.add("corners")
            if "corners" in changed:
                self.reset_drift()  # what was compared with the old corners says nothing any more
            if changed & {"camera_enabled"}:
                self._wake.set()  # the camera loop reacts at once
            if "sensor_hdr" in changed and self.source.supports_sensor_hdr:
                self._reopen_camera = True  # the sensor mode is chosen when the camera opens
                self._wake.set()
            if changed:
                self._rebuild()
                if changed & CAMERA_KEYS and self.source.supports_controls:
                    self.source.apply_controls(self.cfg)
                self.save()
        if changed:
            for listener in list(self.listeners):
                try:
                    listener(changed)
                except Exception:
                    log.exception("listener failed")
        return changed

    def _turn_corners_with_flip(self, flips_before: tuple[bool, bool]) -> None:
        """The stored corners are positions in the (flipped) picture: flipping the picture moves the screen, so the
        corners are moved with it and the user does not have to set them again."""
        corners = self.cfg.corners
        if len(corners) != 4 or self.frame is None:
            return
        h, w = self.frame.shape[:2]
        pts = np.asarray(corners, dtype=np.float64).reshape(4, 2).copy()
        if flips_before[0] != self.cfg.flip_horizontal:
            pts[:, 0] = w - pts[:, 0]
        if flips_before[1] != self.cfg.flip_vertical:
            pts[:, 1] = h - pts[:, 1]
        self.cfg.corners = geometry.order_corners(pts).tolist()

    def _oriented(self, frame: np.ndarray) -> np.ndarray:
        """Apply the mirror options (OpenCV flip code: 0 = top/bottom, 1 = left/right, -1 = both)."""
        h, v = self.cfg.flip_horizontal, self.cfg.flip_vertical
        if not (h or v):
            return frame
        return cv2.flip(frame, -1 if (h and v) else (1 if h else 0))

    def set_corners(self, corners) -> None:
        ordered = geometry.order_corners(corners)
        self.update_config({"corners": ordered.tolist()})
        self.reset_drift()  # also when the measurement only confirmed the corners
        self.letterbox.reset()

    # --- calibration --------------------------------------------------------------------

    @contextlib.contextmanager
    def holding_leds(self):
        """While the camera settings are being changed or test pictures are on the TV the LEDs keep their colors."""
        self._exposure_boost = True
        try:
            yield
        finally:
            self._exposure_boost = False

    @contextlib.contextmanager
    def long_exposure(self):
        """Temporarily lengthen the exposure by `corner_exposure_factor` (yields whether that happened).

        The LEDs keep their last colors meanwhile: the over-bright frames must not reach them.
        """
        cfg = self.cfg
        boosted = min(int(cfg.exposure_us * max(cfg.corner_exposure_factor, 1.0)), MAX_BOOSTED_EXPOSURE_US)
        if not self.source.supports_controls or boosted <= cfg.exposure_us:
            yield False
            return
        self._exposure_boost = True
        try:
            self.source.apply_controls(dataclasses.replace(cfg, exposure_us=boosted))
            time.sleep(cfg.exposure_settle_s + 6 * boosted / 1e6)  # frames already in flight still have the old exposure
            yield True
        finally:
            self.source.apply_controls(cfg)
            time.sleep(cfg.exposure_settle_s)
            self._exposure_boost = False

    @contextlib.contextmanager
    def exposure_override(self, exposure_us: int):
        """Apply another exposure for a moment; the LEDs keep their colors and the settings are restored afterwards."""
        cfg = self.cfg
        if not self.source.supports_controls:
            yield False
            return
        self._exposure_boost = True
        try:
            self.source.apply_controls(dataclasses.replace(cfg, exposure_us=int(exposure_us)))
            time.sleep(cfg.exposure_settle_s + 6 * max(exposure_us, cfg.exposure_us) / 1e6)  # frames in flight still have the old one
            yield True
        finally:
            self.source.apply_controls(cfg)
            time.sleep(cfg.exposure_settle_s)
            self._exposure_boost = False

    def white_exposure_ladder(self) -> list[int]:
        """Short exposures to try for the white picture, shortest first (the camera works in steps of 100 µs)."""
        base = max(int(self.cfg.corner_white_exposure_us), 100)
        steps = sorted({max(100, round(e / 100) * 100) for e in (base / 4, base, base * 4, base * 16)})
        return [e for e in steps if e <= max(self.cfg.exposure_us * 4, base)]

    def detect_white_screen(self, progress=lambda step: None):
        """The TV shows 100 % white (shown via adb by the caller); look for it with a short exposure.

        Starts with the shortest exposure and only goes longer while the screen is not clearly visible:
        the shortest one that works leaves the least room light and the least blooming around the edge.
        Returns (corners, exposure_us) or (None, None).
        """
        for e in self.white_exposure_ladder():
            progress(f"Suche die weiße Fläche (Belichtung 1/{round(1e6 / e)} s) …")
            with self.exposure_override(e) as applied:
                if not applied:
                    return None, None
                self.capture_average(2)  # frames already in flight still show the previous exposure: drop them
                found = geometry.detect_white_screen(self.capture_average(3))
            if found is not None:
                return found[0], e
        return None, None

    def autodetect_corners(self, progress=lambda step: None):
        """Find the screen. Returns (corners, method); `self.detect_note` says what else happened.

        With a TV address (adb) the TV shows 100 % white and the camera looks for that bright area at a short
        exposure: this does not depend on room light, furniture or wall color. Without one, or if that fails,
        the screen is searched as it is: bright picture, or TV switched off. That is tried at the normal exposure
        first. If it finds nothing (TV off in a dim room while the exposure is set for a bright HDR TV), once
        more with a much longer exposure; the method then ends in "+lang".
        """
        with self.camera_needed():
            return self._autodetect_corners(progress)

    def _autodetect_corners(self, progress):
        self.detect_note = ""
        if not self.cfg.tv_adb_host.strip():
            # the detection rests on a full-screen white picture on the TV: without a way to show one it does not run
            raise calibration.CalibrationError(
                "TV-Adresse (adb) fehlt: Die Erkennung beruht auf einem vollflächig weißen Bild am TV "
                "(Einstellungen → Ein-Knopf-Einmessen)")
        try:
            # only the bright area has to be found: the test picture may be a window above the running app
            found, exposure = calibration.with_test_picture(
                self, calibration.PATTERN_WHITE, lambda: self.detect_white_screen(progress), progress, overlay=True)[0]
        except calibration.CalibrationError as e:
            found, exposure = None, None
            self.detect_note = f"Weißes Testbild nicht möglich ({e}) – suche ohne TV-Testbild."
        else:
            if found is None:
                self.detect_note = "Weiße Fläche nicht gefunden – suche ohne TV-Testbild."
        if found is not None:
            self.set_corners(found)
            return found, f"weiß@{exposure}"
        corners, method = geometry.detect_screen_auto(self.capture_average(3))
        if corners is None:
            with self.long_exposure() as boosted:
                if boosted:
                    corners, method = geometry.detect_screen_auto(self.capture_average(3))
                    method = f"{method}+lang" if corners is not None else None
        if corners is not None:
            self.set_corners(corners)
        return corners, method

    def capture_average(self, n: int = 5, timeout: float = 5.0) -> np.ndarray:
        """Average of the next `n` camera frames (less noise for calibration). Switches the camera on if it is off."""
        with self.camera_needed():
            return self._capture_average(n, timeout)

    def _capture_average(self, n: int, timeout: float) -> np.ndarray:
        acc, count = None, 0
        with self._frame_cond:
            for _ in range(n):
                seq = self._frame_seq
                if not self._frame_cond.wait_for(lambda: self._frame_seq > seq, timeout):
                    break  # camera stalled: use what we have
                frame = self.frame.astype(np.float32)
                acc = frame if acc is None else acc + frame
                count += 1
            if acc is None:
                if self.frame is None:
                    raise RuntimeError("Kein Kamerabild")
                return self.frame.copy()
        return np.clip(acc / count + 0.5, 0, 255).astype(np.uint8)

    def reset_drift(self) -> None:
        """The corners were just measured or set: an earlier "camera moved?" is out of date."""
        with self.lock:
            self.drift = {"moved": False, "deviation_percent": 0.0, "checked": time.time()}
            self._drift_hits = 0

    def _measuring(self) -> bool:
        """A calibration or test is running: test pictures, another exposure or test light on the wall."""
        return bool(self.calibration.get("running") or self._exposure_boost or self._led_hold is not None
                    or time.monotonic() < self._test_until)

    def _leds_light_the_wall(self) -> bool:
        """The strip is on and clearly lit: its light around the TV shifts the outline that is found in the picture. (Asks WLED over the
        network when nothing is being sent: not to be called with the lock held.)"""
        packet = self._last_packet
        if packet is None or time.monotonic() - self._last_sent > KEEPALIVE + 1.0:
            if not self.send_enabled or not self.cfg.wled_host.strip():
                return False
            try:
                return fetch_lit(self.cfg.wled_host)  # nothing sent lately: WLED has gone back to its own state
            except (OSError, ValueError, TypeError, AttributeError):
                return False  # not reachable: no power, no light
        return len(packet) > 0 and float(packet.max(axis=1).mean()) > DRIFT_LEDS_DARK

    def check_drift(self) -> dict | None:
        """While the TV is off and the room is lit: does the TV still sit where the corners say?

        None = not possible now. Not during a measurement; and while the LEDs light the wall a deviation proves nothing (a match does)."""
        cfg = self.cfg
        if self._camera_off or self._measuring():
            return None  # no current or no ordinary picture: nothing to compare
        with self.lock:
            frame = None if self.frame is None else self.frame.copy()
            rect = None if self.rect is None else self.rect
            corners = np.asarray(cfg.corners, dtype=np.float32) if len(cfg.corners) == 4 else None
        if frame is None or rect is None or corners is None:
            return None
        if float(rect.mean()) > DRIFT_SCREEN_DARK:
            return None  # TV is on: nothing to compare
        candidates = geometry.detect_dark_candidates(frame)
        if not candidates:
            return None  # room too dark to see the TV outline
        width = float(np.linalg.norm(corners[1] - corners[0]))
        deviation = [float(np.linalg.norm(c - corners, axis=1).max()) for c in candidates]
        best = int(np.argmin(deviation))
        percent = deviation[best] / max(width, 1.0) * 100
        moved = percent > cfg.drift_tolerance_percent
        if moved and self._leds_light_the_wall():
            return None
        with self.lock:
            now_corners = np.asarray(self.cfg.corners, dtype=np.float32)
            if self._measuring() or not np.array_equal(now_corners, corners):
                return None  # a measurement started or the corners were set meanwhile: this result is out of date
            self._drift_hits = self._drift_hits + 1 if moved else 0
            self.drift = {"moved": self._drift_hits >= 2, "deviation_percent": round(percent, 2),
                          "deviation_px": round(deviation[best], 1), "suggested": candidates[best].tolist(),
                          "checked": time.time()}
        if self.drift["moved"] and self._drift_hits == 2:
            log.warning("Kamera verschoben? Abweichung %.1f %% der TV-Breite", percent)
        return self.drift

    def _drift_loop(self) -> None:
        while not self._halt.wait(DRIFT_INTERVAL):
            if self.cfg.drift_check:
                try:
                    self.check_drift()
                except Exception:
                    log.exception("drift check failed")

    def _screen_mean(self, frames: int = 5) -> np.ndarray:
        """Mean RGB of the inner 80 % of the screen, averaged over a few fresh camera frames."""
        if len(self.cfg.corners) != 4:
            raise RuntimeError("Erst die Bildschirmecken festlegen")
        return calibration.measure_screen(self, frames)

    def calibrate_black(self) -> tuple[list[float], bool]:
        """TV shows black: the camera's remaining brightness becomes the black level. (value, shown by us)"""
        with self.camera_needed():
            mean, shown = calibration.with_test_picture(self, calibration.PATTERN_BLACK, self._screen_mean)
        black = [round(float(v), 1) for v in mean]
        self.update_config({"black_level_rgb": black})
        return black, shown

    def calibrate_white(self) -> tuple[list[float], bool]:
        """TV shows white: gains that make it neutral and nearly full brightness."""
        with self.camera_needed():
            mean, shown = calibration.with_test_picture(self, calibration.PATTERN_WHITE, self._screen_mean)
        gains = [round(g, 3) for g in white_gains(mean, self.cfg.black_level_rgb)]
        self.update_config({"white_gains_rgb": gains})
        return gains, shown

    def camera_auto_white(self, show_white: bool = False) -> list[float] | None:
        """Set the red/blue gains of the camera so that the white of the SCREEN is neutral. `show_white`: show it via adb first.

        Only the inner part of the screen is measured (the same area as every other measurement). The camera's own automatic
        white balance looks at the whole picture, and the room around the TV (lamps, wall, wood) decides its result there;
        that made the TV come out blue. The details of the last run are in `self.last_balance`.
        """
        if not self.source.supports_colour_gains:
            return None
        with self.camera_needed():
            if show_white:
                gains, _ = calibration.with_test_picture(self, calibration.PATTERN_WHITE, self._balance_on_screen)
            else:
                gains = self._balance_on_screen()
        gains = [round(g, 3) for g in gains]
        self.update_config({"colour_gains": gains})
        return gains

    def balance_exposures(self) -> list[int]:
        """Exposures to try for the white balance, from the normal one down: white must not be clipped."""
        e = int(self.cfg.exposure_us)
        out = [e]
        while out[-1] > BALANCE_MIN_EXPOSURE_US and len(out) < 6:
            out.append(max(out[-1] // 2, BALANCE_MIN_EXPOSURE_US))
        return out

    def _balance_on_screen(self) -> list[float]:
        cfg = self.cfg
        if len(cfg.corners) != 4:
            raise RuntimeError("Erst die Bildschirmecken festlegen")
        if not self.source.supports_controls:
            raise calibration.CalibrationError("Diese Kamera lässt sich nicht einstellen")
        gains = [float(g) for g in cfg.colour_gains]
        # 1. an exposure at which the white of the screen is not clipped (a clipped channel cannot be balanced). Only for the
        #    measurement: the exposure of the settings stays what it is.
        exposure = None
        for e in self.balance_exposures():
            with self.exposure_override(e):
                white = calibration.measure_screen(self, 4)
            if float(white.max()) < BALANCE_CLIP:
                exposure = e
                break
        if exposure is None:
            raise calibration.CalibrationError(
                "Weiß ist auch bei der kürzesten Belichtung überbelichtet – Verstärkung der Kamera senken oder die Helligkeit des TV")
        if float(white[1]) < BALANCE_MIN_GREEN:
            raise calibration.CalibrationError("Der Bildschirm ist zu dunkel für den Weißabgleich – zeigt der TV Weiß?")
        # 2. adjust red and blue until the white of the screen is neutral. The solver measures how this camera reacts to its gains
        #    (test steps) instead of assuming a tone curve and independent channels; see whitebalance.py
        def measure(trial: list[float]) -> np.ndarray:
            self.source.apply_controls(dataclasses.replace(cfg, exposure_us=exposure, colour_gains=list(trial)))
            time.sleep(cfg.exposure_settle_s)
            self.capture_average(2)  # frames still in flight have the old gains
            return calibration.measure_screen(self, 5)

        with self.exposure_override(exposure):
            result = balance_gains(measure, gains, tolerance=BALANCE_TOLERANCE, max_measurements=BALANCE_MEASUREMENTS,
                                   min_gain=BALANCE_MIN_GAIN, max_gain=BALANCE_MAX_GAIN, clip_at=BALANCE_CLIP + 15.0)
        self.last_balance = {
            "rounds": result.measurements, "converged": result.converged,
            "red_to_green": round(result.ratios[0], 3), "blue_to_green": round(result.ratios[1], 3),
            "measured_at_us": int(exposure), "history": result.history,
        }
        return list(result.gains)

    def _tv_ready(self):
        """A connected, awake TV. The connection is reused for five minutes, so that clicking through colors is quick."""
        if not self.cfg.tv_adb_host.strip():
            raise calibration.CalibrationError("TV-Adresse für adb fehlt (Einstellungen → Ein-Knopf-Einmessen)")
        now = time.monotonic()
        if self._tv is None or now - self._tv_checked > 300:
            tv = self.tv_factory()
            tv.connect()
            if not tv.is_awake():
                tv.wake()
                time.sleep(self.cfg.tv_wake_wait_s)
            self._tv = tv
        self._tv_checked = now
        return self._tv

    def tv_show_color(self, rgb) -> None:
        """Show one solid color on the TV and leave it there (for looking at a row of the color table)."""
        for attempt in (1, 2):
            try:
                self._tv_ready().show_color(tuple(int(v) for v in rgb))
                return
            except calibration.CalibrationError:
                self._tv = None  # connection may be stale: reconnect once
                if attempt == 2:
                    raise

    def tv_home(self) -> None:
        self._tv_ready().home()
        self._tv = None

    @contextlib.contextmanager
    def led_test(self):
        """For the LED calibration: the strip shows only what `set_leds` says (black at first), nothing the camera sees,
        and the normal colors are back afterwards."""
        self._led_hold = np.zeros((self.layout.count, 3), np.uint8)
        try:
            yield
        finally:
            self._led_hold = None

    def set_leds(self, rgb) -> None:
        """One color on all LEDs (only while `led_test` is on). Values as they are sent to WLED, 0..255."""
        if self._led_hold is None:
            raise RuntimeError("set_leds nur innerhalb von led_test")
        self._led_hold = np.tile(np.clip(np.rint(np.asarray(rgb, dtype=np.float64)), 0, 255).astype(np.uint8), (self.layout.count, 1))

    def test_sides(self, seconds: float = 5.0) -> None:
        self._test_until = time.monotonic() + seconds

    def wled_info(self) -> dict:
        info = fetch_info(self.cfg.wled_host)
        info["layout_count"] = self.layout.count
        info["count_matches"] = info.get("led_count") == self.layout.count
        return info

    # --- loop ---------------------------------------------------------------------------

    def stop(self) -> None:
        self._halt.set()

    def frame_timing(self, window: float = 5.0) -> dict:
        """How evenly the camera delivers frames over the last `window` seconds.

        A smooth camera has `max_gap_ms` close to `median_ms`. A stall of the camera or the USB link shows as a long
        gap; `stalls` counts gaps of more than 2.5 times the usual interval.
        """
        now = time.monotonic()
        times = [t for t in list(self._arrivals) if t >= now - window]
        if len(times) < 3:
            return {"fps": 0.0, "median_ms": 0.0, "max_gap_ms": 0.0, "stalls": 0, "frames": len(times)}
        gaps = np.diff(times) * 1000.0
        median = float(np.median(gaps))
        return {"fps": round((len(times) - 1) / (times[-1] - times[0]), 1), "median_ms": round(median, 1),
                "max_gap_ms": round(float(gaps.max()), 1), "stalls": int((gaps > 2.5 * max(median, 1.0)).sum()),
                "frames": len(times)}

    @property
    def frame_seq(self) -> int:
        """Number of the newest camera frame."""
        return self._frame_seq

    def wait_for_frame(self, last_seq: int, timeout: float = 1.0) -> int:
        """Block until a camera frame newer than `last_seq` is there (or the timeout passes); returns its number."""
        with self._frame_cond:
            self._frame_cond.wait_for(lambda: self._frame_seq != last_seq, timeout)
            return self._frame_seq

    # --- camera on and off ----------------------------------------------------------------

    @property
    def camera_on(self) -> bool:
        return not self._camera_off

    @property
    def picture_active(self) -> bool:
        """"TV Bild aktiv": the screen shows something. On at once, off only after `picture_off_delay_s` of darkness, so that a dark
        scene or a pause does not count. Without a camera (switched off, or no frames because of an error) there is no picture:
        off at once, without the delay, because an automation wants a plain on/off and not "unavailable"."""
        if self._camera_off or time.monotonic() - self._picture_frame_at > PICTURE_STALE:
            return False
        cfg = self.cfg
        if self._picture_level > cfg.picture_threshold:
            return True
        return time.monotonic() - self._picture_seen < cfg.picture_off_delay_s  # (strictly: a delay of 0 never holds on, whatever the clock's step)

    @property
    def picture_level(self) -> float | None:
        """"Bildhelligkeit": mean brightness of the screen (0..255, the black level taken off); None without a current camera picture."""
        if self._camera_off or time.monotonic() - self._picture_frame_at > PICTURE_STALE:
            return None
        return self._picture_level

    def _update_release(self, now: float) -> None:
        """Leave WLED alone while the TV shows nothing, and take it back when there is a picture again (once per camera frame).

        Let go: dark (`picture_threshold`) for `picture_off_delay_s`, as "TV Bild aktiv" does. Take back: brighter than
        `wled_resume_threshold` for `RESUME_AFTER`. That second threshold is higher on purpose: the light of WLED itself or of the room
        is reflected by the switched-off screen and must not bring AmbiCam back."""
        cfg = self.cfg
        if not cfg.wled_release:
            self.released, self._bright_since = False, None
        elif not self.released:
            if self._picture_level <= cfg.picture_threshold and now - self._picture_seen >= cfg.picture_off_delay_s:
                self.released, self._bright_since = True, None
                self.leds = np.zeros_like(self.leds)  # the web page shows what AmbiCam sends: nothing
        elif self._picture_level <= max(cfg.wled_resume_threshold, cfg.picture_threshold):
            self._bright_since = None
        elif self._bright_since is None:
            self._bright_since = now
        elif now - self._bright_since >= RESUME_AFTER:
            self.released, self._bright_since = False, None

    def _camera_wanted(self) -> bool:
        return self.cfg.camera_enabled or self._holds > 0

    @contextlib.contextmanager
    def camera_needed(self, timeout: float = CAMERA_START_TIMEOUT):
        """Keep the camera on for a measurement, also when AmbiCam is switched off; waits until it delivers frames.

        With AmbiCam off the camera is switched off completely. Everything that needs a picture (corner detection,
        measuring, calibration) switches it on for as long as it runs; afterwards it goes off again.
        """
        with self.lock:
            self._holds += 1
        self._wake.set()
        try:
            if self._camera_off:
                with self._frame_cond:
                    seq = self._frame_seq
                    ok = self._frame_cond.wait_for(lambda: not self._camera_off and self._frame_seq != seq, timeout)
                if not ok:
                    raise RuntimeError(self.stats.get("error") or "Die Kamera lässt sich nicht einschalten")
            yield
        finally:
            with self.lock:
                self._holds -= 1

    def _power_down_camera(self) -> None:
        with self.lock:
            if self._camera_off or self._camera_wanted():  # a measurement may have asked for the camera in the meantime
                return
            self._camera_off = True
            self.stats["fps"] = 0.0
            self.stats["process_ms"] = 0.0
            self._arrivals.clear()
        try:
            self.source.power_down()
        except Exception as e:  # a camera that does not let go: say so, the loop stays paused
            log.warning("Kamera ausschalten: %s", e)
        log.info("Kamera aus (AmbiCam ist aus)")

    def _power_up_camera(self) -> bool:
        """Switch the camera on again with the current settings; False (after a pause) if that failed."""
        try:
            self.source.power_up(self.cfg)
            for _ in range(2):  # the first frames after the start are not yet settled
                self.source.read()
        except Exception as e:
            self.stats["error"] = f"Kamera: {e}"
            log.warning("Kamera einschalten fehlgeschlagen: %s", e)
            self._wake.wait(2.0)
            self._wake.clear()
            return False
        with self.lock:
            self.letterbox.reset()
            self._arrivals.clear()
            self._camera_off = False
            self.stats["error"] = None
        log.info("Kamera an")
        return True

    def _reopen_camera_now(self) -> None:
        """Close the camera so that the loop opens it again with the current settings (sensor HDR is read at the start)."""
        self._reopen_camera = False
        if self._camera_off:
            return  # it opens with the new setting when it goes on
        with self.lock:
            self._camera_off = True
            self.stats["fps"] = 0.0
            self._arrivals.clear()
        try:
            self.source.power_down()
        except Exception as e:
            log.warning("Kamera schließen: %s", e)
        log.info("Kamera wird mit geänderter Einstellung neu geöffnet")

    def run(self) -> None:
        out = threading.Thread(target=self._output_loop, name="output", daemon=True)
        out.start()
        threading.Thread(target=self._drift_loop, name="drift", daemon=True).start()
        t_last = time.monotonic()
        unwanted_since: float | None = None
        while not self._halt.is_set():
            if self._reopen_camera:
                self._reopen_camera_now()
            if self._camera_wanted():
                unwanted_since = None
                if self._camera_off:
                    if not self._power_up_camera():
                        continue
                    t_last = time.monotonic()
            else:
                now = time.monotonic()
                unwanted_since = now if unwanted_since is None else unwanted_since
                if now - unwanted_since >= CAMERA_OFF_DELAY:
                    self._power_down_camera()
                if self._camera_off:
                    self._wake.wait(CAMERA_IDLE_POLL)
                    self._wake.clear()
                    continue
            try:
                frame = self.source.read()
            except Exception as e:  # camera hiccup: report and retry
                self.stats["error"] = f"Kamera: {e}"
                log.warning("camera read failed: %s", e)
                time.sleep(0.5)
                continue
            if frame is None:
                time.sleep(0.05)
                continue
            t0 = time.monotonic()
            self._arrivals.append(t0)
            try:
                self.process(frame)
                self.stats["error"] = None
            except Exception as e:
                self.stats["error"] = str(e)
                log.exception("processing failed")
            now = time.monotonic()
            dt = now - t_last
            t_last = now
            if dt > 0:
                self.stats["fps"] = 0.9 * self.stats["fps"] + 0.1 * (1.0 / dt)
            self.stats["process_ms"] = 0.9 * self.stats["process_ms"] + 0.1 * (now - t0) * 1000
            self.stats["frames"] += 1
        out.join(timeout=1.0)
        self.sender.close()
        self.source.close()

    def _output_loop(self) -> None:
        """Fixed-rate clock: advance the smoothing and send to WLED (like HyperHDR's master clock)."""
        next_tick = time.monotonic()
        t_last = next_tick
        while not self._halt.is_set():
            period = 1.0 / max(5.0, min(float(self.cfg.output_fps), 200.0))
            next_tick += period
            delay = next_tick - time.monotonic()
            if delay > 0:
                self._halt.wait(delay)
            else:
                next_tick = time.monotonic()  # fell behind: do not try to catch up
            now = time.monotonic()
            try:
                self.output_tick(now)
            except Exception as e:
                self.stats["error"] = f"Ausgabe: {e}"
                log.exception("output failed")
            dt = now - t_last
            t_last = now
            if dt > 0:
                self.stats["output_fps"] = 0.9 * self.stats["output_fps"] + 0.1 / dt

    def output_tick(self, now: float) -> np.ndarray | None:
        """One output step. Returns what was sent (or None). Public for tests."""
        with self.lock:
            cfg, layout = self.cfg, self.layout
            if self._led_hold is not None:
                packet = self._led_hold
                self.leds = packet
            elif now < self._test_until:
                packet = sides_pattern(layout, cfg.brightness)
            else:
                if not cfg.enabled or self.smoother.current is None or now - self._last_target > TARGET_TIMEOUT:
                    return None
                if cfg.wled_release and self.released:
                    return None  # without packets WLED goes back to its own state after `wled_timeout_s`
                current = self.smoother.update(now)
                packet = self.output.apply(current, self.smoother.settled)
                self.leds = packet
                if (self.smoother.settled and not cfg.continuous_output
                        and now - self._last_sent < KEEPALIVE and np.array_equal(packet, self._last_packet)):
                    return None
            self._last_sent = now
            self._last_packet = packet
            host = cfg.wled_host
        if self.send_enabled and host:
            self.sender.send(host, packet, cfg.wled_timeout_s)
            self.stats["sent"] += 1
        return packet

    def process(self, frame: np.ndarray, now: float | None = None) -> np.ndarray | None:
        """Analyse one camera frame and hand the colors to the smoothing as new targets."""
        frame = self._oriented(frame)
        self._picture_frame_at = time.monotonic()
        with self.lock:
            cfg, matrix, layout = self.cfg, self.matrix, self.layout
            self.frame = frame
            self._frame_seq += 1
            self._frame_cond.notify_all()
            if matrix is None or self._exposure_boost:
                return None
            rect = geometry.rectify(frame, matrix)
            self.rect = rect
            self._picture_level = max(float(rect.mean()) - float(np.mean(cfg.black_level_rgb)), 0.0)
            if self._picture_level > cfg.picture_threshold:
                self._picture_seen = time.monotonic() if now is None else now
            self._update_release(time.monotonic() if now is None else now)
            if cfg.letterbox:
                black_bgr = np.asarray(cfg.black_level_rgb[::-1], dtype=np.int16)
                corrected = np.clip(rect.astype(np.int16) - black_bgr, 0, 255).astype(np.uint8)
                self.active = self.letterbox.update(corrected, time.monotonic() if now is None else now)
            else:
                self.active = (0, 0, rect.shape[1], rect.shape[0])
            if layout.count == 0:
                return None
            key = (self.active, cfg.depth_percent, cfg.inset_percent)
            if key != self._zones_key:
                self._zones = layout.zones(rect.shape[1], rect.shape[0], cfg.depth_percent, self.active, cfg.inset_percent)
                self._zones_key = key
            means = zone_means(rect, self._zones)
            now = time.monotonic() if now is None else now
            colors = self.dark_tone.apply(self.colors.correct(means[self.led_to_zone]), now)
            target = blur_along_strip(colors, blur_sigma(cfg.led_blur))
            self.smoother.set_target(target, now)
            self._last_target = now
            return target

    # --- views for the web UI -----------------------------------------------------------

    def status(self) -> dict:
        with self.lock:
            frame_size = None if self.frame is None else [int(self.frame.shape[1]), int(self.frame.shape[0])]
            return {
                "stats": {k: (round(v, 1) if isinstance(v, float) else v) for k, v in self.stats.items()},
                "timing": self.frame_timing(),
                "wled_error": self.sender.last_error,
                "frame_size": frame_size,
                "active": list(self.active),
                "rect_size": [geometry.RECT_W, geometry.RECT_H],
                "leds": self.leds.tolist(),
                "layout": {"top": self.layout.top, "right": self.layout.right, "bottom": self.layout.bottom,
                           "left": self.layout.left, "zone_of_led": self.led_to_zone.tolist()},
                "testing": time.monotonic() < self._test_until,
                "camera_on": not self._camera_off,
                "wled_released": bool(self.cfg.wled_release and self.released),
                "picture_active": self.picture_active, "picture_level": round(self._picture_level, 1),
                "camera_controls": self.source.supports_controls,
                "camera": {"kind": self.source.kind, "notes": list(self.source.notes),
                           "sensor_hdr": getattr(self.source, "hdr_state", None),
                           "supports_sensor_hdr": bool(self.source.supports_sensor_hdr),
                           "auto_white_balance": bool(self.source.supports_colour_gains)},
                "mqtt": self.mqtt.status() if self.mqtt is not None else {"enabled": False},
                "drift": {k: v for k, v in self.drift.items() if k != "suggested"},
                "color_profile": ({"created": self.cfg.color_profile.get("created"),
                                   **self.cfg.color_profile.get("summary", {})}
                                  if self.cfg.color_profile else None),
                "white_balance": self.last_balance,
                "profile_check": {**self.profile_check, "black_excess": [round(float(v), 2) for v in self.colors.black_excess],
                                  "scale": round(float(self.colors.input_scale), 3)},
                "calibration": dict(self.calibration),
                "eye": self.eye_tuning.state(),
                "config": self.cfg.public_dict(),
            }

    def snapshot_jpeg(self, width: int = 960, crop: tuple[int, int, int, int] | None = None) -> bytes | None:
        """Camera image (optionally a crop x, y, w, h in camera pixels) with the saved corners."""
        with self.lock:
            frame = None if self.frame is None else self.frame.copy()
            corners = list(self.cfg.corners)
        if frame is None:
            return None
        fh, fw = frame.shape[:2]
        x, y, w, h = crop if crop else (0, 0, fw, fh)
        x, y = int(np.clip(x, 0, fw - 1)), int(np.clip(y, 0, fh - 1))
        w, h = int(np.clip(w, 1, fw - x)), int(np.clip(h, 1, fh - y))
        frame = frame[y:y + h, x:x + w]
        scale = width / w
        img = cv2.resize(frame, (width, max(1, int(h * scale))),
                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        if len(corners) == 4:
            pts = ((np.asarray(corners) - [x, y]) * scale).astype(np.int32)
            cv2.polylines(img, [pts], True, (255, 200, 40), 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return buf.tobytes() if ok else None

    def rectified_jpeg(self, scale: int = 3, lines: bool = True) -> bytes | None:
        """The screen as the analysis sees it, with two horizontal lines at the detected top and bottom edge of the
        picture (the film bars lie outside them). Vertical lines only appear when there are bars at the sides.
        `lines=False`: the picture alone (the web page draws its own lines over it, inside the LED overview)."""
        with self.lock:
            rect = None if self.rect is None else self.rect.copy()
            active = self.active
        if rect is None:
            return None
        img = cv2.resize(rect, (rect.shape[1] * scale, rect.shape[0] * scale), interpolation=cv2.INTER_NEAREST)
        h, w = img.shape[:2]
        x0, y0, x1, y1 = (int(v) * scale for v in active)
        yellow = (0, 220, 255)  # BGR
        if lines:
            for y in (y0 + 1, y1 - 2):  # one line at each edge, kept inside the image so it never gets cut off
                y = int(np.clip(y, 1, h - 2))
                cv2.line(img, (0, y), (w - 1, y), yellow, 2)
            if x0 > 0 or x1 < w:
                for x in (x0 + 1, x1 - 2):
                    x = int(np.clip(x, 1, w - 2))
                    cv2.line(img, (x, 0), (x, h - 1), yellow, 2)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return buf.tobytes() if ok else None
