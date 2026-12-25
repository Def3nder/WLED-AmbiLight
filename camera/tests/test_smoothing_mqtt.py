"""Smoothing, output clock, secret handling and the Home Assistant bridge.

python -m unittest discover -s tests   (MQTT tests need paho-mqtt, otherwise they are skipped)
"""

import json
import os
import sys
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import KEEPALIVE, TARGET_TIMEOUT, Ambilight  # noqa: E402
from ambicam.smoothing import OutputStage, Smoother  # noqa: E402
from ambicam.sources import SIM_CORNERS, StillSource, render_room  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False


def run(smoother, target, seconds, step):
    """Drive a smoother towards `target` for `seconds` with ticks of `step` seconds."""
    t = 0.0
    smoother.set_target(np.array([[0.0, 0, 0]]), t)
    smoother.set_target(np.array([target]), t)
    values = []
    while t < seconds - 1e-9:
        t += step
        values.append(smoother.update(t)[0, 0])
    return values


class SmootherTest(unittest.TestCase):
    def test_off_is_immediate(self):
        self.assertEqual(200.0, run(Smoother("off"), [200.0, 0, 0], 0.02, 0.02)[-1])

    def test_exponential_time_constant(self):
        v = run(Smoother("exponential", time_ms=150), [200.0, 0, 0], 0.15, 0.001)[-1]
        self.assertAlmostEqual(200 * (1 - np.exp(-1)), v, delta=1.0)  # 63 % after one time constant

    def test_exponential_independent_of_tick_rate(self):
        fine = run(Smoother("exponential", time_ms=150), [200.0, 0, 0], 0.2, 0.005)[-1]
        coarse = run(Smoother("exponential", time_ms=150), [200.0, 0, 0], 0.2, 0.05)[-1]
        self.assertAlmostEqual(fine, coarse, delta=0.5)

    def test_spring_defaults_settle_without_overshoot(self):
        values = run(Smoother("spring"), [200.0, 0, 0], 1.5, 0.02)
        self.assertLess(max(values), 200 * 1.03)
        self.assertGreater(values[int(0.5 / 0.02)], 190)  # within 5 % after half a second
        self.assertEqual(200.0, values[-1])  # slightly overdamped: settled after ~1.5 s

    def test_adaptive_follows_scene_cut_at_once_but_damps_noise(self):
        big = run(Smoother("adaptive", time_ms=300, scene_cut=96), [200.0, 0, 0], 0.02, 0.02)[-1]
        self.assertGreater(big, 199)
        s = Smoother("adaptive", time_ms=300, scene_cut=96)
        s.set_target(np.array([[100.0, 100, 100]]), 0.0)
        s.set_target(np.array([[106.0, 100, 100]]), 0.0)
        small = s.update(0.02)[0, 0]
        self.assertLess(small - 100, 1.5)

    def test_prefilter_averages_targets(self):
        s = Smoother("off", prefilter=0.5)
        s.set_target(np.array([[0.0, 0, 0]]), 0.0)
        s.set_target(np.array([[100.0, 0, 0]]), 0.0)
        self.assertEqual(50.0, s.update(0.02)[0, 0])

    def test_settles_and_reports_it(self):
        s = Smoother("exponential", time_ms=50)
        s.set_target(np.array([[0.0, 0, 0]]), 0.0)
        s.set_target(np.array([[80.0, 0, 0]]), 0.0)
        self.assertFalse(s.settled)
        t = 0.0
        while not s.settled and t < 2:
            t += 0.02
            s.update(t)
        self.assertTrue(s.settled)
        self.assertEqual(80.0, s.current[0, 0])

    def test_seed_keeps_colors_after_settings_change(self):
        old = Smoother("off")
        old.set_target(np.array([[10.0, 20, 30]]), 0.0)
        new = Smoother("spring").seed(old.current)
        np.testing.assert_array_equal([[10, 20, 30]], new.current)

    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            Smoother("magic")


