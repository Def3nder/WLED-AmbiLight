"""Tests: python -m unittest discover -s tests   (run inside camera/)"""

import json
import os
import socket
import sys
import tempfile
import time
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam import geometry, wled  # noqa: E402
from ambicam.colors import ColorPipeline, white_gains, zone_means  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.layout import LedLayout  # noqa: E402
from ambicam.letterbox import LetterboxDetector  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, StillSource, render_room  # noqa: E402

RED, GREEN, BLUE, YELLOW = (0, 0, 255), (0, 255, 0), (255, 0, 0), (0, 210, 255)  # BGR


def edge_content(w=960, h=540, band=80, bars=0):
    """Gray picture with colored edges: top red, right green, bottom blue, left yellow."""
    img = np.full((h, w, 3), 90, np.uint8)
    y0, y1 = bars, h - bars
    img[y0:y0 + band] = RED
    img[y1 - band:y1] = BLUE
    img[y0 + band:y1 - band, :band] = YELLOW
    img[y0 + band:y1 - band, w - band:] = GREEN
    if bars:
        img[:bars] = 0
        img[h - bars:] = 0
    return img


def dominant(rgb):
    r, g, b = (int(v) for v in rgb)
    if r > 120 and g > 100 and b < 90:
        return "yellow"
    if r > 120 and g < 90 and b < 90:
        return "red"
    if g > 120 and r < 90 and b < 90:
        return "green"
    if b > 120 and r < 90 and g < 90:
        return "blue"
    return f"other{(r, g, b)}"


PURE = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255), "yellow": (255, 210, 0)}


def ideal_zone_colors(content, layout, depth=12.0, inset=1.5):
    """What each zone should show, measured on the undistorted content.

    Zones that straddle two colors in the original are marked "other" and not checked.
    """
    ideal = cv2.resize(content, (geometry.RECT_W, geometry.RECT_H), interpolation=cv2.INTER_AREA)
    zones = layout.zones(geometry.RECT_W, geometry.RECT_H, depth, inset_percent=inset)
    out = []
    for c in zone_means(ideal, zones):
        name = min(PURE, key=lambda n: np.linalg.norm(c - PURE[n]))
        out.append(name if np.linalg.norm(c - PURE[name]) < 40 else "other")
    return out


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.layout = LedLayout(3, 2, 3, 2)

    def test_clockwise_from_bottom_left_goes_up_the_left_side(self):
        self.assertEqual([8, 9, 0], [self.layout.perimeter_index(i) for i in range(3)])
        self.assertEqual("left", self.layout.side_of(8))

    def test_counter_clockwise_runs_along_the_bottom(self):
        ccw = LedLayout(3, 2, 3, 2, clockwise=False)
        self.assertEqual([7, 6], [ccw.perimeter_index(i) for i in range(2)])
        self.assertEqual("right", ccw.side_of(ccw.perimeter_index(3)))

    def test_offset(self):
        shifted = LedLayout(3, 2, 3, 2, start="top-left", offset=1)
        self.assertEqual(1, shifted.perimeter_index(0))
        self.assertEqual(0, shifted.perimeter_index(9))

    def test_zones_inside_and_non_empty(self):
        z = LedLayout(60, 34, 60, 34).zones(192, 108, 12, active=(0, 13, 192, 95), inset_percent=1.5)
        self.assertEqual(188, len(z))
        self.assertTrue((z[:, 2] > z[:, 0]).all() and (z[:, 3] > z[:, 1]).all())
        self.assertTrue((z[:, 1] >= 13).all() and (z[:, 3] <= 95).all())

    def test_bad_corner_rejected(self):
        with self.assertRaises(ValueError):
            LedLayout(1, 1, 1, 1, start="middle")


