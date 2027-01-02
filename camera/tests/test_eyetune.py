"""Tuning by eye: the session holds TV and strip, saves what was chosen and puts everything back."""

import os
import sys
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402

from ambicam import calibration, eyetune  # noqa: E402
from ambicam.calibration import CalibrationError  # noqa: E402
from ambicam.colorprofile import PATCHES  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.ledcal import LedCorrection  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SimulatedRoom  # noqa: E402

PROFILE = {"version": 1, "created": 1, "summary": {}, "patches": [],
           **LedCorrection([1.0, 1.0, 1.16], np.diag([0.165, 0.29, 1.0]), np.zeros(3), dead=[0, 13, 4]).to_dict()}


class EyeTuningTest(unittest.TestCase):
    def make(self, **kw):
        room = SimulatedRoom(fps=30)
        self.tv = FakeTv(room)
        kw = {"led_profile": PROFILE, "wled_host": "192.0.2.1", "tv_adb_host": "192.0.2.2", "tv_wake_wait_s": 0.0, **kw}
        app = Ambilight(Config(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2, **kw), None, room, send=False)
        app.tv_factory = lambda: self.tv
        self.addCleanup(lambda: app.eye_tuning.active and app.eye_tuning.finish(False))
        return app

    def until(self, check, what=""):
        for _ in range(200):
            if check():
                return
            time.sleep(0.02)
        self.fail(what or "timeout")

    def leds(self, app):
        return None if app._led_hold is None else [int(v) for v in app._led_hold[0]]

    def ended(self, app):
        self.until(lambda: not app.calibration.get("running"), "the session did not end")
        self.assertIsNone(app._led_hold, "the strip must be free again")
        self.assertIn("sleep", self.tv.calls)  # the TV was asleep before

    def test_the_tv_and_the_strip_show_the_colour_and_the_sliders_move_the_strip(self):
        app = self.make()
        eye = app.eye_tuning
        eye.start()
        self.until(lambda: "color(230, 180, 40)" in self.tv.calls)
        self.assertEqual("eye", app.calibration["kind"])
        before = self.leds(app)
        eye.set(0, green=0.5)
        self.until(lambda: self.leds(app) != before)
        self.assertGreater(self.leds(app)[1], before[1])
        self.assertEqual(1, self.tv.calls.count("color(230, 180, 40)"))  # a slider does not bother the TV
        eye.set(4)
        self.until(lambda: "color(255, 255, 255)" in self.tv.calls)
        shown = self.leds(app)
        eye.set(0)
        self.until(lambda: self.leds(app) != shown)
        last = self.leds(app)
        eye.finish(True)
        self.ended(app)
        self.assertTrue(app.calibration["result"]["saved"])
        self.assertEqual(last, [int(round(v)) for v in app.led_correction.apply([230.0, 180.0, 40.0])[0]])  # what was seen is what is used
        eye.start()  # a second time starts where the first one ended
        self.assertEqual(0.5, eye.state()["colours"][0]["green"])
        eye.finish(False)
        self.ended(app)
        self.assertIn("eye", app.cfg.led_profile)

    def test_an_earlier_tuning_with_fewer_colours_goes_on_without_a_jump(self):
        names = {p.name: p.rgb for p in PATCHES}
        old = {"points": [names[n] for n in ("Gold", "Bernstein", "Kerzenlicht", "Haut mittel", "Weiß")],
               "shifts": [[0.15, 0.0], [0.16, 0.0], [0.1, 0.0], [0.11, 0.0], [-0.12, 0.19]]}  # a real one
        app = self.make(led_profile={**PROFILE, "eye": old})
        seen = np.array([names[n] for n in eyetune.COLOURS], float)
        before = app.led_correction.apply(seen)
        app.eye_tuning.start()
        colours = app.eye_tuning.state()["colours"]
        self.assertEqual(9, len(colours))
        self.assertEqual((-0.12, 0.19), (colours[4]["green"], colours[4]["blue"]))
        self.assertLess(colours[5]["green"], 0.0)  # cream: a part of what white has
        app.eye_tuning.finish(True)
        self.ended(app)
        np.testing.assert_allclose(app.led_correction.apply(seen), before, atol=4.0)

    def test_cancelling_and_idling_change_nothing(self):
        for idle in (False, True):
            app = self.make()
            with mock.patch.object(eyetune, "IDLE_S", 0.3 if idle else 900):
                app.eye_tuning.start()
                app.eye_tuning.set(0, green=1.0, blue=-1.0)
                if not idle:
                    app.eye_tuning.finish(False)
                self.ended(app)
            self.assertEqual({"saved": False, "idle": idle}, app.calibration["result"])
            self.assertEqual(PROFILE, app.cfg.led_profile)

    def test_all_sliders_in_the_middle_remove_the_tuning(self):
        app = self.make(led_profile={**PROFILE, "eye": {"points": [[230, 180, 40]], "shifts": [[0.5, 0.0]]}})
        app.eye_tuning.start()
        for i in range(len(eyetune.COLOURS)):
            app.eye_tuning.set(i, green=0, blue=0)
        app.eye_tuning.finish(True)
        self.ended(app)
        self.assertNotIn("eye", app.cfg.led_profile)

    def test_values_are_limited_and_nonsense_is_refused(self):
        app = self.make()
        app.eye_tuning.start()
        app.eye_tuning.set(1, green=7, blue=-7)
        self.assertEqual((1.0, -1.0), tuple(app.eye_tuning.state()["colours"][1][k] for k in ("green", "blue")))
        for bad in (dict(index=9), dict(index=0, green=float("nan")), dict(index=0, blue="x")):
            with self.assertRaises(ValueError):
                app.eye_tuning.set(**bad)
        with self.assertRaises(CalibrationError):
            app.eye_tuning.start()
        with self.assertRaises(CalibrationError):
            calibration.start(app, kind="leds")

    def test_a_tv_that_does_not_answer_is_reported(self):
        app = self.make()
        self.tv.connect = mock.Mock(side_effect=CalibrationError("TV nicht erreichbar"))
        app.eye_tuning.start()
        self.until(lambda: not app.calibration.get("running"))
        self.assertEqual("TV nicht erreichbar", app.calibration["error"])
        self.assertFalse(app.eye_tuning.active)

    def test_what_is_missing_is_said(self):
        for kw, word in ((dict(led_profile={}), "LEDs kalibrieren"), (dict(tv_adb_host=""), "TV-Adresse"), (dict(wled_host=""), "WLED-Adresse")):
            with self.assertRaises(CalibrationError) as cm:
                self.make(**kw).eye_tuning.start()
            self.assertIn(word, str(cm.exception))
        with self.assertRaises(CalibrationError):
            self.make().eye_tuning.set(0)


if __name__ == "__main__":
    unittest.main()
