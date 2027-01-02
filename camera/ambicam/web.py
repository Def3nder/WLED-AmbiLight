"""Small web interface (standard library only): live view, corner calibration, settings."""

from __future__ import annotations

import hmac
import json
import logging
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import calibration
from .pipeline import Ambilight

log = logging.getLogger("ambicam.web")
INDEX = Path(__file__).with_name("static") / "index.html"


def frame_part(jpeg: bytes) -> bytes:
    """One picture of the multipart stream: boundary, headers, the JPEG."""
    return (b"--ambicamframe\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpeg)).encode()
            + b"\r\n\r\n" + jpeg + b"\r\n")


def make_handler(app: Ambilight):
    class Handler(BaseHTTPRequestHandler):
        server_version = "AmbiCam"

        def log_message(self, fmt, *args):  # quiet: the UI polls several times per second
            log.debug("%s - %s", self.address_string(), fmt % args)

        # --- helpers --------------------------------------------------------------------

        def _authorized(self) -> bool:
            token = app.cfg.web_token
            if not token:
                return True
            q = parse_qs(urlparse(self.path).query)
            given = self.headers.get("X-Token") or (q.get("token") or [""])[0]
            return hmac.compare_digest(given, token)

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data) -> None:
            self._send(code, json.dumps(data).encode(), "application/json; charset=utf-8")

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 65536:
                raise ValueError("Anfrage zu groß")
            return json.loads(self.rfile.read(n) or b"{}")

        def _stream(self) -> None:
            """The camera picture as a live MJPEG stream: every new frame is sent as soon as it exists (up to `fps`)."""
            qs = parse_qs(urlparse(self.path).query)

            def number(name, default, lo, hi):
                try:
                    return min(max(float(qs[name][0]), lo), hi)
                except (KeyError, ValueError, IndexError):
                    return default

            fps, width = number("fps", 12.0, 1.0, 25.0), int(number("width", 960, 160, 1920))
            crop = None
            if all(k in qs for k in ("x", "y", "w", "h")):
                crop = tuple(int(number(k, 0, 0, 100000)) for k in ("x", "y", "w", "h"))
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=ambicamframe")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            seq, last_sent = -1, 0.0
            try:
                while not app._halt.is_set():
                    if app.wait_for_frame(seq, timeout=1.0) == seq:
                        continue  # one second without a new camera frame: look again (and notice a closed browser)
                    pause = last_sent + 1.0 / fps - time.monotonic()
                    if pause > 0:
                        time.sleep(pause)  # not faster than `fps`
                    seq = app.frame_seq  # the newest frame, not the one that woke us up
                    jpeg = app.snapshot_jpeg(width, crop)
                    if jpeg is None:
                        continue
                    self.wfile.write(frame_part(jpeg))
                    last_sent = time.monotonic()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass  # the browser closed the picture

        # --- routes ---------------------------------------------------------------------

        def do_GET(self):
            path = urlparse(self.path).path
            if not self._authorized():
                return self._json(401, {"error": "Token fehlt oder falsch"})
            if path == "/":
                return self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
            if path == "/api/status":
                return self._json(200, app.status())
            if path == "/snapshot.jpg":
                qs = parse_qs(urlparse(self.path).query)
                crop = None
                if all(k in qs for k in ("x", "y", "w", "h")):
                    try:
                        crop = tuple(int(float(qs[k][0])) for k in ("x", "y", "w", "h"))
                    except ValueError:
                        crop = None
                img = app.snapshot_jpeg(crop=crop)
                return self._send(200, img, "image/jpeg") if img else self._json(503, {"error": "Noch kein Kamerabild"})
            if path == "/stream.mjpg":
                return self._stream()
            if path == "/rectified.jpg":
                qs = parse_qs(urlparse(self.path).query)
                lines = qs.get("lines", ["1"])[0] not in ("0", "false")
                try:  # 1 = the analysis resolution itself (small and quick to encode); the default 3 is for looking at it
                    scale = max(1, min(int(qs.get("scale", ["3"])[0]), 6))
                except ValueError:
                    scale = 3
                img = app.rectified_jpeg(scale=scale, lines=lines)
                return self._send(200, img, "image/jpeg") if img else self._json(503, {"error": "Noch keine Ecken festgelegt"})
            if path == "/api/color-profile":
                profile = app.cfg.color_profile
                if not profile:
                    return self._json(404, {"error": "Noch kein Farbprofil"})
                return self._json(200, {"created": profile.get("created"), "summary": profile.get("summary"),
                                        "patches": profile.get("patches"), "conditions": profile.get("conditions"),
                                        "check": app.profile_check, "enabled": app.cfg.color_profile_enabled})
            if path == "/api/backups":
                return self._json(200, {"backups": app.list_backups()})
            if path == "/api/led-profile":
                profile = app.cfg.led_profile
                if not profile:
                    return self._json(404, {"error": "Noch keine LED-Korrektur"})
                return self._json(200, {"created": profile.get("created"), "summary": profile.get("summary"),
                                        "patches": profile.get("patches"), "enabled": app.cfg.led_profile_enabled,
                                        "eye": bool(profile.get("eye"))})
            if path == "/api/wled-info":
                try:
                    return self._json(200, app.wled_info())
                except Exception as e:
                    return self._json(502, {"error": f"WLED nicht erreichbar: {e}"})
            return self._json(404, {"error": "unbekannt"})

        def do_POST(self):
            path = urlparse(self.path).path
            if not self._authorized():
                return self._json(401, {"error": "Token fehlt oder falsch"})
            try:
                body = self._body()
                if path == "/api/config":
                    changed = app.update_config(body)
                    return self._json(200, {"changed": sorted(changed)})
                if path == "/api/corners":
                    app.set_corners(body["corners"])
                    return self._json(200, {"corners": app.cfg.corners})
                if path == "/api/autodetect":
                    corners, method = app.autodetect_corners()
                    note = getattr(app, "detect_note", "")
                    if corners is None:
                        return self._json(422, {"error": calibration.detect_not_found_text(note)})
                    return self._json(200, {"corners": app.cfg.corners,
                                            "method": calibration.describe_detect_method(method), "note": note})
                if path == "/api/calibrate-auto":
                    calibration.start(app)
                    return self._json(202, {"started": True})
                if path == "/api/optimize-exposure":
                    calibration.start(app, kind="exposure")
                    return self._json(202, {"started": True})
                if path == "/api/check-pastels":
                    calibration.start(app, kind="pastel")
                    return self._json(202, {"started": True})
                if path == "/api/tv-color":
                    if body.get("home"):
                        app.tv_home()
                    else:
                        rgb = body.get("rgb")
                        if not (isinstance(rgb, list) and len(rgb) == 3 and all(isinstance(v, (int, float)) for v in rgb)):
                            return self._json(400, {"error": "rgb = [r, g, b] erwartet"})
                        app.tv_show_color([max(0, min(255, int(v))) for v in rgb])
                    return self._json(200, {"ok": True})
                if path == "/api/calibrate-colors":
                    calibration.start(app, kind="colors")
                    return self._json(202, {"started": True})
                if path == "/api/calibrate-leds":
                    calibration.start(app, kind="leds")
                    return self._json(202, {"started": True})
                if path == "/api/eye-tune":
                    action, eye = body.get("action"), app.eye_tuning
                    if action == "start":
                        eye.start()
                    elif action == "set":
                        eye.set(body["index"], body.get("green"), body.get("blue"))
                    elif action in ("save", "cancel"):
                        eye.finish(action == "save")
                    else:
                        raise ValueError("action = start | set | save | cancel")
                    return self._json(200, eye.state())
                if path == "/api/drift-check":
                    result = app.check_drift()
                    if result is None:
                        return self._json(422, {"error": "Prüfung nur möglich, wenn der TV und die LEDs aus sind, der Raum hell ist und keine Messung läuft"})
                    return self._json(200, {k: v for k, v in result.items() if k != "suggested"})
                if path == "/api/calibrate":
                    what = body.get("what")
                    if what == "black":
                        value, shown = app.calibrate_black()
                        return self._json(200, {"black_level_rgb": value, "shown": shown})
                    if what == "white":
                        value, shown = app.calibrate_white()
                        return self._json(200, {"white_gains_rgb": value, "shown": shown})
                    if what == "camera-awb":
                        gains = app.camera_auto_white(show_white=bool(app.cfg.tv_adb_host.strip()))
                        if gains is None:
                            return self._json(422, {"error": "Diese Kamera unterstützt das nicht"})
                        return self._json(200, {"colour_gains": gains, "shown": bool(app.cfg.tv_adb_host.strip()),
                                                "balance": getattr(app, "last_balance", None)})
                    return self._json(400, {"error": "what = black | white | camera-awb"})
                if path == "/api/backups/restore":
                    return self._json(200, app.restore_backup(body.get("name")))
                if path == "/api/test-sides":
                    app.test_sides(float(body.get("seconds", 5)))
                    return self._json(200, {"ok": True})
            except (ValueError, KeyError, RuntimeError, calibration.CalibrationError) as e:
                return self._json(400, {"error": str(e)})
            return self._json(404, {"error": "unbekannt"})

    return Handler


