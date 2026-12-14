"""The web interface listens on IPv4 and IPv6.

The name ambicam.local has both addresses. A server that only listened on IPv4 made the browser wait ~300 ms before it fell
back to IPv4, on every connection (measured on the Pi: 315 ms to connect instead of 5 ms): the downscaled picture arrived
late and flashed.
"""

import errno
import json
import os
import socket
import sys
import unittest
import urllib.request
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam import web  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402



def machine_can_do_dual_stack() -> bool:
    """Can this machine listen on IPv4 and IPv6 with one socket? Found out with a socket of our own, NOT with the server
    under test: a server that silently fell back to IPv4 must fail the tests, not make them skip."""
    if not (socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY")):
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            s.bind(("::", 0))
        return True
    except OSError:
        return False


DUAL = machine_can_do_dual_stack()


def make_app():
    return Ambilight(Config(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2), None,
                     StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)


def stop(server):
    server.shutdown()
    server.server_close()


def get_status(host, port):
    """One plain HTTP request over a socket of the right family (no name resolution tricks)."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect((host, port))
        s.sendall(b"GET /api/status HTTP/1.0\r\nHost: test\r\n\r\n")
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)


@unittest.skipUnless(DUAL, "kein IPv6 auf diesem Rechner")
class DualStackTest(unittest.TestCase):
    def setUp(self):
        self.server = web.serve(make_app(), "0.0.0.0", 0)
        self.addCleanup(stop, self.server)
        # the machine can do it, so the server must have done it (otherwise: a failure, not a skip)
        self.assertEqual(socket.AF_INET6, self.server.address_family, "the default bind must listen on IPv6 as well")
        self.port = self.server.server_address[1]

    def test_default_bind_listens_on_ipv6(self):
        code, body = get_status("::1", self.port)
        self.assertEqual(200, code)
        self.assertIn("config", body)

    def test_and_still_on_ipv4(self):
        code, body = get_status("127.0.0.1", self.port)
        self.assertEqual(200, code)
        self.assertIn("config", body)

    def test_an_empty_bind_is_the_default_too(self):
        server = web.serve(make_app(), "", 0)
        try:
            self.assertEqual(socket.AF_INET6, server.address_family)
            self.assertEqual(200, get_status("127.0.0.1", server.server_address[1])[0])
        finally:
            stop(server)

    def test_the_page_itself_is_served_over_both(self):
        for host in ("127.0.0.1", "[::1]"):
            with urllib.request.urlopen(f"http://{host}:{self.port}/", timeout=5) as r:
                self.assertIn(b"AmbiCam", r.read(), host)


class BindChoiceTest(unittest.TestCase):
    def test_a_specific_ipv4_address_stays_ipv4_only(self):
        server = web.serve(make_app(), "127.0.0.1", 0)
        try:
            self.assertEqual(socket.AF_INET, server.address_family)
            self.assertEqual(200, get_status("127.0.0.1", server.server_address[1])[0])
            if DUAL:
                with self.assertRaises(OSError):  # nobody answers on IPv6: what the user asked for
                    get_status("::1", server.server_address[1])
        finally:
            stop(server)

    def test_without_ipv6_the_server_falls_back_to_ipv4_instead_of_failing(self):
        for reason in (mock.patch.object(socket, "has_ipv6", False),
                       mock.patch.object(web, "_DualStackServer", side_effect=OSError(errno.EAFNOSUPPORT, "IPv6 aus"))):
            with reason:
                server = web.serve(make_app(), "0.0.0.0", 0)
            try:
                self.assertEqual(socket.AF_INET, server.address_family)
                self.assertEqual(200, get_status("127.0.0.1", server.server_address[1])[0])
            finally:
                stop(server)

    def test_a_busy_port_is_still_reported_instead_of_hidden_by_the_fallback(self):
        first = web.serve(make_app(), "127.0.0.1", 0)
        try:
            if os.name == "nt":  # on Windows a second listener on a busy port is refused
                with self.assertRaises(OSError):
                    web.serve(make_app(), "127.0.0.1", first.server_address[1])
        finally:
            stop(first)


if __name__ == "__main__":
    unittest.main()
