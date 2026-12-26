"""Automatic corner detection, drift warning and one-button calibration (simulated TV, stub adb)."""

import os
import sys
import tempfile
import textwrap
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam import calibration, geometry  # noqa: E402
from ambicam.calibration import AdbTv, CalibrationError, TvState, run_calibration  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom, render_room  # noqa: E402

BLACK = np.zeros((540, 960, 3), np.uint8)
WHITE = np.full((540, 960, 3), 255, np.uint8)


def edges_pattern():
    """Same picture as PatternActivity pattern 2 (BGR)."""
    img = np.full((540, 960, 3), 90, np.uint8)
    band = int(540 * 0.15)
    img[:band] = (0, 0, 255)
    img[-band:] = (255, 0, 0)
    img[band:-band, :band] = (0, 210, 255)
    img[band:-band, -band:] = (0, 255, 0)
    return img


PATTERNS = {0: WHITE, 1: BLACK, 2: edges_pattern()}


def tv_that_cannot_be_reached(app):
    """A TV address is set, but the TV does not answer: corner detection then falls back to the screen as it looks
    (the detection itself needs an address: it rests on a full-screen white picture)."""
    class Unreachable:
        def connect(self):
            raise CalibrationError("TV per adb nicht erreichbar")

    app.update_config({"tv_adb_host": "192.168.1.77"})
    app.tv_factory = lambda: Unreachable()


class FakeTv:
    """Stands in for AdbTv and switches what the simulated room's TV shows."""

    def __init__(self, room: SimulatedRoom, upside_down: bool = False, state: TvState | None = None,
                 overlay: bool = False) -> None:
        self.overlay, self.overlay_active = overlay, False  # overlay: the TV can show windows above the running app
        self.overlay_ever = False  # did anything ask for such a window?
        self.initial = state or TvState("Asleep")  # what the TV was doing before the measurement
        self.room, self.upside_down, self.awake, self.calls = room, upside_down, not self.initial.asleep, []
        self.probe_stopped = False
        room.set_content(None, screen_on=False)

    def state(self):
        if self.awake and self.initial.asleep:  # a test that switched the TV on by hand
            return TvState("Awake", "com.google.android.apps.tv.launcherx/com.google.android.apps.tv.launcherx.home.HomeActivity")
        return self.initial

    def neutral_packages(self):
        return {"dev.ambilight.probe", "com.google.android.apps.tv.launcherx", "com.android.systemui"}

    def resume(self, component):
        self.calls.append(f"resume {component}")

    def stop_probe(self):
        self.probe_stopped = True

    def hide_overlay(self):
        if self.overlay_active:
            self.calls.append("hide_overlay")
            self.overlay_active = False

    def connect(self):
        self.calls.append("connect")

    def is_awake(self):
        return self.awake

    def wake(self):
        self.calls.append("wake")
        self.awake = True

    def sleep(self):
        self.calls.append("sleep")
        self.awake = False
        self.room.set_content(None, screen_on=False)

    def home(self):
        self.calls.append("home")
        self.room.set_content(np.full((540, 960, 3), 70, np.uint8))

    def show(self, pattern, overlay=False):
        self.calls.append(f"show{pattern}")
        self.overlay_ever = self.overlay_ever or overlay
        self.overlay_active = self.overlay and overlay  # only if the TV can and the caller asks for a window above the app
        img = PATTERNS[pattern]
        self.room.set_content(img[::-1, ::-1].copy() if self.upside_down else img, True)

    def show_color(self, rgb):
        self.calls.append(f"color{tuple(rgb)}")
        self.overlay_active = False  # like AdbTv.show_color: a color is always the opaque full-screen picture
        r, g, b = rgb
        self.room.set_content(np.full((540, 960, 3), (b, g, r), np.uint8), True)


def err(a, b):
    return float(np.abs(np.asarray(a, dtype=float) - np.asarray(b, dtype=float)).max())