class OutputStageTest(unittest.TestCase):
    def test_flicker_threshold_hides_noise_but_passes_real_changes(self):
        o = OutputStage(brightness=1.0, flicker_threshold=2)
        o.apply(np.array([[100.0, 100, 100]]), settled=False)
        noisy = o.apply(np.array([[101.0, 99, 100]]), settled=False)
        np.testing.assert_array_equal([[100, 100, 100]], noisy)  # ±1 camera noise is ignored
        self.assertEqual(103, o.apply(np.array([[103.0, 100, 100]]), settled=False)[0, 0])

    def test_black_always_passes_and_settled_is_exact(self):
        o = OutputStage(brightness=1.0, flicker_threshold=4)
        o.apply(np.array([[2.0, 2, 2]]), settled=False)
        np.testing.assert_array_equal([[0, 0, 0]], o.apply(np.array([[0.2, 0.2, 0.2]]), settled=False))
        o.apply(np.array([[100.0, 0, 0]]), settled=False)
        self.assertEqual(101, o.apply(np.array([[101.0, 0, 0]]), settled=True)[0, 0])

    def test_brightness(self):
        np.testing.assert_array_equal([[100, 50, 25]], OutputStage(0.5, 0).apply(np.array([[200.0, 100, 50]]), True))


class OutputClockTest(unittest.TestCase):
    """Ambilight.output_tick with synthetic time: keep-alive, continuous output, timeout."""

    def make(self, **kw):
        cfg = Config(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6, corners=SIM_CORNERS.tolist(),
                     letterbox=False, wled_host="", smoothing_mode="exponential", smoothing_time_ms=50, **kw)
        app = Ambilight(cfg, None, StillSource(render_room(np.full((540, 960, 3), 120, np.uint8), seed=1)))
        app.process(app.source.read(), now=100.0)
        return app

    def ticks(self, app, start, end, step=0.02):
        sent, t = [], start
        while t < end - 1e-9:
            t += step
            if app.output_tick(t) is not None:
                sent.append(round(t, 3))
        return sent

    def test_settled_output_sends_keepalive_once_per_second(self):
        app = self.make()
        self.ticks(app, 100.0, 100.5)  # settle
        app.process(app.source.read(), now=100.5)
        app.process(app.source.read(), now=101.5)
        sent = self.ticks(app, 100.5, 102.0)
        self.assertLessEqual(len(sent), 3)
        self.assertGreaterEqual(len(sent), 1)
        gaps = np.diff(sent)
        self.assertTrue(all(g >= KEEPALIVE - 0.021 for g in gaps))

    def test_continuous_output_sends_every_tick(self):
        app = self.make(continuous_output=True)
        sent = self.ticks(app, 100.0, 101.0)
        self.assertEqual(50, len(sent))

    def test_stops_when_camera_stops(self):
        app = self.make(continuous_output=True)
        sent = self.ticks(app, 100.0, 100.0 + TARGET_TIMEOUT + 1.0)
        self.assertLessEqual(max(sent), 100.0 + TARGET_TIMEOUT + 0.001)

    def test_disabled_sends_nothing_side_test_still_works(self):
        app = self.make(continuous_output=True, enabled=False)
        self.assertEqual([], self.ticks(app, 100.0, 100.2))
        app._test_until = 200.0
        self.assertEqual(10, len(self.ticks(app, 100.2, 100.4)))


