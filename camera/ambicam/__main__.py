"""python -m ambicam [--config config.json] [--source picamera|0|video.mp4|image:<file>|sim[:<file>]]"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading

from .config import Config
from .homeassistant import HomeAssistantBridge
from .pipeline import Ambilight
from .sources import open_source
from .web import serve


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="ambicam", description="Kamera-Ambilight für WLED")
    p.add_argument("--config", default=os.path.join(os.getcwd(), "config.json"), help="Einstellungsdatei (JSON)")
    p.add_argument("--source", help="Kamera-Quelle, überschreibt 'camera' aus der Einstellung")
    p.add_argument("--no-send", action="store_true", help="nichts an WLED senden (zum Testen)")
    p.add_argument("--port", type=int, help="Port der Weboberfläche")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = Config.load(args.config)
    if not os.path.exists(args.config):
        cfg.save(args.config)
    try:
        source = open_source(args.source or cfg.camera, cfg)
    except RuntimeError as e:
        raise SystemExit(f"Fehler: {e}") from None
    app = Ambilight(cfg, args.config, source, send=not args.no_send)
    bridge = HomeAssistantBridge(app)  # idle until MQTT is enabled in the settings
    bridge.start()
    app.start()
    port = args.port or cfg.web_port
    server = serve(app, cfg.web_bind, port)
    logging.info("Weboberfläche: http://%s:%d/", "localhost" if cfg.web_bind in ("0.0.0.0", "") else cfg.web_bind, port)

    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    done.wait()
    server.shutdown()
    server.server_close()
    bridge.stop()
    app.stop()
    app.join(timeout=3)


if __name__ == "__main__":
    main()