class DetectionTest(unittest.TestCase):
    def test_switched_off_tv_in_daylight_despite_distractors(self):
        frame = render_room(BLACK, wall=160, distractors=True, seed=1)
        candidates = geometry.detect_dark_candidates(frame)
        self.assertEqual(1, len(candidates), "speaker, picture frame, sideboard must not count")
        self.assertLess(err(candidates[0], SIM_CORNERS), 4.0)
        corners, method = geometry.detect_screen_auto(frame)
        self.assertEqual("dunkel", method)

    def test_dark_room_finds_nothing_rather_than_something_wrong(self):
        frame = render_room(BLACK, wall=20, distractors=True, seed=2)
        corners, _ = geometry.detect_screen_auto(frame)
        if corners is not None:  # if anything, then the TV itself
            self.assertLess(err(corners, SIM_CORNERS), 4.0)

    def test_whole_frame_is_never_a_screen(self):
        bright = np.full((864, 1536, 3), 150, np.uint8)
        self.assertIsNone(geometry.detect_screen(bright))
        self.assertEqual([], geometry.detect_dark_candidates(np.full((864, 1536, 3), 10, np.uint8)))

    def test_white_test_picture_in_dark_room(self):
        corners, method = geometry.detect_screen_auto(render_room(WHITE, wall=30, distractors=True, seed=3))
        self.assertEqual("hell", method)
        self.assertLess(err(corners, SIM_CORNERS), 4.0)

    def test_difference_of_white_and_black_in_daylight(self):
        white = render_room(WHITE, wall=170, distractors=True, seed=4)
        black = render_room(BLACK, wall=170, distractors=True, seed=5)
        self.assertLess(err(geometry.detect_screen_from_difference(white, black), SIM_CORNERS), 3.0)

    def test_refine_keeps_corner_when_refinement_runs_away(self):
        gray = np.full((100, 100), 128, np.uint8)  # featureless: sub-pixel search has nothing to snap to
        start = np.array([[20, 20], [80, 20], [80, 60], [20, 60]], np.float32)
        self.assertLess(err(geometry.refine_corners(gray, start), start), 4.0 + 1e-6)


