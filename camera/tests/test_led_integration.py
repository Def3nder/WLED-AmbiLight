"""The LED correction in the running program: stored with the calibration, part of the output, in the backups, the web page and
Home Assistant."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam import backups  # noqa: E402
from ambicam.config import CALIBRATION_KEYS, Config  # noqa: E402
from ambicam.ledcal import LedModel, correction_from_model  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.smoothing import OutputStage  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402

try:
    import paho.mqtt.client  # noqa: F401

    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False

LAYOUT = dict(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2)
MODEL = LedModel(2.6, np.array([[0.055, 0.011, 0.002], [0.018, 0.090, 0.011], [0.007, 0.022, 0.080]]), np.zeros(3))
STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
NODE = shutil.which("node")


def stored(extra=None):
    d = {"version": 1, "created": 1_765_000_000, **correction_from_model(MODEL).to_dict(),
         "summary": {"mean": {"before": 20.0, "after": 2.0}, "gamma": 2.6, "white_loss": 0.4}, "patches": []}
    d.update(extra or {})
    return d


def make(path=None, **kw):
    return Ambilight(Config(**LAYOUT, **kw), path, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)


class StorageTest(unittest.TestCase):
    def test_it_is_a_calibration_value_and_lives_in_the_calibration_file(self):
        self.assertIn("led_profile", CALIBRATION_KEYS)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            cfg = Config(**LAYOUT, led_profile=stored())
            cfg.save(path)
            with open(path, encoding="utf-8") as f:
                self.assertNotIn("led_profile", json.load(f))  # the settings stay short and readable
            with open(os.path.join(d, "config.calibration.json"), encoding="utf-8") as f:
                self.assertIn("led_profile", json.load(f))
            self.assertEqual(stored(), Config.load(path).led_profile)

    def test_the_web_gets_a_flag_and_not_the_table(self):
        pub = Config(**LAYOUT, led_profile=stored()).public_dict()
        self.assertIs(pub["led_profile_present"], True)
        self.assertNotIn("led_profile", pub)
        self.assertIs(Config(**LAYOUT).public_dict()["led_profile_present"], False)

    def test_defaults(self):
        cfg = Config()
        self.assertEqual(({}, True), (cfg.led_profile, cfg.led_profile_enabled))


class OutputTest(unittest.TestCase):
    def test_a_stored_correction_is_part_of_the_output_and_can_be_switched_off(self):
        app = make(led_profile=stored())
        self.assertIsNotNone(app.led_correction)
        self.assertIs(app.output.correction, app.led_correction)
        app.update_config({"led_profile_enabled": False})
        self.assertIsNone(app.led_correction)
        self.assertIsNone(app.output.correction)
        app.update_config({"led_profile_enabled": True})
        self.assertIsNotNone(app.led_correction)

    def test_no_profile_no_correction(self):
        self.assertIsNone(make().led_correction)

    def test_a_broken_profile_is_ignored_with_a_message_and_does_not_stop_the_program(self):
        with self.assertLogs("ambicam", level="WARNING") as logs:
            app = make(led_profile={"gamma": 99, "matrix": [[1]], "offset": [0]})
        self.assertIsNone(app.led_correction)
        self.assertTrue(any("LED-Korrektur" in m for m in logs.output))

    def test_the_correction_comes_before_the_brightness_and_the_plain_output_is_unchanged(self):
        corr = correction_from_model(MODEL)
        colors = np.array([[255.0, 255.0, 255.0], [200.0, 120.0, 60.0], [0.0, 0.0, 0.0]])
        plain = OutputStage(0.5, 0.0).apply(colors, True)
        np.testing.assert_array_equal(plain, np.rint(colors * 0.5).astype(np.uint8))
        corrected = OutputStage(0.5, 0.0, correction=corr).apply(colors, True)
        np.testing.assert_array_equal(corrected, np.clip(np.rint(corr.apply(colors) * 0.5), 0, 255).astype(np.uint8))
        self.assertFalse(np.array_equal(plain, corrected))
        self.assertTrue(np.all(corrected[2] == 0))  # black stays black

    def test_an_empty_or_odd_shaped_input_is_not_a_problem(self):
        out = OutputStage(1.0, 0.0, correction=correction_from_model(MODEL))
        self.assertEqual((0, 3), out.apply(np.zeros((0, 3)), True).shape)


class BackupTest(unittest.TestCase):
    def test_a_replaced_led_correction_is_kept_with_its_reason(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            name = backups.make_backup(path, {"led_profile": stored()}, {"led_profile": stored({"created": 5})}, now=1_765_000_000)
            self.assertIsNotNone(name)
            self.assertEqual("LED-Korrektur ersetzt", backups.list_backups(path)[0]["reason"])
            name = backups.make_backup(path, {"led_profile": stored()}, {"led_profile": {}}, now=1_765_000_100)
            self.assertEqual("LED-Korrektur gelöscht", backups.list_backups(path)[0]["reason"])
            self.assertTrue(backups.read_backup(path, name)["led_profile"])

    def test_restoring_brings_it_back_and_switches_it_on(self):
        changes, _ = backups.restore_changes(Config(**LAYOUT, led_profile_enabled=False), {"led_profile": stored(), "corners": [[1, 1]] * 4})
        self.assertEqual(stored(), changes["led_profile"])
        self.assertIs(changes["led_profile_enabled"], True)
        changes, _ = backups.restore_changes(Config(**LAYOUT), {"corners": [[1, 1]] * 4})
        self.assertNotIn("led_profile_enabled", changes)

    def test_a_calibration_with_only_an_led_profile_is_worth_keeping(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNotNone(backups.make_backup(os.path.join(d, "config.json"), {"led_profile": stored()}, {}, now=1_765_000_000))


class WebTest(unittest.TestCase):
    def setUp(self):
        from ambicam.web import serve

        self.app = make(led_profile=stored())
        self.server = serve(self.app, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"} if body is not None else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_the_profile_for_the_page(self):
        status, data = self.call("/api/led-profile")
        self.assertEqual(200, status)
        self.assertEqual({"created", "summary", "patches", "enabled", "eye"}, set(data))
        self.assertIs(data["enabled"], True)
        self.call("/api/config", {"led_profile": {}})
        self.assertEqual(404, self.call("/api/led-profile")[0])

    def test_the_button_starts_the_calibration_and_a_missing_wled_address_is_reported(self):
        status, data = self.call("/api/calibrate-leds", {})
        self.assertEqual((202, {"started": True}), (status, data))
        for _ in range(100):
            cal = self.call("/api/status")[1]["calibration"]
            if not cal.get("running"):
                break
            time.sleep(0.1)
        self.assertEqual("leds", cal["kind"])
        self.assertIn("WLED-Adresse", cal.get("error", ""))

    def test_the_page_has_the_buttons_the_table_and_the_setting(self):
        with open(STATIC, encoding="utf-8") as f:
            html = f.read()
        for needle in ('id="calLeds"', 'id="clearLeds"', 'id="ledBox"', 'id="ledTable"', 'name="led_profile_enabled"', "/api/calibrate-leds",
                       "/api/led-profile", 'leds: "LED-Kalibrierung"', '"#calLeds"', 'if (c.kind === "leds")', "loadLedProfile();"):
            self.assertIn(needle, html, needle)


@unittest.skipUnless(NODE, "Node.js nicht installiert")
class PageTextTest(unittest.TestCase):
    def run_text(self, result: dict) -> list:
        with open(STATIC, encoding="utf-8") as f:
            html = f.read()
        m = re.search(r"(function ledSummaryText\(r\) \{.*?\n\})\nfunction showLedResult", html, re.S)
        self.assertTrue(m, "ledSummaryText not found")
        code = m.group(1) + f"\nconsole.log(JSON.stringify(ledSummaryText({json.dumps(result)})));\n"
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.js")
            with open(p, "w", encoding="utf-8") as f:
                f.write(code)
            proc = subprocess.run([NODE, p], capture_output=True, text=True, timeout=60)
        self.assertEqual(0, proc.returncode, proc.stderr)
        return json.loads(proc.stdout)

    def test_a_taken_over_correction_is_told_in_numbers(self):
        text, kind = self.run_text({"applied": True, "mean": {"before": 14.2, "after": 2.1}, "gamma": 2.6, "white_cast": [0.57, 1.0, 0.92],
                                    "white_loss": 0.44, "warnings": []})
        self.assertEqual("ok", kind)
        for part in ("übernommen", "14.2 → 2.1", "Gamma 2.6", "57 / 100 / 92", "44 %"):
            self.assertIn(part, text)

    def test_the_direct_comparison_is_told_with_its_result(self):
        r = {"applied": True, "mean": {"before": 14.2, "after": 2.1}, "gamma": 1.4, "white_cast": [1, 1, 1], "white_loss": 0, "warnings": []}
        text, _ = self.run_text({**r, "compare": {"used": True, "count": 12, "before": 4.1, "after": 1.3}})
        self.assertIn("12 Farben, vor allem Gelbtöne): ΔE 4.1 → 1.3, übernommen.", text)
        text, _ = self.run_text({**r, "compare": {"used": False, "count": 12, "before": 1.0, "after": 1.1}})
        self.assertIn("nicht übernommen", text)
        self.assertNotIn("direkt verglichen", self.run_text(r)[0])

    def test_warnings_turn_it_into_an_error_style_message_and_a_refusal_shows_its_note(self):
        text, kind = self.run_text({"applied": True, "mean": {"before": 9, "after": 2}, "gamma": 2.2, "white_cast": [1, 1, 1], "white_loss": 0,
                                    "warnings": ["Raumlicht geändert"]})
        self.assertEqual("err", kind)
        self.assertIn("Raumlicht geändert", text)
        text, kind = self.run_text({"applied": False, "note": "Kein Gewinn: so und so"})
        self.assertEqual(("Kein Gewinn: so und so", "err"), (text, kind))


@unittest.skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert")
class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        from fake_broker import FakeBroker

        from ambicam.homeassistant import HomeAssistantBridge

        self.broker = FakeBroker()
        cfg = Config(mqtt_enabled=True, mqtt_host="127.0.0.1", mqtt_port=self.broker.port, led_profile=stored(), **LAYOUT)
        self.app = Ambilight(cfg, None, StillSource(np.zeros((10, 10, 3), np.uint8)))
        self.bridge = HomeAssistantBridge(self.app)
        self.bridge.start()
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/availability") == "online"
                                             and "ambicam/state/letterbox" in b.retained), "keine Zustände angekommen")

    def tearDown(self):
        self.bridge.stop()
        self.broker.close()

    def config_of(self, comp, obj):
        return json.loads(self.broker.retained[f"homeassistant/{comp}/ambicam/{obj}/config"])

    def test_a_button_under_configuration_and_a_switch_under_controls(self):
        b = self.config_of("button", "calibrate_leds")
        self.assertEqual(("LEDs kalibrieren", "config", "PRESS"), (b["name"], b["entity_category"], b["payload_press"]))
        s = self.config_of("switch", "led_profile_enabled")
        self.assertEqual("LED-Korrektur", s["name"])
        self.assertNotIn("entity_category", s)
        self.assertEqual("ON", self.broker.retained["ambicam/state/led_profile_enabled"])

    def test_the_switch_works_live_and_the_button_starts_the_led_calibration(self):
        self.broker.inject("ambicam/set/led_profile_enabled", "OFF")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/led_profile_enabled") == "OFF"))
        self.assertIsNone(self.app.led_correction)
        self.broker.inject("ambicam/set/led_profile_enabled", "ON")
        self.assertTrue(self.broker.wait_for(lambda b: b.retained.get("ambicam/state/led_profile_enabled") == "ON"))
        self.assertIsNotNone(self.app.led_correction)
        self.broker.inject("ambicam/set/calibrate_leds", "PRESS")
        self.assertTrue(self.broker.wait_for(lambda b: self.app.calibration.get("kind") == "leds"))


if __name__ == "__main__":
    unittest.main()
