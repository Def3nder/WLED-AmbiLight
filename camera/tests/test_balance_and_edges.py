"""Brightness balance between the top and the bottom of the TV, and the two lines of the detected picture edge."""

import json
import os
import sys
import unittest
import urllib.request

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam.config import Config  # noqa: E402
from ambicam.layout import BALANCE_MAX, BALANCE_MIN, BALANCE_STEP, LedLayout, balance_weights  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.smoothing import OutputStage  # noqa: E402
from ambicam.sources import SIM_CORNERS, StillSource, render_room  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
LAYOUT = dict(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)


class HeightsTest(unittest.TestCase):
    def setUp(self):
        self.layout = LedLayout(10, 6, 10, 6, "bottom-left", True, 0)

    def test_top_row_is_0_bottom_row_is_1_and_the_sides_run_in_between(self):
        h = self.layout.perimeter_heights()
        self.assertEqual(32, len(h))
        self.assertTrue(np.all(h[:10] == 0.0))  # top
        self.assertTrue(np.all(h[16:26] == 1.0))  # bottom
        right = h[10:16]
        self.assertTrue(np.all(np.diff(right) > 0) and 0 < right[0] < right[-1] < 1)  # right side: top → bottom
        left = h[26:32]
        self.assertTrue(np.all(np.diff(left) < 0) and 0 < left[-1] < left[0] < 1)  # left side: bottom → top
        np.testing.assert_allclose(right, (np.arange(6) + 0.5) / 6)
        np.testing.assert_allclose(left, 1 - (np.arange(6) + 0.5) / 6)

    def test_every_strip_led_gets_the_height_of_its_zone(self):
        for start, clockwise, offset in [("bottom-left", True, 0), ("top-right", False, 3), ("bottom-right", True, 5)]:
            layout = LedLayout(10, 6, 10, 6, start, clockwise, offset)
            self.assertTrue(np.array_equal(layout.led_heights(), layout.perimeter_heights()[layout.led_to_zone()]))
        # LED 1 sits at the bottom-left corner, going clockwise: up the left side, so it starts low and gets higher
        h = self.layout.led_heights()
        self.assertGreater(h[0], 0.8)
        self.assertEqual(0.0, h[6])  # after the 6 LEDs of the left side the top row starts

    def test_an_empty_layout_has_no_heights(self):
        self.assertEqual(0, len(LedLayout(0, 0, 0, 0).led_heights()))


class WeightsTest(unittest.TestCase):
    y = np.array([0.0, 0.25, 0.5, 0.75, 1.0])

    def test_zero_is_the_same_everywhere(self):
        np.testing.assert_array_equal(np.ones(5), balance_weights(self.y, 0.0))

    def test_plus_one_is_all_top_nothing_at_the_bottom(self):
        np.testing.assert_allclose([1.0, 0.75, 0.5, 0.25, 0.0], balance_weights(self.y, 1.0))

    def test_minus_one_is_all_bottom_nothing_at_the_top(self):
        np.testing.assert_allclose([0.0, 0.25, 0.5, 0.75, 1.0], balance_weights(self.y, -1.0))

    def test_in_between_dims_only_the_far_side_and_never_the_near_one(self):
        np.testing.assert_allclose([1.0, 0.875, 0.75, 0.625, 0.5], balance_weights(self.y, 0.5))
        np.testing.assert_allclose([0.6, 0.7, 0.8, 0.9, 1.0], balance_weights(self.y, -0.4))

    def test_mirror_symmetry(self):
        for b in (0.1, 0.5, 0.94):
            np.testing.assert_allclose(balance_weights(self.y, b), balance_weights(1 - self.y, -b))

    def test_values_beyond_the_range_count_as_the_limit(self):
        np.testing.assert_allclose(balance_weights(self.y, 1.0), balance_weights(self.y, 7.0))
        np.testing.assert_allclose(balance_weights(self.y, -1.0), balance_weights(self.y, -3.0))

    def test_a_hundred_steps(self):
        self.assertEqual(100, round((BALANCE_MAX - BALANCE_MIN) / BALANCE_STEP))


