"""WLED UDP realtime output (https://kno.wled.ge/interfaces/udp-realtime/)."""

from __future__ import annotations

import json
import socket
import time
import urllib.request

import numpy as np

from .layout import LedLayout

PORT = 21324
DRGB = 2
DNRGB = 4
DRGB_MAX = 490
DNRGB_MAX = 489


def build_packets(colors: np.ndarray, timeout_s: int = 2) -> list[bytes]:
    """DRGB for up to 490 LEDs, otherwise DNRGB chunks with start index.

    `timeout_s`: after this many seconds without packets WLED returns to its normal effect.
    """
    rgb = np.asarray(colors, dtype=np.uint8).reshape(-1, 3)
    t = int(np.clip(timeout_s, 1, 255))
    if len(rgb) <= DRGB_MAX:
        return [bytes((DRGB, t)) + rgb.tobytes()]
    packets = []
    for start in range(0, len(rgb), DNRGB_MAX):
        chunk = rgb[start:start + DNRGB_MAX]
        packets.append(bytes((DNRGB, t, start >> 8, start & 0xFF)) + chunk.tobytes())
    return packets


def sides_pattern(layout: LedLayout, brightness: float = 0.6) -> np.ndarray:
    """Top red, right green, bottom blue, left yellow; LED 1–3 white (shows where the strip starts)."""
    side_color = {"top": (255, 0, 0), "right": (0, 255, 0), "bottom": (0, 0, 255), "left": (255, 200, 0)}
    out = np.zeros((layout.count, 3), dtype=np.float64)
    for led in range(layout.count):
        out[led] = (255, 255, 255) if led < 3 else side_color[layout.side_of(layout.perimeter_index(led))]
    return np.clip(np.rint(out * brightness), 0, 255).astype(np.uint8)


class WledSender:
    def __init__(self, port: int = PORT) -> None:
        self.port = port
        self._sock: socket.socket | None = None
        self._host = ""
        self._addr: tuple | None = None
        self._retry_at = 0.0
        self.last_error: str | None = None
        self.sent = 0

    def send(self, host: str, colors: np.ndarray, timeout_s: int = 2) -> None:
        host = host.strip()
        if not host or len(colors) == 0:
            return
        now = time.monotonic()
        if now < self._retry_at:
            return
        try:
            if host != self._host or self._addr is None:
                info = socket.getaddrinfo(host, self.port, socket.AF_INET, socket.SOCK_DGRAM)
                self._addr = info[0][4]
                self._host = host
            if self._sock is None:
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for p in build_packets(colors, timeout_s):
                self._sock.sendto(p, self._addr)
            self.sent += 1
            self.last_error = None
        except OSError as e:
            self.last_error = str(e)
            self._addr = None
            self._retry_at = now + 2.0

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None


def fetch_lit(host: str, timeout: float = 2.0) -> bool:
    """WLED /json/state: is the strip switched on (with its own effect or colour)?"""
    with urllib.request.urlopen(f"http://{host.strip()}/json/state", timeout=timeout) as r:
        state = json.load(r)
    return bool(state.get("on")) and int(state.get("bri") or 0) > 0


def fetch_info(host: str, timeout: float = 2.0) -> dict:
    """WLED /json/info: name, version and configured LED count."""
    with urllib.request.urlopen(f"http://{host.strip()}/json/info", timeout=timeout) as r:
        info = json.load(r)
    leds = info.get("leds", {})
    return {
        "name": info.get("name"),
        "version": info.get("ver"),
        "led_count": leds.get("count"),
        "fps": leds.get("fps"),
        "live": info.get("live"),
    }