class ColorTest(unittest.TestCase):
    def test_zone_means_match_numpy(self):
        rng = np.random.default_rng(1)
        img = rng.integers(0, 256, (108, 192, 3), dtype=np.uint8)
        zones = np.array([[0, 0, 10, 5], [50, 20, 90, 60], [191, 107, 192, 108]])
        got = zone_means(img, zones)
        for z, m in zip(zones, got):
            ref = img[z[1]:z[3], z[0]:z[2]].reshape(-1, 3).mean(axis=0)[::-1]
            np.testing.assert_allclose(m, ref, atol=1e-9)

    def test_black_threshold_and_level(self):
        p = ColorPipeline(black_rgb=(5, 5, 5), black_threshold=20, saturation=1.0)
        out = p.correct(np.array([[10.0, 12, 8], [205, 105, 55]]))
        np.testing.assert_array_equal(out[0], [0, 0, 0])
        np.testing.assert_allclose(out[1], [200, 100, 50])

    def test_saturation_keeps_luma(self):
        p = ColorPipeline(saturation=1.5, black_threshold=0)
        src = np.array([[150.0, 100, 50]])
        out = p.correct(src)
        luma = np.array([0.2126, 0.7152, 0.0722])
        self.assertAlmostEqual(float((out @ luma)[0]), float((src @ luma)[0]), places=6)
        self.assertGreater(out[0, 0] - out[0, 2], src[0, 0] - src[0, 2])

    def test_white_gains_neutralise(self):
        g = white_gains([200, 250, 125], [10, 10, 10], target=250)
        np.testing.assert_allclose(np.array([190, 240, 115]) * g, [250, 250, 250], rtol=1e-6)


class WledTest(unittest.TestCase):
    def test_drgb(self):
        p = wled.build_packets(np.array([[1, 2, 3], [255, 128, 0]]), timeout_s=2)
        self.assertEqual([bytes([2, 2, 1, 2, 3, 255, 128, 0])], p)

    def test_dnrgb_for_long_strips(self):
        p = wled.build_packets(np.zeros((600, 3)))
        self.assertEqual(2, len(p))
        self.assertEqual(4, p[0][0])
        self.assertEqual(489, (p[1][2] << 8) | p[1][3])
        self.assertEqual(4 + 111 * 3, len(p[1]))

    def test_sides_pattern(self):
        layout = LedLayout(5, 4, 5, 4)
        pat = wled.sides_pattern(layout, brightness=1.0)
        self.assertEqual((255, 255, 255), tuple(pat[0]))
        self.assertEqual((255, 200, 0), tuple(pat[3]))  # still left
        self.assertEqual((255, 0, 0), tuple(pat[4]))  # first top LED


class GeometryTest(unittest.TestCase):
    def test_detects_white_screen_in_room(self):
        frame = render_room(np.full((540, 960, 3), 255, np.uint8), seed=1)
        corners = geometry.detect_screen(frame)
        self.assertIsNotNone(corners)
        self.assertLess(np.abs(corners - SIM_CORNERS).max(), 4.0)

    def test_rectified_edges_have_the_right_colors(self):
        content = edge_content()
        frame = render_room(content, seed=2)
        rect = geometry.rectify(frame, geometry.homography(SIM_CORNERS))
        self.assertEqual((108, 192, 3), rect.shape)
        layout = LedLayout(20, 12, 20, 12)
        rgb = zone_means(rect, layout.zones(192, 108, 12, inset_percent=1.5))
        expected = ideal_zone_colors(content, layout)
        checked = 0
        for p, want in enumerate(expected):
            if want.startswith("other"):
                continue  # zone straddles two colors
            self.assertEqual(want, dominant(rgb[p]), f"zone {p} ({layout.side_of(p)})")
            checked += 1
        self.assertGreater(checked, 56)
        self.assertEqual({"red", "green", "blue", "yellow"}, {e for e in expected if not e.startswith("other")})

    def test_colorful_content_gives_correct_corners_or_none(self):
        from ambicam.sources import demo_content
        for t in (1.0, 7.0):
            corners = geometry.detect_screen(render_room(demo_content(t), seed=4))
            if corners is not None:
                self.assertLess(np.abs(corners - SIM_CORNERS).max(), 6.0)

    def test_plausibility(self):
        self.assertTrue(geometry.plausible_screen(SIM_CORNERS))
        skewed = SIM_CORNERS.copy()
        skewed[2] = [700, 430]
        self.assertFalse(geometry.plausible_screen(skewed))

    def test_order_corners(self):
        shuffled = SIM_CORNERS[[2, 0, 3, 1]]
        np.testing.assert_array_equal(SIM_CORNERS, geometry.order_corners(shuffled))