class OutputStageTest(unittest.TestCase):
    def test_weights_scale_each_led(self):
        stage = OutputStage(1.0, 0.0, np.array([1.0, 0.5, 0.0]))
        out = stage.apply(np.full((3, 3), 200.0), settled=True)
        self.assertEqual([[200] * 3, [100] * 3, [0] * 3], out.tolist())

    def test_brightness_and_weights_multiply(self):
        out = OutputStage(0.5, 0.0, np.array([1.0, 0.5])).apply(np.full((2, 3), 200.0), settled=True)
        self.assertEqual([[100] * 3, [50] * 3], out.tolist())

    def test_no_weights_changes_nothing(self):
        out = OutputStage(1.0, 0.0).apply(np.full((2, 3), 123.0), settled=True)
        self.assertEqual([[123] * 3] * 2, out.tolist())

    def test_a_wrong_number_of_weights_is_ignored_instead_of_crashing(self):
        out = OutputStage(1.0, 0.0, np.array([0.0, 0.0])).apply(np.full((3, 3), 90.0), settled=True)
        self.assertEqual([[90] * 3] * 3, out.tolist())


class PipelineBalanceTest(unittest.TestCase):
    def make(self, balance):
        frame = render_room(np.full((540, 960, 3), 255, np.uint8), wall=10, distractors=False, seed=1)
        cfg = Config(brightness=1.0, brightness_balance=balance, letterbox=False, saturation=1.0, **LAYOUT)
        app = Ambilight(cfg, None, StillSource(frame), send=False)
        app.set_corners(SIM_CORNERS)
        app.process(frame, now=100.0)
        return app, app.output_tick(100.05)

    def test_zero_lights_top_and_bottom_the_same(self):
        app, packet = self.make(0.0)
        h = app.layout.led_heights()
        self.assertGreater(packet[h == 0].mean(), 200)
        self.assertAlmostEqual(packet[h == 0].mean(), packet[h == 1].mean(), delta=3)

    def test_plus_one_keeps_the_top_and_switches_the_bottom_off(self):
        app, packet = self.make(1.0)
        h = app.layout.led_heights()
        self.assertGreater(packet[h == 0].mean(), 200)
        self.assertEqual(0, int(packet[h == 1].max()))
        top = packet[h == 0].mean()
        for i in np.nonzero((h > 0) & (h < 1))[0]:  # the sides: in a straight line in between
            self.assertAlmostEqual(packet[i].mean() / top, 1 - h[i], delta=0.04)

    def test_minus_one_is_the_other_way_round(self):
        app, packet = self.make(-1.0)
        h = app.layout.led_heights()
        self.assertEqual(0, int(packet[h == 0].max()))
        self.assertGreater(packet[h == 1].mean(), 200)

    def test_changing_it_while_running_takes_effect(self):
        app, packet = self.make(0.0)
        h = app.layout.led_heights()
        app.update_config({"brightness_balance": 0.5})
        frame = app.frame
        app.process(frame, now=101.0)
        packet2 = app.output_tick(101.05)
        self.assertAlmostEqual(packet2[h == 1].mean(), 0.5 * packet2[h == 0].mean(), delta=4)

    def test_setting_default_and_storage(self):
        self.assertEqual(0.0, Config().brightness_balance)
        self.assertIn("brightness_balance", Config().settings_dict())  # a setting of the user, not calibration
        self.assertNotIn("brightness_balance", Config().calibration_dict())
        cfg = Config()
        cfg.update({"brightness_balance": "0.34"})
        self.assertEqual(0.34, cfg.brightness_balance)


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantBalanceTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, **LAYOUT)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: "ambicam/state/camera_enabled" in b.retained))

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def test_slider_next_to_brightness_with_a_hundred_steps(self):
        e = json.loads(self.broker.retained["homeassistant/number/ambicam/brightness_balance/config"])
        self.assertEqual("Helligkeitsverteilung", e["name"])
        self.assertEqual((-1.0, 1.0, 0.02, "slider"), (e["min"], e["max"], e["step"], e["mode"]))
        self.assertEqual(100, round((e["max"] - e["min"]) / e["step"]))
        self.assertNotIn("entity_category", e)  # under "Steuerung" with the other sliders
        self.assertEqual("0.00", self.broker.retained["ambicam/state/brightness_balance"])

    def test_commands_snap_to_steps_clamp_and_echo(self):
        for sent, stored in [("0.5", 0.5), ("-0.5", -0.5), ("0.34", 0.34), ("0.3333", 0.34), ("-1", -1.0), ("1", 1.0),
                             ("7", 1.0), ("-9", -1.0), ("0.011", 0.02), ("0.0099", 0.0), ("0.2000000000000002", 0.2)]:
            self.broker.inject("ambicam/set/brightness_balance", sent)
            self.assertTrue(self.broker.wait_for(lambda b: abs(self.app.cfg.brightness_balance - stored) < 1e-9),
                            f"{sent} → {self.app.cfg.brightness_balance}, expected {stored}")
            self.assertTrue(self.broker.wait_for(
                lambda b: b.retained.get("ambicam/state/brightness_balance") == f"{stored:.2f}"))


