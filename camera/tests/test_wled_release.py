"""WLED is left alone while the TV shows nothing, and taken back when there is a picture again."""

import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import KEEPALIVE, Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402
from ambicam.wled import fetch_lit  # noqa: E402

BLACK = np.zeros((100, 100, 3), np.uint8)


class Clock:
    """The program with its own time: every step is one camera frame and one output step."""

    def __init__(self, test, **kw):
        kw = {"wled_release": True, "picture_off_delay_s": 10.0, "continuous_output": True, "letterbox": False,
              "smoothing_mode": "off", **kw}
        cfg = Config(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2, corners=[[0, 0], [99, 0], [99, 99], [0, 99]], **kw)
        self.app = Ambilight(cfg, None, StillSource(BLACK), send=False)
        self.now = 1000.0
        patch = mock.patch("ambicam.pipeline.time.monotonic", lambda: self.now)
        patch.start()
        test.addCleanup(patch.stop)

    def run(self, level, seconds, step=0.1):
        """Show a gray for a while. Returns whether something was sent, per step."""
        sent = []
        for _ in range(int(round(seconds / step))):
            self.now += step
            self.app.process(np.full_like(BLACK, level))
            sent.append(self.app.output_tick(self.now) is not None)
        return sent


class ReleaseTest(unittest.TestCase):
    def test_it_lets_go_after_the_delay_and_comes_back_with_the_picture(self):
        c = Clock(self)
        self.assertTrue(all(c.run(120, 2)[6:]))
        self.assertTrue(all(c.run(0, 9)))  # a dark scene: still the TV's
        self.assertFalse(any(c.run(0, 5)[15:]))
        self.assertTrue(c.app.status()["wled_released"])
        self.assertFalse(c.app.leds.any())
        back = c.run(120, 2)
        self.assertFalse(back[0])
        self.assertTrue(all(back[7:]))  # within about half a second
        self.assertFalse(c.app.status()["wled_released"])

    def test_after_a_start_with_a_dark_screen_wled_is_free_at_once(self):
        self.assertFalse(any(Clock(self).run(0, 2)))

    def test_reflected_light_does_not_take_wled_back(self):
        c = Clock(self)
        c.run(0, 1)
        self.assertFalse(any(c.run(6, 30)))  # above the threshold of "TV Bild aktiv", below the one for taking back
        self.assertTrue(c.app.picture_active)

    def test_a_flash_does_not_take_wled_back(self):
        c = Clock(self)
        c.run(0, 1)
        for _ in range(5):
            self.assertFalse(any(c.run(200, 0.3)))
            self.assertFalse(any(c.run(0, 0.3)))

    def test_a_dark_film_above_the_threshold_keeps_wled(self):
        c = Clock(self)
        c.run(120, 2)
        self.assertTrue(all(c.run(5, 30)))

    def test_switched_off_it_sends_black_as_before_and_switching_it_off_takes_wled_back(self):
        c = Clock(self, wled_release=False)
        self.assertTrue(all(c.run(0, 20)))
        c.app.update_config({"wled_release": True})
        self.assertFalse(any(c.run(0, 2)))
        c.app.update_config({"wled_release": False})
        self.assertTrue(all(c.run(0, 2)))

    def test_a_resume_threshold_below_the_other_one_cannot_make_it_flap(self):
        c = Clock(self, picture_threshold=10.0, wled_resume_threshold=2.0, picture_off_delay_s=0.0)
        c.run(0, 1)
        self.assertFalse(any(c.run(6, 10)))

    def test_the_led_tests_work_while_it_is_released(self):
        c = Clock(self)
        c.run(0, 1)
        c.app.test_sides(2.0)
        self.assertTrue(all(c.run(0, 1)))
        c.now += 5
        with c.app.led_test():
            self.assertTrue(all(c.run(0, 1)))
        self.assertFalse(any(c.run(0, 1)))

    def test_defaults_and_limits(self):
        cfg = Config()
        self.assertEqual((False, 8.0), (cfg.wled_release, cfg.wled_resume_threshold))
        cfg.update({"wled_resume_threshold": 999})
        self.assertEqual(255.0, cfg.wled_resume_threshold)


class OwnLightTest(unittest.TestCase):
    """While WLED is free its own light on the wall must not look like a moved camera."""

    def serve(self, state):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(state).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"127.0.0.1:{server.server_port}"

    def test_the_state_of_wled_is_read(self):
        self.assertTrue(fetch_lit(self.serve({"on": True, "bri": 128})))
        self.assertFalse(fetch_lit(self.serve({"on": False, "bri": 128})))

    def test_the_drift_check_asks_wled_only_when_nothing_is_sent(self):
        app = Ambilight(Config(wled_host="192.0.2.1"), None, StillSource(BLACK), send=True)
        app._last_packet = np.zeros((12, 3), np.uint8)
        with mock.patch("ambicam.pipeline.fetch_lit", return_value=True) as ask:
            app._last_sent = time.monotonic()
            self.assertFalse(app._leds_light_the_wall())
            ask.assert_not_called()
            app._last_sent -= KEEPALIVE + 5
            self.assertTrue(app._leds_light_the_wall())
        with mock.patch("ambicam.pipeline.fetch_lit", side_effect=OSError):
            self.assertFalse(app._leds_light_the_wall())


if __name__ == "__main__":
    unittest.main()