class _Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second program share a busy port silently; fail loudly instead.
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address) -> None:
        """A browser that closes or resets a connection (also one it opened ahead of time) is not an error of ours: the standard
        server would print a long traceback into the journal for it. Everything else is reported as usual."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):  # reset, aborted, broken pipe, timed out
            log.debug("Verbindung von %s beendet: %s", client_address[0], exc)
            return
        super().handle_error(request, client_address)


class _DualStackServer(_Server):
    """Listens on IPv4 and IPv6 at once.

    Why: the name ambicam.local (mDNS) points to an IPv4 *and* an IPv6 address. A server that only listens on IPv4 makes the
    browser try IPv6 first, wait about 300 ms, and only then fall back to IPv4, and it does that for every new connection
    (this server closes each connection after its answer). Measured on the Pi: 315 ms to connect instead of 5 ms, which made
    the downscaled picture arrive late and flash.
    """

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)  # also accept IPv4 (as ::ffff:a.b.c.d)
        super().server_bind()


def serve(app: Ambilight, bind: str, port: int) -> ThreadingHTTPServer:
    handler = make_handler(app)
    server = None
    if bind in ("", "0.0.0.0") and socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
        try:
            server = _DualStackServer(("::", port), handler)
        except OSError as e:  # no IPv6 on this machine (or switched off): IPv4 only, as before
            log.info("Kein IPv6 für die Weboberfläche (%s): nur IPv4", e)
    if server is None:
        server = _Server((bind, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    return server
