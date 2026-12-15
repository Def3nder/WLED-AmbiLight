"""A browser that resets a connection must not fill the journal with tracebacks (it happens all the time: browsers open
connections ahead of time and close them again). Real errors of the server are still reported."""

import contextlib
import io
import json
import os
import socket
import struct
import sys
import time
import unittest
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam import web  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402


def make_server(bind="127.0.0.1"):
    app = Ambilight(Config(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2), None,
                    StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
    return web.serve(app, bind, 0)


def reset_connection(port: int, send: bytes = b"") -> None:
    """Connect and close with a reset (RST), as a browser does that gives up a connection."""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    if send:
        s.sendall(send)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # close() sends RST instead of FIN
    s.close()


class QuietDisconnectTest(unittest.TestCase):
    def setUp(self):
        self.server = make_server()
        self.port = self.server.server_address[1]
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))

    def served(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/status", timeout=10) as r:
            return json.load(r)

    def test_a_reset_connection_prints_nothing(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for _ in range(5):
                reset_connection(self.port)                       # reset before it said anything
                reset_connection(self.port, b"GET /api/sta")      # reset in the middle of a request line
            time.sleep(0.5)
        self.assertEqual("", err.getvalue(), "no traceback for a connection the browser gave up")

    def test_and_the_server_keeps_serving(self):
        for _ in range(3):
            reset_connection(self.port)
        time.sleep(0.2)
        self.assertIn("config", self.served())

    def test_the_error_handler_is_quiet_for_connection_errors_only(self):
        quiet = (ConnectionResetError(104, "reset"), ConnectionAbortedError(), BrokenPipeError(), TimeoutError("timed out"))
        for exc in quiet:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                try:
                    raise exc
                except Exception:
                    self.server.handle_error(None, ("127.0.0.1", 1234))
            self.assertEqual("", err.getvalue(), type(exc).__name__)

    def test_a_real_error_is_still_reported_with_its_traceback(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                raise ValueError("kaputt im Handler")
            except ValueError:
                self.server.handle_error(None, ("127.0.0.1", 1234))
        self.assertIn("ValueError: kaputt im Handler", err.getvalue())
        self.assertIn("Traceback", err.getvalue())


@unittest.skipUnless(socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"), "kein IPv6")
class DualStackTest(unittest.TestCase):
    def test_the_dual_stack_server_is_just_as_quiet(self):
        server = make_server("0.0.0.0")
        try:
            port = server.server_address[1]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                reset_connection(port)
                time.sleep(0.4)
            self.assertEqual("", err.getvalue())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
