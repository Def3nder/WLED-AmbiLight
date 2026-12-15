"""The white balance of the camera is set on the screen only: the camera's own automatic looks at the whole picture, and the
room around the TV (lamps, wall, wood) decided its result."""

import json
import os
import sys
import unittest
import urllib.error
import urllib.request

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402

from ambicam import calibration  # noqa: E402
from ambicam.calibration import CalibrationError, run_calibration  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import BALANCE_TOLERANCE, Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402
from ambicam.web import serve  # noqa: E402

LAYOUT = dict(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")


class GainCamera(SimulatedRoom):
    """A camera that sees the TV tinted: weak in red, strong in blue (like the user's), until the red/blue gains correct it.

    Neutral gains at the sensitivities below: red 1/0.45 = 2.22, blue 1/0.70 = 1.43. The picture is gamma-encoded like a real
    camera's, the exposure scales the light, and everything that is not the screen can be tinted (a warm lamp).
    """

    supports_controls = True
    supports_colour_gains = True
    kind = "pi"
    NEUTRAL = (1 / 0.45, 1 / 0.70)

    def __init__(self, sens=(0.45, 1.0, 0.70), room_tint=(1.0, 1.0, 1.0), ccm=None, out_gamma=2.2, **kw):
        super().__init__(fps=60, wall=kw.pop("wall", 120), distractors=True, **kw)
        self.ccm = np.eye(3) if ccm is None else np.asarray(ccm, np.float32)  # mixes the channels after the gains, like a real camera
        self.out_gamma = out_gamma
        self.sens = np.array(sens, float)
        self.room_tint = np.array(room_tint, float)
        self.gains = [1.5, 2.8]
        self.exposure_us = 8333
        self.applied: list[tuple[int, tuple]] = []
        self._outside = np.ones((864, 1536), np.float32)
        cv2.fillConvexPoly(self._outside, SIM_CORNERS.astype(np.int32), 0.0)  # 1 outside the screen, 0 inside

    def apply_controls(self, cfg):
        self.gains = [float(g) for g in cfg.colour_gains]
        self.exposure_us = int(cfg.exposure_us)
        self.applied.append((self.exposure_us, tuple(self.gains)))

    def read(self):
        frame = super().read()
        rgb = frame[..., ::-1].astype(np.float32) / 255.0
        lin = rgb ** 2.2
        if frame.shape[:2] == self._outside.shape:
            lin = np.where(self._outside[..., None] > 0.5, lin * self.room_tint, lin)
        mult = self.sens * np.array([self.gains[0], 1.0, self.gains[1]]) * (self.exposure_us / 8333.0)
        mixed = np.einsum("ij,hwj->hwi", self.ccm, lin * mult)
        out = np.clip(mixed, 0.0, 1.0) ** (1 / self.out_gamma) * 255.0
        return out[..., ::-1].astype(np.uint8)


def setup(room=None, **cfg_kw):
    room = room or GainCamera()
    tv = FakeTv(room)
    kw = dict(corners=SIM_CORNERS.tolist(), tv_adb_host="192.168.1.77", calibration_settle_s=0.05, tv_wake_wait_s=0.0,
              exposure_settle_s=0.05, exposure_us=8333, colour_gains=[1.5, 2.8], **LAYOUT)
    kw.update(cfg_kw)
    app = Ambilight(Config(**kw), None, room, send=False)
    app.tv_factory = lambda: tv
    app.start()
    return app, tv, room


class ScreenWhiteBalanceTest(unittest.TestCase):
    def tearDown(self):
        self.app.stop()
        self.app.join(timeout=2)

    def white(self, tv, room):
        """What the camera makes of the white screen (mean of the inner screen), RGB. The TV was sent back by the balance:
        show white again for this look."""
        tv.show(calibration.PATTERN_WHITE)
        room.read()
        frame = room.read()
        return calibration._inner_mean(frame[238:440, 598:948]).astype(float)

    def test_it_finds_the_neutral_gains_from_the_users_blue_heavy_start(self):
        self.app, tv, room = setup()
        gains = self.app.camera_auto_white(show_white=True)
        self.assertAlmostEqual(GainCamera.NEUTRAL[0], gains[0], delta=0.1 * GainCamera.NEUTRAL[0])
        self.assertAlmostEqual(GainCamera.NEUTRAL[1], gains[1], delta=0.1 * GainCamera.NEUTRAL[1])
        self.assertEqual([round(g, 3) for g in gains], self.app.cfg.colour_gains)  # stored
        info = self.app.last_balance
        self.assertTrue(info["converged"], info)
        self.assertLessEqual(info["rounds"], 7)  # the start, two test steps and a few corrections
        self.assertEqual(info["rounds"], len(info["history"]))
        self.assertEqual([1.5, 2.8], info["history"][0][:2])  # the first measurement is the start
        self.assertLess(abs(info["red_to_green"] - 1.0), BALANCE_TOLERANCE + 1e-9)
        self.assertLess(abs(info["blue_to_green"] - 1.0), BALANCE_TOLERANCE + 1e-9)
        white = self.white(tv, room)
        self.assertLess(white.max() / white.min(), 1.06, f"the white of the screen is neutral now: {white}")

    def test_it_also_works_when_the_camera_mixes_the_channels_and_has_another_tone_curve(self):
        """A color matrix with strong negative terms and a gamma of 1.8: the case where a simple per-channel rule goes wrong."""
        ccm = [[1.6, -0.4, -0.2], [-0.3, 1.5, -0.2], [-0.1, -0.5, 1.6]]
        self.app, tv, room = setup(room=GainCamera(ccm=ccm, out_gamma=1.8))
        self.app.camera_auto_white(show_white=True)
        info = self.app.last_balance
        self.assertTrue(info["converged"], info)
        white = self.white(tv, room)
        self.assertLess(white.max() / white.min(), 1.06, f"neutral: {white} after {info['history']}")

    def test_the_status_carries_the_last_run_so_it_can_be_read_afterwards(self):
        self.app, _, _ = setup()
        self.assertIsNone(self.app.status()["white_balance"])  # nothing run yet
        self.app.camera_auto_white(show_white=True)
        wb = self.app.status()["white_balance"]
        self.assertTrue(wb["converged"])
        self.assertEqual(wb["rounds"], len(wb["history"]))
        for row in wb["history"]:
            self.assertEqual(4, len(row))  # red gain, blue gain, R/G, B/G
        self.assertIn(self.app.cfg.colour_gains, [row[:2] for row in wb["history"]])  # the gains that were kept were measured

    def test_the_white_was_shown_by_the_pi_and_the_tv_goes_back(self):
        self.app, tv, _ = setup()
        self.app.camera_auto_white(show_white=True)
        self.assertEqual(["connect", "wake", "show0", "home", "sleep"], tv.calls)

    def test_it_converges_from_far_away_in_both_directions(self):
        for start in ([0.6, 6.0], [4.5, 0.5], [2.2, 1.4]):
            app, tv, room = setup(colour_gains=start)
            try:
                app.camera_auto_white(show_white=True)
                self.assertTrue(app.last_balance["converged"], (start, app.last_balance))
                white = self.white(tv, room)
                self.assertLess(white.max() / white.min(), 1.06, (start, white))
            finally:
                app.stop()
                app.join(timeout=2)
        self.app, _, _ = setup()  # tearDown needs one

    def test_the_room_around_the_tv_does_not_matter(self):
        """A warm lamp in the room tints everything except the screen: the result must be the same as without it."""
        plain, _, _ = setup(room=GainCamera())
        try:
            g_plain = plain.camera_auto_white(show_white=True)
        finally:
            plain.stop()
            plain.join(timeout=2)
        self.app, _, _ = setup(room=GainCamera(room_tint=(2.5, 1.0, 0.25)))  # very warm, bright surroundings
        g_warm = self.app.camera_auto_white(show_white=True)
        np.testing.assert_allclose(g_warm, g_plain, rtol=0.02)

    def test_white_that_is_clipped_at_the_normal_exposure_is_measured_at_a_shorter_one(self):
        self.app, _, room = setup(exposure_us=40000)  # far too much light for a white screen
        gains = self.app.camera_auto_white(show_white=True)
        info = self.app.last_balance
        self.assertLess(info["measured_at_us"], 40000)
        self.assertTrue(info["converged"], info)
        self.assertAlmostEqual(GainCamera.NEUTRAL[0], gains[0], delta=0.15 * GainCamera.NEUTRAL[0])
        # the exposure of the settings is not touched, and the camera is back to it (with the new gains) afterwards
        self.assertEqual(40000, self.app.cfg.exposure_us)
        self.assertEqual((40000, tuple(round(g, 3) for g in gains)), room.applied[-1])
        self.assertFalse(self.app._exposure_boost)

    def test_the_ladder_of_exposures(self):
        self.app, _, _ = setup(exposure_us=4000)
        self.assertEqual([4000, 2000, 1000, 500, 250, 125], self.app.balance_exposures())
        self.app.update_config({"exposure_us": 150})
        self.assertEqual([150, 100], self.app.balance_exposures())

    def test_without_corners_it_asks_for_them(self):
        self.app, _, _ = setup(corners=[])
        with self.assertRaises(RuntimeError) as ctx:
            self.app.camera_auto_white(show_white=True)
        self.assertIn("ecken", str(ctx.exception))

    def test_white_that_is_clipped_at_every_exposure_says_so_and_changes_nothing(self):
        self.app, tv, room = setup(room=GainCamera(sens=(200.0, 200.0, 200.0)))
        before = list(self.app.cfg.colour_gains)
        with self.assertRaises(CalibrationError) as ctx:
            self.app.camera_auto_white(show_white=True)
        self.assertIn("überbelichtet", str(ctx.exception))
        self.assertEqual(before, self.app.cfg.colour_gains)
        self.assertEqual(["home", "sleep"], tv.calls[-2:])  # and the TV is put back

    def test_a_screen_that_is_too_dark_says_so(self):
        self.app, _, _ = setup(room=GainCamera(sens=(0.002, 0.002, 0.002)))
        with self.assertRaises(CalibrationError) as ctx:
            self.app.camera_auto_white(show_white=True)
        self.assertIn("zu dunkel", str(ctx.exception))

    def test_the_gains_stay_within_their_limits_even_if_the_camera_asks_for_more(self):
        """A camera that would need a red gain of 20: the gain stops at the limit (8) and the run says it did not get there."""
        from ambicam.pipeline import BALANCE_MAX_GAIN, BALANCE_MIN_GAIN

        self.app, _, _ = setup(room=GainCamera(sens=(0.05, 1.0, 0.7)))
        gains = self.app.camera_auto_white(show_white=True)
        self.assertTrue(all(BALANCE_MIN_GAIN <= g <= BALANCE_MAX_GAIN for g in gains), gains)
        self.assertEqual(BALANCE_MAX_GAIN, gains[0])
        self.assertFalse(self.app.last_balance["converged"])

    def test_a_camera_without_colour_gains_does_nothing(self):
        self.app, _, _ = setup(room=SimulatedRoom(fps=30))
        self.assertIsNone(self.app.camera_auto_white(show_white=True))
        self.assertFalse(self.app.status()["camera"]["auto_white_balance"])

    def test_the_status_says_the_pi_style_camera_can_do_it(self):
        self.app, _, _ = setup()
        self.assertTrue(self.app.status()["camera"]["auto_white_balance"])


class OneButtonTest(unittest.TestCase):
    def test_the_whole_calibration_balances_on_the_screen_and_measures_again_afterwards(self):
        room = GainCamera()
        app, tv, _ = setup(room=room, corners=[])
        try:
            result = run_calibration(app, tv, settle_s=0.05, wake_wait_s=0.0)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(GainCamera.NEUTRAL[0], app.cfg.colour_gains[0], delta=0.12 * GainCamera.NEUTRAL[0])
        self.assertAlmostEqual(GainCamera.NEUTRAL[1], app.cfg.colour_gains[1], delta=0.12 * GainCamera.NEUTRAL[1])
        # the software white balance has nothing left to do between the colors: the camera is neutral (all three gains alike)
        gains = app.cfg.white_gains_rgb
        self.assertLess(max(gains) / min(gains), 1.06, gains)
        shows = [c for c in tv.calls if c.startswith("show")]
        self.assertEqual(["show0", "show1", "show0", "show1", "show2"][:4], shows[:4])  # white, black, then again for the balance

    def test_a_camera_without_gains_keeps_the_old_sequence(self):
        room = SimulatedRoom(fps=60, wall=150, distractors=True)
        tv = FakeTv(room)
        app = Ambilight(Config(tv_adb_host="192.168.1.77", calibration_settle_s=0.05, tv_wake_wait_s=0.0, **LAYOUT), None, room, send=False)
        app.start()
        try:
            run_calibration(app, tv, settle_s=0.05, wake_wait_s=0.0)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertEqual(["show0", "show1", "show2"], [c for c in tv.calls if c.startswith("show")])


class WebTest(unittest.TestCase):
    def post(self, app):
        server = serve(app, "127.0.0.1", 0)
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/calibrate",
                                         json.dumps({"what": "camera-awb"}).encode(), {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)
        finally:
            server.shutdown()
            server.server_close()

    def test_the_button_returns_the_gains_and_how_it_went(self):
        app, _, _ = setup()
        try:
            status, body = self.post(app)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertEqual(200, status)
        self.assertEqual(app.cfg.colour_gains, body["colour_gains"])
        self.assertTrue(body["shown"])
        self.assertTrue(body["balance"]["converged"])
        for key in ("rounds", "red_to_green", "blue_to_green", "measured_at_us"):
            self.assertIn(key, body["balance"])
        self.assertNotIn("colour_temperature", body)  # the camera's own estimate is gone with its automatic

    def test_a_camera_without_gains_says_so(self):
        app, _, _ = setup(room=SimulatedRoom(fps=30))
        try:
            status, body = self.post(app)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertEqual(422, status)

    def test_the_page_says_it_was_measured_on_the_screen_only(self):
        with open(STATIC, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("nur am Bildschirm gemessen", html)
        self.assertIn("Gemessen wird nur im Bildschirm", html)
        self.assertNotIn("Kamera schätzt ca.", html)


if __name__ == "__main__":
    unittest.main()