class EdgeLinesTest(unittest.TestCase):
    def app_with(self, active, shape=(108, 192)):
        app = Ambilight(Config(**LAYOUT), None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
        app.rect = np.full((*shape, 3), 40, np.uint8)
        app.active = active
        return app

    def decode(self, app, scale=3):
        return cv2.imdecode(np.frombuffer(app.rectified_jpeg(scale), np.uint8), cv2.IMREAD_COLOR)

    @staticmethod
    def is_line(row_bgr):
        """A yellow line: red and green high, blue low (JPEG blurs a little: look at the mean)."""
        b, g, r = row_bgr.reshape(-1, 3).mean(axis=0)
        return r > 180 and g > 150 and b < 90

    def test_two_horizontal_lines_at_the_film_bars(self):
        img = self.decode(self.app_with((0, 12, 192, 96)))
        mid = slice(60, 520)  # leave the corners out
        lines = [y for y in range(img.shape[0]) if self.is_line(img[y, mid])]
        self.assertTrue(any(34 <= y <= 39 for y in lines), lines)  # at 12 * 3
        self.assertTrue(any(284 <= y <= 289 for y in lines), lines)  # at 96 * 3
        self.assertFalse(any(60 < y < 280 for y in lines), "nothing between the lines")
        self.assertFalse(self.is_line(img[150, :5]), "no vertical line without bars at the sides")

    def test_without_bars_the_lines_sit_at_the_image_edge_and_stay_visible(self):
        img = self.decode(self.app_with((0, 0, 192, 108)))
        self.assertTrue(any(self.is_line(img[y, 60:520]) for y in range(0, 4)))
        self.assertTrue(any(self.is_line(img[y, 60:520]) for y in range(img.shape[0] - 4, img.shape[0])))

    def test_bars_at_the_sides_add_thin_vertical_lines(self):
        img = self.decode(self.app_with((24, 0, 168, 108)))
        self.assertTrue(any(self.is_line(img[100:220, x:x + 1]) for x in range(70, 76)))  # at 24 * 3
        self.assertTrue(any(self.is_line(img[100:220, x:x + 1]) for x in range(500, 506)))  # at 168 * 3

    def test_without_lines_it_is_the_picture_alone_in_the_same_size(self):
        app = self.app_with((0, 12, 192, 96))
        plain = cv2.imdecode(np.frombuffer(app.rectified_jpeg(3, lines=False), np.uint8), cv2.IMREAD_COLOR)
        lined = self.decode(app)
        self.assertEqual(lined.shape, plain.shape)
        self.assertFalse(any(self.is_line(plain[y, 60:520]) for y in range(plain.shape[0])))
        self.assertTrue(any(self.is_line(lined[y, 60:520]) for y in range(lined.shape[0])))

    def test_the_web_address_offers_both(self):
        from ambicam.web import serve

        app = self.app_with((0, 12, 192, 96))
        server = serve(app, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.server_address[1]}/rectified.jpg"
        try:
            def get(url):
                with urllib.request.urlopen(url, timeout=10) as r:
                    return cv2.imdecode(np.frombuffer(r.read(), np.uint8), cv2.IMREAD_COLOR)

            with_lines, plain, plain2 = get(base), get(base + "?lines=0"), get(base + "?lines=false&t=5")
            self.assertTrue(any(self.is_line(with_lines[y, 60:520]) for y in range(with_lines.shape[0])))
            for img in (plain, plain2):
                self.assertFalse(any(self.is_line(img[y, 60:520]) for y in range(img.shape[0])))
        finally:
            server.shutdown()
            server.server_close()

    def test_the_size_can_be_asked_for_and_is_limited(self):
        from ambicam.web import serve

        app = self.app_with((0, 12, 192, 96))
        server = serve(app, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.server_address[1]}/rectified.jpg"
        try:
            def size(query):
                with urllib.request.urlopen(base + query, timeout=10) as r:
                    data = r.read()
                img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                return img.shape[1], img.shape[0], len(data)

            small, normal = size("?lines=0&scale=1"), size("")
            self.assertEqual((192, 108), small[:2])  # the resolution of the analysis itself
            self.assertEqual((576, 324), normal[:2])  # the old size stays the default
            self.assertLess(small[2] * 3, normal[2])  # and it is much less to load and to encode
            self.assertEqual((1152, 648), size("?scale=99")[:2])  # limited
            self.assertEqual((192, 108), size("?scale=0")[:2])
            self.assertEqual((576, 324), size("?scale=abc")[:2])  # nonsense: the default, no error
        finally:
            server.shutdown()
            server.server_close()

    def test_no_picture_no_image(self):
        app = Ambilight(Config(**LAYOUT), None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
        self.assertIsNone(app.rectified_jpeg())


class PageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(STATIC, encoding="utf-8") as f:
            cls.html = f.read()

    def test_the_balance_field(self):
        self.assertIn('name="brightness_balance" type="number" step="0.02" min="-1" max="1"', self.html)
        self.assertIn("Helligkeitsverteilung", self.html)

    def test_the_led_view_draws_two_horizontal_lines_instead_of_a_frame(self):
        self.assertIn("tv.y + a[1] / rh * tv.h, tv.y + a[3] / rh * tv.h", self.html)
        self.assertIn("g.lineTo(tv.x + tv.w, yy)", self.html)
        self.assertNotIn("g.strokeRect(tv.x + a[0] / rw * tv.w", self.html)  # the old faint frame is gone

    def test_the_downscaled_picture_sits_inside_the_led_ring_not_below_it(self):
        self.assertNotIn('<img id="rect"', self.html)  # no separate picture under the LED overview any more
        self.assertNotIn('$("#rect")', self.html)
        self.assertIn("g.drawImage(rectBuf, tv.x, tv.y, tv.w, tv.h)", self.html)  # drawn into the area inside the LEDs
        self.assertIn("/rectified.jpg?lines=0&scale=1", self.html)  # no own lines (the canvas draws them), small size
        # the picture is drawn before the LEDs and the lines, so these stay visible on top of it
        self.assertLess(self.html.index("g.drawImage(rectBuf"), self.html.index('g.strokeStyle = "#ffdc00"'))
        self.assertLess(self.html.index('g.strokeStyle = "#ffdc00"'), self.html.index("status.leds.forEach"))
        # no flashing: the ring is drawn from a buffer that only ever holds a finished picture, never from the <img> that is
        # loading, and a new request only starts when the previous one has finished
        self.assertNotIn("g.drawImage(rectImg", self.html)
        self.assertIn('rectBuf.getContext("2d").drawImage(rectImg, 0, 0)', self.html)
        self.assertIn("rectImg.complete) rectImg.src", self.html)
        self.assertNotIn("rectImg.onerror", self.html)  # an error keeps the last good picture (nothing throws it away)
        # the canvas is as high as a 16:9 picture needs, so nothing is stretched
        self.assertIn("(c.clientWidth - 52) * 9 / 16 + 52", self.html)

    def test_the_page_serves_the_field_and_the_value_survives_a_round_trip(self):
        from ambicam.web import serve

        app = Ambilight(Config(**LAYOUT), None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
        server = serve(app, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            req = urllib.request.Request(base + "/api/config", json.dumps({"brightness_balance": 0.3}).encode(),
                                         {"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).read()
            with urllib.request.urlopen(base + "/api/status", timeout=10) as r:
                self.assertEqual(0.3, json.load(r)["config"]["brightness_balance"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
