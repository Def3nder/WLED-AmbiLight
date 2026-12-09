"""Camera thread: frame → rectified screen → edge zones → target colors.
Output thread: smoothing at a fixed rate → brightness/flicker protection → WLED."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import cv2
import numpy as np

from . import geometry
from .colorprofile import ColorProfile
from .colors import ColorPipeline, white_gains, zone_means
from .config import CAMERA_KEYS, Config
from .letterbox import LetterboxDetector
from .smoothing import OutputStage, Smoother
from .sources import FrameSource
from .wled import WledSender, fetch_info, sides_pattern

log = logging.getLogger("ambicam")

TARGET_TIMEOUT = 2.0  # s without camera colors: stop sending, WLED falls back to its own effect
KEEPALIVE = 1.0  # s between packets once the colors have settled
DRIFT_INTERVAL = 30.0  # s between checks whether the camera has moved
DRIFT_SCREEN_DARK = 30.0  # mean brightness of the rectified screen below which the TV counts as off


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
        self._frame_cond = threading.Condition(self.lock)
        self.drift: dict = {"moved": False}
        self._drift_hits = 0
        self.calibration: dict = {"running": False}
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
                profile = ColorProfile.from_dict(c.color_profile)
            except (KeyError, ValueError, TypeError):
                log.warning("Farbprofil in der Einstellung ist unbrauchbar und wird ignoriert")
        self.colors = ColorPipeline(c.black_level_rgb, c.white_gains_rgb, c.saturation, c.black_threshold, profile)
        previous = None if self.smoother is None else self.smoother.current
        self.smoother = Smoother(c.smoothing_mode, c.smoothing_time_ms, c.smoothing_prefilter,
                                 c.spring_stiffness, c.spring_damping, c.scene_cut).seed(previous)
        self.output = OutputStage(c.brightness, c.flicker_threshold)
        self._zones_key = None
        if not c.letterbox:
            self.letterbox.reset()

    def save(self) -> None:
        if self.cfg_path:
            self.cfg.save(self.cfg_path)

    def update_config(self, changes: dict) -> set[str]:
        with self.lock:
            changed = self.cfg.update(changes)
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

    def set_corners(self, corners) -> None:
        ordered = geometry.order_corners(corners)
        self.update_config({"corners": ordered.tolist()})
        self.letterbox.reset()

    # --- calibration --------------------------------------------------------------------

    def autodetect_corners(self):
        """TV switched off (dark against the wall) or showing a bright picture. Returns (corners, method)."""
        frame = self.capture_average(3)
        corners, method = geometry.detect_screen_auto(frame)
        if corners is not None:
            self.set_corners(corners)
            self.drift = {"moved": False, "deviation_percent": 0.0, "checked": time.time()}
            self._drift_hits = 0
        return corners, method

    def capture_average(self, n: int = 5, timeout: float = 5.0) -> np.ndarray:
        """Average of the next `n` camera frames (less noise for calibration)."""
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

    def check_drift(self) -> dict | None:
        """While the TV is off and the room is lit: does the TV still sit where the corners say?"""
        cfg = self.cfg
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

    def _screen_mean(self) -> np.ndarray:
        """Mean RGB of the inner 80 % of the screen in the last raw rectified frame."""
        with self.lock:
            rect = None if self.rect is None else self.rect.copy()
        if rect is None:
            raise RuntimeError("Noch kein entzerrtes Bild – erst die Bildschirmecken festlegen")
        h, w = rect.shape[:2]
        inner = rect[h // 10: h - h // 10, w // 10: w - w // 10]
        return inner.reshape(-1, 3).mean(axis=0)[::-1]

    def calibrate_black(self) -> list[float]:
        """TV shows black: the camera's remaining brightness becomes the black level."""
        black = [round(float(v), 1) for v in self._screen_mean()]
        self.update_config({"black_level_rgb": black})
        return black

    def calibrate_white(self) -> list[float]:
        """TV shows white: gains that make it neutral and nearly full brightness."""
        gains = [round(g, 3) for g in white_gains(self._screen_mean(), self.cfg.black_level_rgb)]
        self.update_config({"white_gains_rgb": gains})
        return gains

    def camera_auto_white(self) -> list[float] | None:
        if not hasattr(self.source, "auto_white_balance"):
            return None
        gains = self.source.auto_white_balance()
        self.update_config({"colour_gains": [round(g, 3) for g in gains]})
        return gains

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

    def run(self) -> None:
        out = threading.Thread(target=self._output_loop, name="output", daemon=True)
        out.start()
        threading.Thread(target=self._drift_loop, name="drift", daemon=True).start()
        t_last = time.monotonic()
        while not self._halt.is_set():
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
            if now < self._test_until:
                packet = sides_pattern(layout, cfg.brightness)
            else:
                if not cfg.enabled or self.smoother.current is None or now - self._last_target > TARGET_TIMEOUT:
                    return None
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
        with self.lock:
            cfg, matrix, layout = self.cfg, self.matrix, self.layout
            self.frame = frame
            self._frame_seq += 1
            self._frame_cond.notify_all()
            if matrix is None:
                return None
            rect = geometry.rectify(frame, matrix)
            self.rect = rect
            if cfg.letterbox:
                black_bgr = np.asarray(cfg.black_level_rgb[::-1], dtype=np.int16)
                corrected = np.clip(rect.astype(np.int16) - black_bgr, 0, 255).astype(np.uint8)
                self.active = self.letterbox.update(corrected)
            else:
                self.active = (0, 0, rect.shape[1], rect.shape[0])
            if layout.count == 0:
                return None
            key = (self.active, cfg.depth_percent, cfg.inset_percent)
            if key != self._zones_key:
                self._zones = layout.zones(rect.shape[1], rect.shape[0], cfg.depth_percent, self.active, cfg.inset_percent)
                self._zones_key = key
            means = zone_means(rect, self._zones)
            target = self.colors.correct(means[self.led_to_zone])
            now = time.monotonic() if now is None else now
            self.smoother.set_target(target, now)
            self._last_target = now
            return target

    # --- views for the web UI -----------------------------------------------------------

    def status(self) -> dict:
        with self.lock:
            frame_size = None if self.frame is None else [int(self.frame.shape[1]), int(self.frame.shape[0])]
            return {
                "stats": {k: (round(v, 1) if isinstance(v, float) else v) for k, v in self.stats.items()},
                "wled_error": self.sender.last_error,
                "frame_size": frame_size,
                "active": list(self.active),
                "rect_size": [geometry.RECT_W, geometry.RECT_H],
                "leds": self.leds.tolist(),
                "layout": {"top": self.layout.top, "right": self.layout.right, "bottom": self.layout.bottom,
                           "left": self.layout.left, "zone_of_led": self.led_to_zone.tolist()},
                "testing": time.monotonic() < self._test_until,
                "camera_controls": self.source.supports_controls,
                "mqtt": self.mqtt.status() if self.mqtt is not None else {"enabled": False},
                "drift": {k: v for k, v in self.drift.items() if k != "suggested"},
                "color_profile": ({"created": self.cfg.color_profile.get("created"),
                                   **self.cfg.color_profile.get("summary", {})}
                                  if self.cfg.color_profile else None),
                "calibration": dict(self.calibration),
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

    def rectified_jpeg(self, scale: int = 3) -> bytes | None:
        with self.lock:
            rect = None if self.rect is None else self.rect.copy()
            active = self.active
        if rect is None:
            return None
        img = cv2.resize(rect, (rect.shape[1] * scale, rect.shape[0] * scale), interpolation=cv2.INTER_NEAREST)
        x0, y0, x1, y1 = (v * scale for v in active)
        cv2.rectangle(img, (x0, y0), (x1 - 1, y1 - 1), (0, 220, 255), 1)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return buf.tobytes() if ok else None
