"""Live stream of the camera picture (replaces the still image that was reloaded every 0.7 s) and the frame timing."""

import http.client
import os
import sys
import time
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402
from ambicam.web import frame_part, serve  # noqa: E402

BOUNDARY = b"--ambicamframe\r\n"


class StreamReader:
    """Reads the multipart stream from a raw HTTP response and hands out (arrival time, jpeg bytes)."""

    def __init__(self, resp):
        self.fp = resp.fp
        self.fp.raw._sock.settimeout(5) if hasattr(self.fp, "raw") and hasattr(self.fp.raw, "_sock") else None

    def frame(self):
        line = self.fp.readline()
        while line and line != BOUNDARY:
            line = self.fp.readline()
        headers = {}
        while True:
            h = self.fp.readline().strip()
            if not h:
                break
            k, _, v = h.partition(b":")
            headers[k.lower()] = v.strip()
        data = self.fp.read(int(headers[b"content-length"]))
        return time.monotonic(), headers, data


def open_stream(port, query="", timeout=8):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    conn.request("GET", "/stream.mjpg" + query)
    resp = conn.getresponse()
    return conn, resp, StreamReader(resp)


class StreamTest(unittest.TestCase):
    def setUp(self):
        cfg = Config(corners=SIM_CORNERS.tolist(), leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        self.app = Ambilight(cfg, None, SimulatedRoom(fps=30), send=False)
        self.app.start()
        self.server = serve(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        time.sleep(0.3)  # first camera frames

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.stop()
        self.app.join(timeout=2)

    def test_headers_and_jpeg_parts(self):
        conn, resp, reader = open_stream(self.port, "?fps=25&width=320")
        try:
            self.assertEqual(200, resp.status)
            self.assertEqual("multipart/x-mixed-replace; boundary=ambicamframe", resp.getheader("Content-Type"))
            self.assertEqual("no-store", resp.getheader("Cache-Control"))
            _, headers, jpeg = reader.frame()
            self.assertEqual(b"image/jpeg", headers[b"content-type"])
            self.assertEqual(b"\xff\xd8", jpeg[:2])
            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(320, img.shape[1])
        finally:
            conn.close()

    def test_many_different_pictures_per_second_not_one_every_700_ms(self):
        conn, resp, reader = open_stream(self.port, "?fps=25&width=320")
        try:
            frames = [reader.frame() for _ in range(12)]
        finally:
            conn.close()
        span = frames[-1][0] - frames[0][0]
        rate = (len(frames) - 1) / span
        self.assertGreater(rate, 8.0, f"{rate:.1f} Bilder/s")  # the old way gave 1.4
        self.assertGreater(len({f[2] for f in frames}), len(frames) // 2)  # moving content: really new pictures

    def test_fps_limit(self):
        conn, resp, reader = open_stream(self.port, "?fps=2&width=320")
        try:
            reader.frame()
            t0 = time.monotonic()
            n = 0
            while time.monotonic() - t0 < 1.6:
                reader.frame()
                n += 1
        finally:
            conn.close()
        self.assertLessEqual(n, 4)  # 2 per second, not the camera's 30

    def test_crop_and_width(self):
        conn, resp, reader = open_stream(self.port, "?fps=25&width=400&x=500&y=200&w=500&h=250")
        try:
            _, _, jpeg = reader.frame()
        finally:
            conn.close()
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual((200, 400), img.shape[:2])  # 500×250 scaled to 400 wide

    def test_nonsense_parameters_are_clamped_not_fatal(self):
        conn, resp, reader = open_stream(self.port, "?fps=abc&width=99999&x=-5&y=zzz&w=1&h=1")
        try:
            self.assertEqual(200, resp.status)
            _, _, jpeg = reader.frame()
            self.assertEqual(b"\xff\xd8", jpeg[:2])
        finally:
            conn.close()

    def test_closing_the_browser_does_not_hurt_the_server(self):
        conn, resp, reader = open_stream(self.port, "?fps=25&width=320")
        reader.frame()
        conn.close()  # the tab was closed
        time.sleep(0.5)
        for _ in range(3):  # and several more come and go
            c, _, r = open_stream(self.port, "?fps=25&width=320")
            r.frame()
            c.close()
        check = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        check.request("GET", "/api/status")
        self.assertEqual(200, check.getresponse().status)
        check.close()

    def test_two_viewers_at_once(self):
        a = open_stream(self.port, "?fps=25&width=320")
        b = open_stream(self.port, "?fps=25&width=320")
        try:
            self.assertEqual(b"\xff\xd8", a[2].frame()[2][:2])
            self.assertEqual(b"\xff\xd8", b[2].frame()[2][:2])
            self.assertEqual(b"\xff\xd8", a[2].frame()[2][:2])
        finally:
            a[0].close()
            b[0].close()


class SlowCameraTest(unittest.TestCase):
    def test_a_slow_camera_is_not_inflated_to_the_stream_rate(self):
        # camera 5 pictures per second, stream allowed 25: the stream must send each new picture once, not 25 copies
        app = Ambilight(Config(), None, SimulatedRoom(fps=5), send=False)
        app.start()
        server = serve(app, "127.0.0.1", 0)
        time.sleep(0.5)
        try:
            conn, resp, reader = open_stream(server.server_address[1], "?fps=25&width=320")
            first = reader.frame()[0]
            frames = []
            while time.monotonic() - first < 1.6:
                frames.append(reader.frame())
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            app.stop()
            app.join(timeout=2)
        self.assertLessEqual(len(frames), 9, f"{len(frames)} pictures in 1.6 s from a 5-per-second camera")
        self.assertGreaterEqual(len(frames), 4)
        self.assertEqual(len(frames), len({f[2] for f in frames}), "the same picture was sent twice")


class TokenTest(unittest.TestCase):
    def test_stream_needs_the_token_too(self):
        cfg = Config(web_token="geheim")
        app = Ambilight(cfg, None, SimulatedRoom(fps=30), send=False)
        app.start()
        server = serve(app, "127.0.0.1", 0)
        port = server.server_address[1]
        time.sleep(0.3)
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/stream.mjpg")
            self.assertEqual(401, conn.getresponse().status)
            conn.close()
            conn, resp, reader = open_stream(port, "?token=geheim&width=320")
            self.assertEqual(200, resp.status)
            self.assertEqual(b"\xff\xd8", reader.frame()[2][:2])
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            app.stop()
            app.join(timeout=2)


class FrameTimingTest(unittest.TestCase):
    def app(self):
        return Ambilight(Config(), None, SimulatedRoom(fps=30), send=False)

    def feed(self, app, intervals_ms):
        t = time.monotonic() - sum(intervals_ms) / 1000.0 - 0.01
        app._arrivals.clear()
        app._arrivals.append(t)
        for gap in intervals_ms:
            t += gap / 1000.0
            app._arrivals.append(t)

    def test_even_camera(self):
        app = self.app()
        self.feed(app, [33.3] * 90)
        tm = app.frame_timing()
        self.assertAlmostEqual(30.0, tm["fps"], delta=1.0)
        self.assertEqual(0, tm["stalls"])
        self.assertLess(tm["max_gap_ms"], 40)

    def test_one_stall_is_found_and_measured(self):
        app = self.app()
        self.feed(app, [33.3] * 40 + [420.0] + [33.3] * 40)
        tm = app.frame_timing()
        self.assertEqual(1, tm["stalls"])
        self.assertAlmostEqual(420.0, tm["max_gap_ms"], delta=2)
        self.assertAlmostEqual(33.3, tm["median_ms"], delta=1)

    def test_old_frames_fall_out_of_the_window(self):
        app = self.app()
        app._arrivals.extend([time.monotonic() - 60 + i * 0.033 for i in range(50)])
        self.assertEqual(0, app.frame_timing()["frames"])

    def test_status_carries_the_timing_and_a_running_camera_is_even(self):
        app = self.app()
        app.start()
        try:
            time.sleep(1.5)
            tm = app.status()["timing"]
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertGreater(tm["fps"], 15)
        self.assertEqual(0, tm["stalls"])

    def test_wait_for_frame_returns_on_a_new_frame_and_gives_up_after_the_timeout(self):
        app = self.app()  # not started: there are no frames
        t0 = time.monotonic()
        self.assertEqual(0, app.wait_for_frame(0, timeout=0.15))
        self.assertGreaterEqual(time.monotonic() - t0, 0.14)
        app.start()
        try:
            time.sleep(0.3)
            seq = app.frame_seq
            self.assertGreater(seq, 0)
            t0 = time.monotonic()
            self.assertNotEqual(seq, app.wait_for_frame(seq, timeout=2.0))
            self.assertLess(time.monotonic() - t0, 0.5)  # a frame comes every 33 ms
        finally:
            app.stop()
            app.join(timeout=2)


class PartTest(unittest.TestCase):
    def test_part_format(self):
        self.assertEqual(b"--ambicamframe\r\nContent-Type: image/jpeg\r\nContent-Length: 3\r\n\r\nabc\r\n", frame_part(b"abc"))


if __name__ == "__main__":
    unittest.main()