class DriftTest(unittest.TestCase):
    def app_with(self, corners, screen_on=False):
        room = SimulatedRoom(fps=1000, wall=160, distractors=True)
        room.set_content(np.full((540, 960, 3), 200, np.uint8) if screen_on else None, screen_on=screen_on)
        cfg = Config(corners=np.asarray(corners).tolist(), leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        app = Ambilight(cfg, None, room)
        app.process(room.read())
        return app

    def test_moved_camera_is_reported_after_two_checks(self):
        app = self.app_with(SIM_CORNERS + np.float32([18, 10]))
        first = app.check_drift()
        self.assertFalse(first["moved"])  # one sighting is not enough
        second = app.check_drift()
        self.assertTrue(second["moved"])
        self.assertGreater(second["deviation_percent"], 2.0)
        self.assertLess(err(second["suggested"], SIM_CORNERS), 4.0)

    def test_correct_corners_are_fine(self):
        app = self.app_with(SIM_CORNERS)
        app.check_drift()
        self.assertFalse(app.check_drift()["moved"])

    def test_no_check_while_tv_is_on(self):
        self.assertIsNone(self.app_with(SIM_CORNERS, screen_on=True).check_drift())

    SHIFTED = SIM_CORNERS + np.float32([18, 10])

    def light(self, app, level):
        app._last_packet = np.full((app.layout.count, 3), level, np.uint8)
        app._last_sent = time.monotonic()

    def test_no_check_during_a_measurement(self):
        app = self.app_with(self.SHIFTED)
        app.calibration = {"running": True, "kind": "leds"}
        self.assertIsNone(app.check_drift())
        app.calibration = {"running": False}
        with app.led_test():
            self.assertIsNone(app.check_drift())
        with app.holding_leds():
            self.assertIsNone(app.check_drift())
        self.assertEqual(0, app._drift_hits)
        self.assertIsNotNone(app.check_drift())

    def test_a_deviation_while_the_leds_light_the_wall_is_no_alarm(self):
        app = self.app_with(self.SHIFTED)
        self.light(app, 120)
        self.assertIsNone(app.check_drift())
        self.assertIsNone(app.check_drift())
        self.assertFalse(app.drift["moved"])
        self.light(app, 0)
        app.check_drift()
        self.assertTrue(app.check_drift()["moved"])

    def test_a_match_clears_the_warning_even_with_lit_leds(self):
        app = self.app_with(SIM_CORNERS)
        app.drift, app._drift_hits = {"moved": True}, 2
        self.light(app, 120)
        self.assertFalse(app.check_drift()["moved"])

    def test_set_corners_clear_the_warning_even_if_they_are_the_same(self):
        for corners in (SIM_CORNERS, self.SHIFTED):
            app = self.app_with(self.SHIFTED)
            app.check_drift()
            self.assertTrue(app.check_drift()["moved"])
            app.set_corners(corners)
            self.assertFalse(app.drift["moved"])
            self.assertEqual(0, app._drift_hits)


class CalibrationFlowTest(unittest.TestCase):
    def run_flow(self, upside_down=False):
        room = SimulatedRoom(fps=60, wall=150, distractors=True)
        tv = FakeTv(room, upside_down=upside_down)
        cfg = Config(leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        app = Ambilight(cfg, None, room, send=False)
        app.start()
        try:
            result = run_calibration(app, tv, settle_s=0.15, wake_wait_s=0.0)
        finally:
            app.stop()
            app.join(timeout=2)
        return app, tv, result

    def test_full_calibration(self):
        app, tv, result = self.run_flow()
        self.assertTrue(result["ok"], result)
        self.assertEqual({"top": "red", "right": "green", "bottom": "blue", "left": "yellow"}, result["edges"])
        self.assertLess(err(app.cfg.corners, SIM_CORNERS), 3.0)
        self.assertTrue(all(3 < v < 10 for v in app.cfg.black_level_rgb), app.cfg.black_level_rgb)  # sim: +6
        self.assertTrue(all(1.0 < g < 1.15 for g in app.cfg.white_gains_rgb), app.cfg.white_gains_rgb)
        self.assertEqual(["connect", "wake", "show0", "show1", "show2", "home", "sleep"], tv.calls)

    def test_upside_down_camera_is_corrected(self):
        app, _, result = self.run_flow(upside_down=True)
        self.assertTrue(result["ok"], result)
        self.assertIn("kopfüber", result["note"])
        self.assertLess(err(app.cfg.corners, np.roll(SIM_CORNERS, 2, axis=0)), 3.0)

    def test_background_start_reports_progress_and_result(self):
        room = SimulatedRoom(fps=60, wall=150)
        tv = FakeTv(room)
        app = Ambilight(Config(calibration_settle_s=0.1), None, room, send=False)
        app.start()
        try:
            calibration.start(app, tv)
            with self.assertRaises(CalibrationError):
                calibration.start(app, tv)  # only one at a time
            deadline = time.monotonic() + 20
            while app.calibration.get("running") and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertFalse(app.calibration["running"])
        self.assertTrue(app.calibration["result"]["ok"], app.calibration)


STUB = textwrap.dedent("""
    import os, sys
    args = sys.argv[1:]
    with open(os.environ["ADB_STUB_LOG"], "a", encoding="utf-8") as f:
        f.write(" ".join(args) + "\\n")
    state = os.environ.get("ADB_STUB_STATE", "device")
    if args[:1] == ["connect"]:
        print("failed to authenticate" if state == "unauthorized" else "connected to " + args[1])
    elif args[-1:] == ["get-state"]:
        print(state)
    elif "pm list packages" in " ".join(args):
        print("package:dev.ambilight.probe")
    elif "dumpsys power" in " ".join(args):
        print("  mWakefulness=Asleep")
""")


class AdbTvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stub = os.path.join(self.tmp.name, "adb_stub.py")
        self.log = os.path.join(self.tmp.name, "calls.log")
        with open(self.stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        os.environ["ADB_STUB_LOG"] = self.log
        os.environ["ADB_STUB_STATE"] = "device"

    def tearDown(self):
        self.tmp.cleanup()

    def calls(self):
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def test_commands(self):
        tv = AdbTv("192.168.1.77", adb=[sys.executable, self.stub])
        tv.connect()
        self.assertFalse(tv.is_awake())
        tv.show(2)
        tv.home()
        calls = self.calls()
        self.assertEqual("connect 192.168.1.77:5555", calls[0])
        self.assertIn("-s 192.168.1.77:5555 shell am start -n dev.ambilight.probe/.PatternActivity "
                      "--ei pattern 2 --ez caption false", calls)
        self.assertEqual("-s 192.168.1.77:5555 shell input keyevent KEYCODE_HOME", calls[-1])

    def test_unauthorized_asks_to_confirm_on_tv(self):
        os.environ["ADB_STUB_STATE"] = "unauthorized"
        with self.assertRaises(CalibrationError) as ctx:
            AdbTv("192.168.1.77", adb=[sys.executable, self.stub]).connect()
        self.assertIn("USB-Debugging zulassen", str(ctx.exception))

    def test_missing_adb_and_missing_host(self):
        with self.assertRaises(CalibrationError) as ctx:
            AdbTv("192.168.1.77", adb=os.path.join(self.tmp.name, "gibt-es-nicht")).connect()
        self.assertIn("apt install adb", str(ctx.exception))
        with self.assertRaises(CalibrationError):
            AdbTv("  ")


if __name__ == "__main__":
    unittest.main()