class LetterboxTest(unittest.TestCase):
    def rect_of(self, content, seed):
        frame = render_room(content, seed=seed)
        return geometry.rectify(frame, geometry.homography(SIM_CORNERS))

    def test_detects_film_bars_and_returns_to_full_frame(self):
        det = LetterboxDetector(delay_s=1.0)
        black = np.array([14, 14, 14], np.int16)  # what the camera sees on a black screen
        t = 0.0
        for i in range(15):
            r = np.clip(self.rect_of(edge_content(bars=70), i).astype(np.int16) - black, 0, 255).astype(np.uint8)
            active = det.update(r, now=t)
            t += 0.2
        self.assertGreater(active[1], 8)  # bar of 70/540 ≈ 14 rows in a 108-row picture
        self.assertLess(active[3], 100)
        self.assertEqual((0, 192), (active[0], active[2]))
        for i in range(15):
            r = np.clip(self.rect_of(edge_content(), 10 + i).astype(np.int16) - black, 0, 255).astype(np.uint8)
            active = det.update(r, now=t)
            t += 0.2
        self.assertEqual((0, 0, 192, 108), active)

    def test_dark_scene_keeps_layout(self):
        det = LetterboxDetector(delay_s=0.5)
        bars = np.zeros((108, 192, 3), np.uint8)
        bars[20:88] = 120
        for i in range(12):
            det.update(bars, now=i * 0.1)
        kept = det.update(np.zeros((108, 192, 3), np.uint8), now=1.3)
        self.assertEqual(14, kept[1])  # the black bands are 20 rows, but no film is wider than 21:9


class CameraErrorTest(unittest.TestCase):
    """Without a camera the program says what to do instead of printing a library traceback."""

    def test_missing_pi_camera_gives_readable_exit(self):
        import types
        from unittest import mock

        from ambicam.__main__ import main

        fake = types.ModuleType("picamera2")

        class Picamera2:
            def __init__(self):
                raise RuntimeError('No camera number 0 found - use "rpicam-hello --list-cameras"')

        fake.Picamera2 = Picamera2
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(sys.modules, {"picamera2": fake}):
            with self.assertRaises(SystemExit) as ctx:
                main(["--config", os.path.join(d, "c.json"), "--source", "picamera"])
        self.assertIn("Keine Raspberry-Pi-Kamera gefunden", str(ctx.exception))
        self.assertIn("--source sim", str(ctx.exception))

    def test_missing_picamera2_package(self):
        from unittest import mock

        from ambicam.sources import PiCameraSource

        with mock.patch.dict(sys.modules, {"picamera2": None}):
            with self.assertRaises(RuntimeError) as ctx:
                PiCameraSource(Config())
        self.assertIn("python3-picamera2", str(ctx.exception))


class ConfigTest(unittest.TestCase):
    def test_round_trip_and_coercion(self):
        cfg = Config()
        changed = cfg.update({"leds_top": "60", "clockwise": "false", "brightness": "0.5", "wled_host": " 10.0.0.9 ",
                              "corners": [[1, 2], [3, 4], [5, 6], [7, 8]], "unknown": 1})
        self.assertEqual({"leds_top", "clockwise", "brightness", "wled_host", "corners"}, changed)
        self.assertEqual((60, False, 0.5, "10.0.0.9"), (cfg.leds_top, cfg.clockwise, cfg.brightness, cfg.wled_host))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            cfg.save(path)
            self.assertEqual(cfg.to_dict(), Config.load(path).to_dict())

    def test_invalid_corner_rejected(self):
        with self.assertRaises(ValueError):
            Config().update({"start_corner": "middle"})


class EndToEndTest(unittest.TestCase):
    """Simulated camera frame → Ambilight thread → real UDP packet on localhost."""

    def test_udp_colors_follow_the_screen_edges(self):
        try:
            rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            rx.bind(("127.0.0.1", wled.PORT))
        except OSError as e:
            self.skipTest(f"UDP-Port {wled.PORT} belegt: {e}")
        rx.settimeout(3)
        content = edge_content()
        cfg = Config(wled_host="127.0.0.1", leds_top=60, leds_right=34, leds_bottom=60, leds_left=34,
                     corners=SIM_CORNERS.tolist(), letterbox=False, smoothing_mode="off", flicker_threshold=0)
        app = Ambilight(cfg, None, StillSource(render_room(content, seed=3), fps=30))
        app.start()
        try:
            data, _ = rx.recvfrom(4096)
        finally:
            app.stop()
            app.join(timeout=2)
            rx.close()
        self.assertEqual(wled.DRGB, data[0])
        leds = np.frombuffer(data[2:], np.uint8).reshape(-1, 3)
        layout = cfg.layout()
        self.assertEqual(layout.count, len(leds))
        expected = ideal_zone_colors(content, layout)
        checked = 0
        for led in range(layout.count):
            want = expected[layout.perimeter_index(led)]
            if want.startswith("other"):
                continue
            self.assertEqual(want, dominant(leds[led] / cfg.brightness), f"LED {led}")
            checked += 1
        self.assertGreater(checked, 170)


if __name__ == "__main__":
    unittest.main()