class SecretTest(unittest.TestCase):
    def test_password_never_leaves_and_empty_keeps_it(self):
        cfg = Config()
        cfg.update({"mqtt_password": "geheim"})
        pub = cfg.public_dict()
        self.assertEqual("", pub["mqtt_password"])
        self.assertTrue(pub["mqtt_password_set"])
        cfg.update({"mqtt_password": ""})
        self.assertEqual("geheim", cfg.mqtt_password)
        cfg.update({"mqtt_password": "", "mqtt_password_clear": True})
        self.assertEqual("", cfg.mqtt_password)


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, mqtt_user="ha",
                     mqtt_password="pw", leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        # What the tests read must be there before they start: the bridge publishes discovery, then "online", then its states
        # (the last retained one is "letterbox"). Another thread can publish states while the connect handler is still busy
        # with the discovery, so a state alone proves nothing: wait for "online" (it follows the discovery) and the last state.
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/availability") == "online"
                                             and "ambicam/state/letterbox" in b.retained), "keine Zustände angekommen")

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def test_connect_discovery_and_availability(self):
        conn = self.broker.connects[0]
        self.assertEqual(("ha", "pw"), (conn["username"], conn["password"]))
        self.assertEqual(("ambicam/availability", "offline", True), conn["will"])
        self.assertEqual("online", self.broker.retained["ambicam/availability"])
        switch = json.loads(self.broker.retained["homeassistant/switch/ambicam/camera_enabled/config"])
        self.assertEqual("ambicam_camera_enabled", switch["unique_id"])
        self.assertEqual("ambicam/set/camera_enabled", switch["command_topic"])
        self.assertEqual("AmbiCam", switch["device"]["name"])
        self.assertNotIn("homeassistant/switch/ambicam/enabled/config", self.broker.retained)  # the Ambilight switch is gone
        select = json.loads(self.broker.retained["homeassistant/select/ambicam/smoothing_mode/config"])
        self.assertIn("Feder (wie HyperHDR)", select["options"])
        for comp, obj in [("number", "brightness"), ("button", "test_sides"), ("binary_sensor", "wled"),
                          ("sensor", "fps"), ("switch", "letterbox")]:
            self.assertIn(f"homeassistant/{comp}/ambicam/{obj}/config", self.broker.retained)
        self.assertEqual("ON", self.broker.retained["ambicam/state/camera_enabled"])
        self.assertEqual("80", self.broker.retained["ambicam/state/brightness"])

    def test_everything_you_change_while_watching_is_under_controls(self):
        """Home Assistant shows entities without a category under "Controls"; only setup items go to "Configuration"."""
        def category(comp, obj):
            return json.loads(self.broker.retained[f"homeassistant/{comp}/ambicam/{obj}/config"]).get("entity_category")

        for comp, obj in [("switch", "camera_enabled"), ("number", "brightness"), ("select", "smoothing_mode"),
                          ("number", "smoothing_time"), ("number", "saturation"), ("number", "vibrance"), ("number", "color_gain"),
                          ("switch", "letterbox"), ("number", "brightness_balance"), ("number", "dark_tone"), ("number", "gain_knee")]:
            self.assertIsNone(category(comp, obj), f"{obj} must not be hidden under Configuration")
        self.assertEqual("config", category("button", "calibrate"))
        self.assertEqual("config", category("button", "calibrate_corners"))  # setup button: under "Configuration"
        self.assertEqual("diagnostic", category("sensor", "fps"))

    def test_commands_change_settings_and_echo_state(self):
        self.broker.inject("ambicam/set/letterbox", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/letterbox") == "OFF"))
        self.assertFalse(self.app.cfg.letterbox)
        self.broker.inject("ambicam/set/brightness", "40")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/brightness") == "40"))
        self.assertAlmostEqual(0.4, self.app.cfg.brightness)
        self.broker.inject("ambicam/set/smoothing_mode", "Exponentiell")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/smoothing_mode") == "Exponentiell"))
        self.assertEqual("exponential", self.app.cfg.smoothing_mode)
        self.broker.inject("ambicam/set/test_sides", "PRESS")
        self.assertTrue(self.broker.wait_for(lambda b: self.app._test_until > time.monotonic()))

    def test_second_client_acting_as_home_assistant(self):
        import paho.mqtt.client as mqtt

        got = {}
        if hasattr(mqtt, "CallbackAPIVersion"):
            ha = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="homeassistant")
        else:
            ha = mqtt.Client(client_id="homeassistant")
        ha.on_message = lambda c, u, msg: got.__setitem__(msg.topic, msg.payload.decode())
        ha.connect("127.0.0.1", self.broker.port)
        ha.subscribe("homeassistant/#")
        ha.subscribe("ambicam/state/#")
        ha.loop_start()
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and sum(t.startswith("homeassistant/") for t in got) < 15:
                time.sleep(0.05)
            self.assertEqual(29, sum(t.startswith("homeassistant/") for t in got))  # all entities discovered (29) (no Ambilight switch; plus "TV Bild aktiv", its delay, "Farbtemperatur" and "Farbton")
            self.assertNotIn("homeassistant/switch/ambicam/enabled/config", got)  # a client that connects later never sees the old entity
            self.assertEqual("Feder (wie HyperHDR)", got.get("ambicam/state/smoothing_mode"))
            ha.publish("ambicam/set/brightness", "55")
            self.assertTrue(self.broker.wait_for(lambda b: abs(self.app.cfg.brightness - 0.55) < 1e-9))
        finally:
            ha.loop_stop()
            ha.disconnect()

    def test_settings_from_web_reach_home_assistant(self):
        self.app.update_config({"letterbox": False})
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/letterbox") == "OFF"))

    def test_stop_marks_offline(self):
        self.bridge.stop()
        self.assertEqual("offline", self.broker.retained["ambicam/availability"])

    def test_bad_command_reports_error(self):
        self.broker.inject("ambicam/set/brightness", "hell")
        self.assertTrue(self.broker.wait_for(lambda b: self.bridge.error is not None))
        self.assertIn("brightness", self.bridge.error)


if __name__ == "__main__":
    unittest.main()
