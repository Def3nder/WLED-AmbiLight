"""Small web interface (standard library only): live view, corner calibration, settings."""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import calibration
from .pipeline import Ambilight

log = logging.getLogger("ambicam.web")
INDEX = Path(__file__).with_name("static") / "index.html"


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
            if path == "/rectified.jpg":
                img = app.rectified_jpeg()
                return self._send(200, img, "image/jpeg") if img else self._json(503, {"error": "Noch keine Ecken festgelegt"})
            if path == "/api/color-profile":
                profile = app.cfg.color_profile
                if not profile:
                    return self._json(404, {"error": "Noch kein Farbprofil"})
                return self._json(200, {"created": profile.get("created"), "summary": profile.get("summary"),
                                        "patches": profile.get("patches"),
                                        "enabled": app.cfg.color_profile_enabled})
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
                    if corners is None:
                        return self._json(422, {"error": "Bildschirm nicht gefunden – TV ausschalten (heller Raum) "
                                                         "oder das weiße Testbild zeigen lassen"})
                    how = "TV aus, dunkel vor heller Wand" if method == "dunkel" else "heller Bildschirm"
                    return self._json(200, {"corners": app.cfg.corners, "method": how})
                if path == "/api/calibrate-auto":
                    calibration.start(app)
                    return self._json(202, {"started": True})
                if path == "/api/calibrate-colors":
                    calibration.start(app, kind="colors")
                    return self._json(202, {"started": True})
                if path == "/api/drift-check":
                    result = app.check_drift()
                    if result is None:
                        return self._json(422, {"error": "Prüfung nur möglich, wenn der TV aus und der Raum hell ist"})
                    return self._json(200, {k: v for k, v in result.items() if k != "suggested"})
                if path == "/api/calibrate":
                    what = body.get("what")
                    if what == "black":
                        return self._json(200, {"black_level_rgb": app.calibrate_black()})
                    if what == "white":
                        return self._json(200, {"white_gains_rgb": app.calibrate_white()})
                    if what == "camera-awb":
                        gains = app.camera_auto_white()
                        if gains is None:
                            return self._json(422, {"error": "Diese Kamera unterstützt das nicht"})
                        return self._json(200, {"colour_gains": gains})
                    return self._json(400, {"error": "what = black | white | camera-awb"})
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


def serve(app: Ambilight, bind: str, port: int) -> ThreadingHTTPServer:
    server = _Server((bind, port), make_handler(app))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    return server
