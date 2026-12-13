"""Test pictures as a window above the running app: the app keeps playing; and the full-screen fallback."""

import os
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402
from test_tv_state import HOME_ACTIVITY, LAUNCHER, YOUTUBE, Recorder, dump  # noqa: E402
from test_white_detect import NORMAL, HdrRoom  # noqa: E402

from ambicam import calibration  # noqa: E402
from ambicam.calibration import AdbTv, TvState, restore_tv, tv_session  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402

TARGET = "-s 192.168.1.77:5555 shell"
SERVICE = "dev.ambilight.probe/.OverlayService"

# an adb that knows the permission, the service and the overlay window, steered by files
STUB = textwrap.dedent("""
    import os, sys
    args = sys.argv[1:]
    joined = " ".join(args)
    d = os.environ["ADB_STUB_DIR"]
    def flag(name):
        return os.path.exists(os.path.join(d, name))
    with open(os.path.join(d, "calls.log"), "a", encoding="utf-8") as f:
        f.write(joined + "\\n")
    if args[:1] == ["connect"]:
        print("connected to " + args[1])
    elif args[-1:] == ["get-state"]:
        print("device")
    elif "pm list packages" in joined:
        print("package:dev.ambilight.probe")
    elif "appops get" in joined:
        print("SYSTEM_ALERT_WINDOW: allow" if flag("permitted") else "SYSTEM_ALERT_WINDOW: default")
    elif "appops set" in joined:
        if not flag("cannot_grant"):
            open(os.path.join(d, "permitted"), "w").close()
    elif "start-foreground-service" in joined:
        if flag("no_service"):
            print("Error: Not found; no service started.")
        elif "hide true" in joined:
            if flag("window"):
                os.remove(os.path.join(d, "window"))
        elif not flag("window_never_appears"):
            open(os.path.join(d, "window"), "w").close()
    elif "dumpsys window windows" in joined:
        print("1" if flag("window") else "0")
    elif "dumpsys power" in joined:
        print(open(os.path.join(d, "dump.txt"), encoding="utf-8").read())
    elif "resolve-activity" in joined:
        print("com.google.android.apps.tv.launcherx/.home.HomeActivity")
""")


class AdbBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stub = os.path.join(self.tmp.name, "adb_stub.py")
        with open(self.stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        os.environ["ADB_STUB_DIR"] = self.tmp.name
        self.set("permitted")
        with open(os.path.join(self.tmp.name, "dump.txt"), "w", encoding="utf-8") as f:
            f.write(dump(focus=YOUTUBE))
        patcher = mock.patch.object(calibration, "OVERLAY_WINDOW_WAIT_S", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tv = AdbTv("192.168.1.77", adb=[sys.executable, self.stub])
        self.addCleanup(self.tv.hide_overlay)

    def set(self, name):
        open(os.path.join(self.tmp.name, name), "w").close()

    def unset(self, name):
        path = os.path.join(self.tmp.name, name)
        if os.path.exists(path):
            os.remove(path)

    def calls(self):
        with open(os.path.join(self.tmp.name, "calls.log"), encoding="utf-8") as f:
            return [line for line in f.read().splitlines()]

    def shell_calls(self, containing):
        return [c for c in self.calls() if containing in c]


class OverlayShowTest(AdbBase):
    def test_the_picture_is_started_as_an_overlay_service_not_as_an_activity(self):
        self.tv.show(0, overlay=True)
        started = self.shell_calls("start-foreground-service")
        self.assertEqual([f"{TARGET} am start-foreground-service -n {SERVICE} --ei pattern 0 --ei timeout 60"], started)
        self.assertEqual([], self.shell_calls("PatternActivity"))
        self.assertTrue(self.tv.overlay_active)

    def test_it_is_checked_that_the_window_really_appeared(self):
        self.tv.show(0, overlay=True)
        self.assertEqual(1, len(self.shell_calls("dumpsys window windows")))

    def test_the_permission_is_checked_and_granted_by_adb_when_missing(self):
        self.unset("permitted")
        self.tv.show(0, overlay=True)
        self.assertEqual(1, len(self.shell_calls("appops set dev.ambilight.probe SYSTEM_ALERT_WINDOW allow")))
        self.assertTrue(self.tv.overlay_active)

    def test_a_picture_that_is_already_shown_is_just_changed(self):
        self.tv.show(0, overlay=True)
        n_checks = len(self.shell_calls("appops get")) + len(self.shell_calls("dumpsys window windows"))
        self.tv.show(2, overlay=True)
        self.assertEqual(n_checks, len(self.shell_calls("appops get")) + len(self.shell_calls("dumpsys window windows")))
        self.assertIn("--ei pattern 2", self.shell_calls("start-foreground-service")[-1])
        self.assertEqual(2, len(self.shell_calls("start-foreground-service")))

    def test_a_solid_color_is_never_an_overlay_because_it_is_not_opaque_enough(self):
        self.tv.show_color((255, 0, 12))
        self.assertEqual([], self.shell_calls("start-foreground-service"))
        self.assertEqual(1, len(self.shell_calls(f"PatternActivity --ei color {255 << 16 | 12}")))

    def test_without_asking_for_an_overlay_the_picture_is_full_screen(self):
        self.tv.show(1)
        self.assertEqual([], self.shell_calls("start-foreground-service"))
        self.assertEqual(1, len(self.shell_calls("PatternActivity --ei pattern 1")))

    def test_a_full_screen_picture_replaces_an_overlay(self):
        self.tv.show(0, overlay=True)
        self.tv.show(1)
        self.assertFalse(self.tv.overlay_active)
        self.assertIn("--ez hide true", self.shell_calls("start-foreground-service")[-1])
        self.assertEqual(1, len(self.shell_calls("PatternActivity --ei pattern 1")))

    def test_hiding_removes_the_window_and_is_safe_to_repeat(self):
        self.tv.show(1, overlay=True)
        self.tv.hide_overlay()
        self.assertFalse(self.tv.overlay_active)
        self.assertIn("--ez hide true", self.shell_calls("start-foreground-service")[-1])
        count = len(self.shell_calls("start-foreground-service"))
        self.tv.hide_overlay()
        self.assertEqual(count, len(self.shell_calls("start-foreground-service")))  # nothing to hide

    def test_pressing_home_removes_the_overlay_first(self):
        self.tv.show(0, overlay=True)
        self.tv.home()
        text = self.calls()
        hide = next(i for i, c in enumerate(text) if "hide true" in c)
        home = next(i for i, c in enumerate(text) if "KEYCODE_HOME" in c)
        self.assertLess(hide, home)

    def test_the_overlay_can_be_switched_off_in_the_settings(self):
        tv = AdbTv("192.168.1.77", adb=[sys.executable, self.stub], overlay=False)
        tv.show(0, overlay=True)
        self.assertEqual([], self.shell_calls("start-foreground-service"))
        self.assertEqual(1, len(self.shell_calls("am start -n dev.ambilight.probe/.PatternActivity --ei pattern 0 --ez caption false")))


class FallbackTest(AdbBase):
    def full_screen(self):
        return self.shell_calls("am start -n dev.ambilight.probe/.PatternActivity")

    def test_a_permission_that_cannot_be_granted_gives_the_full_screen_picture(self):
        self.unset("permitted")
        self.set("cannot_grant")
        self.tv.show(0, overlay=True)
        self.assertEqual(1, len(self.full_screen()))
        self.assertFalse(self.tv.overlay_active)
        self.assertEqual([], self.shell_calls("start-foreground-service"))

    def test_an_old_test_app_without_the_service_gives_the_full_screen_picture(self):
        self.set("no_service")
        self.tv.show(0, overlay=True)
        self.assertEqual(1, len(self.full_screen()))
        self.assertFalse(self.tv.overlay_active)

    def test_a_window_that_does_not_appear_gives_the_full_screen_picture_and_removes_the_service(self):
        self.set("window_never_appears")
        self.tv.show(0, overlay=True)
        self.assertEqual(1, len(self.full_screen()))
        self.assertFalse(self.tv.overlay_active)

    def test_once_it_failed_the_overlay_is_not_tried_again_for_every_picture(self):
        self.set("no_service")
        self.tv.show(0, overlay=True)
        self.tv.show(1, overlay=True)
        self.tv.show(2, overlay=True)
        self.assertEqual(1, len(self.shell_calls("start-foreground-service")))
        self.assertEqual(3, len(self.full_screen()))

    def test_the_reason_is_logged(self):
        self.set("no_service")
        with self.assertLogs("ambicam.calibration", level="WARNING") as logs:
            self.tv.show(0, overlay=True)
        self.assertIn("Overlay nicht möglich", logs.output[0])
        self.assertIn("zu alt", logs.output[0])


class KeepAliveTest(AdbBase):
    def test_a_pattern_is_refreshed_while_it_is_shown_and_not_after_hiding(self):
        with mock.patch.object(calibration, "OVERLAY_REFRESH_S", 0.05):
            self.tv.show(0, overlay=True)
            end = time.monotonic() + 10
            while time.monotonic() < end and len(self.shell_calls("--ei pattern 0")) < 4:
                time.sleep(0.05)
            refreshed = len(self.shell_calls("--ei pattern 0"))
            self.assertGreaterEqual(refreshed, 4, "the picture would remove itself after a minute")
            self.tv.hide_overlay()
            time.sleep(0.2)
            after = len(self.shell_calls("start-foreground-service"))
            time.sleep(0.3)
            self.assertEqual(after, len(self.shell_calls("start-foreground-service")), "refreshing went on after hiding")

    def test_a_new_picture_replaces_the_refreshed_one(self):
        with mock.patch.object(calibration, "OVERLAY_REFRESH_S", 0.05):
            self.tv.show(0, overlay=True)
            self.tv.show(1, overlay=True)
            end = time.monotonic() + 10
            while time.monotonic() < end and len(self.shell_calls("--ei pattern 1")) < 4:  # wait for real refreshes
                time.sleep(0.05)
            calls = self.shell_calls("start-foreground-service")
            first_new = next(i for i, c in enumerate(calls) if "--ei pattern 1" in c)
            self.assertGreaterEqual(len(calls) - first_new, 4, "the new picture was not refreshed")
            self.assertTrue(all("--ei pattern 1" in c for c in calls[first_new:]), calls)  # the old one is not refreshed any more
            self.tv.hide_overlay()

    def test_a_refresh_that_was_waiting_for_the_lock_does_not_bring_the_picture_back_after_hiding(self):
        """The refresh thread wakes up while a command holds the lock. When hiding comes first, it must not send anything."""
        with mock.patch.object(calibration, "OVERLAY_REFRESH_S", 0.05):
            self.tv.show(0, overlay=True)
            with self.tv._overlay_lock:      # another command is in progress ...
                time.sleep(0.3)              # ... the refresh thread wakes up and waits for the lock
                before = len(self.shell_calls("start-foreground-service"))
                self.tv._stop_keepalive()    # ... and hiding wins (this is what hide_overlay does first)
            time.sleep(0.4)
            self.assertEqual(before, len(self.shell_calls("start-foreground-service")),
                             "the old picture was sent again after it had been removed")
            self.tv.hide_overlay()

    def test_the_pictures_ask_for_the_one_minute_limit(self):
        self.tv.show(0, overlay=True)
        self.assertIn("--ei timeout 60", self.shell_calls("start-foreground-service")[0])


class RestoreWithOverlayTest(unittest.TestCase):
    def restored(self, state, overlay=True):
        tv = Recorder(overlay=overlay)
        restore_tv(tv, state)
        return tv.calls

    def test_an_app_that_kept_running_is_left_alone(self):
        self.assertEqual(["hide_overlay"], self.restored(TvState("Awake", YOUTUBE)))

    def test_netflix_and_prime_are_not_restarted(self):
        for component in ("com.netflix.ninja/.MainActivity", "com.amazon.amazonvideo.livingroom/.MainActivity"):
            self.assertEqual(["hide_overlay"], self.restored(TvState("Awake", component)), component)

    def test_the_screensaver_just_goes_on(self):
        calls = self.restored(TvState("Dreaming"))
        self.assertEqual(["hide_overlay"], calls)
        self.assertNotIn("home", calls)  # the screensaver is not touched at all

    def test_the_home_screen_is_not_pressed_either(self):
        self.assertEqual(["hide_overlay"], self.restored(TvState("Awake", HOME_ACTIVITY)))

    def test_standby_still_goes_back_to_standby(self):
        self.assertEqual(["hide_overlay", "home", "sleep", "stop_probe"], self.restored(TvState("Asleep")))

    def test_a_screensaver_cannot_be_restarted_so_it_must_not_be_disturbed(self):
        """`cmd dreams start-dreaming` fails on the TCL: "Must be root". That is why the corner detection leaves it alone."""
        self.assertEqual(["hide_overlay"], self.restored(TvState("Dreaming")))

    def test_without_an_overlay_the_old_restore_applies(self):
        self.assertEqual([f"resume {YOUTUBE}", "stop_probe"], self.restored(TvState("Awake", YOUTUBE), overlay=False))
        self.assertEqual(["home", "stop_probe"], self.restored(TvState("Dreaming"), overlay=False))

    def test_the_overlay_is_removed_even_if_the_measurement_failed(self):
        tv = Recorder(overlay=True)
        tv.connect = lambda: None
        tv.state = lambda: TvState("Awake", YOUTUBE)
        with self.assertRaises(ValueError):
            with tv_session(tv, 0.0, lambda step: None):
                raise ValueError("kaputt")
        self.assertEqual(["hide_overlay"], tv.calls)


class EndToEndTest(unittest.TestCase):
    """The reported problem: Netflix, Prime and the screensaver are not left in their start screen."""

    def detect(self, state, overlay):
        room = HdrRoom()
        tv = FakeTv(room, state=state, overlay=overlay)
        cfg = Config(exposure_us=NORMAL, exposure_settle_s=0.05, calibration_settle_s=0.05, tv_wake_wait_s=0.0,
                     tv_adb_host="192.168.1.77", leds_top=10, leds_right=6, leds_bottom=10, leds_left=6)
        app = Ambilight(cfg, None, room, send=False)
        app.tv_factory = lambda: tv
        app.start()
        try:
            corners, method = app.autodetect_corners()
        finally:
            app.stop()
            app.join(timeout=2)
        self.assertEqual("weiß@500", method)
        return tv

    def test_an_app_is_only_covered_and_uncovered(self):
        for component in (YOUTUBE, "com.netflix.ninja/.MainActivity", "com.amazon.amazonvideo.livingroom/.MainActivity"):
            tv = self.detect(TvState("Awake", component), overlay=True)
            self.assertEqual(["connect", "show0", "hide_overlay"], tv.calls, component)  # nothing else touched the app

    def test_the_screensaver_is_not_woken_at_all(self):
        tv = self.detect(TvState("Dreaming"), overlay=True)
        self.assertEqual(["connect", "show0", "hide_overlay"], tv.calls)

    def test_standby_is_woken_and_put_back(self):
        tv = self.detect(TvState("Asleep"), overlay=True)
        self.assertEqual(["connect", "wake", "show0", "hide_overlay", "home", "sleep"], tv.calls)

    def test_without_an_overlay_it_is_as_before(self):
        tv = self.detect(TvState("Awake", YOUTUBE), overlay=False)
        self.assertEqual(["connect", "show0", f"resume {YOUTUBE}"], tv.calls)


class OnlyCornerDetectionUsesTheWindowTest(unittest.TestCase):
    """Black level, white balance and colors need an opaque picture: they must use the full-screen one (the window is 80 %)."""

    def room_app_tv(self, **cfg_kw):
        from ambicam.sources import SIM_CORNERS, SimulatedRoom

        room = SimulatedRoom(fps=60, wall=150, distractors=True)
        tv = FakeTv(room, overlay=True)  # a TV that COULD show windows
        cfg = Config(corners=SIM_CORNERS.tolist(), tv_adb_host="192.168.1.77", calibration_settle_s=0.1, tv_wake_wait_s=0.0,
                     leds_top=10, leds_right=6, leds_bottom=10, leds_left=6, **cfg_kw)
        app = Ambilight(cfg, None, room, send=False)
        app.tv_factory = lambda: tv
        app.start()
        self.addCleanup(lambda: (app.stop(), app.join(timeout=2)))
        return app, tv

    def assert_full_screen_only(self, tv, what):
        self.assertFalse(tv.overlay_ever, f"{what} asked for a window above the app")
        self.assertNotIn("hide_overlay", tv.calls, what)

    def test_black_level_button(self):
        app, tv = self.room_app_tv()
        app.calibrate_black()
        self.assertIn("show1", tv.calls)
        self.assert_full_screen_only(tv, "the black level")

    def test_white_balance_button(self):
        app, tv = self.room_app_tv()
        app.update_config({"black_level_rgb": [6.0, 6.0, 6.0]})
        app.calibrate_white()
        self.assertIn("show0", tv.calls)
        self.assert_full_screen_only(tv, "the white balance")

    def test_one_button_calibration(self):
        app, tv = self.room_app_tv()
        calibration.run_calibration(app, tv, settle_s=0.15, wake_wait_s=0.0)
        self.assertEqual(["show0", "show1", "show2"], [c for c in tv.calls if c.startswith("show")])
        self.assert_full_screen_only(tv, "the one-button calibration")

    def test_color_calibration(self):
        app, tv = self.room_app_tv()
        try:
            calibration.run_color_calibration(app, tv, settle_s=0.1, wake_wait_s=0.0)
        except CalibrationError:
            pass  # the simulated HDR picture may not allow a profile; what the TV was asked to show is what counts
        self.assertTrue(any(c.startswith("color") for c in tv.calls))
        self.assert_full_screen_only(tv, "the color calibration")

    def test_a_single_color_for_looking_at_it(self):
        app, tv = self.room_app_tv()
        app.tv_show_color((224, 172, 105))
        self.assertTrue(any(c.startswith("color") for c in tv.calls))
        self.assert_full_screen_only(tv, "a color row")

    def test_the_corner_detection_is_the_one_that_does(self):
        app, tv = self.room_app_tv()
        app.autodetect_corners()
        self.assertTrue(tv.overlay_ever)

    def test_in_the_sources_only_the_corner_detection_asks_for_a_window(self):
        package = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam")
        found = []
        for name in sorted(os.listdir(package)):
            if name.endswith(".py"):
                with open(os.path.join(package, name), encoding="utf-8") as f:
                    for number, line in enumerate(f, 1):
                        if "overlay=True" in line:
                            found.append((name, number))
        self.assertEqual(["pipeline.py"], [name for name, _ in found], found)
        self.assertEqual(1, len(found), found)


class SettingTest(unittest.TestCase):
    def test_default_on_and_handed_to_the_tv_connection(self):
        self.assertTrue(Config().tv_overlay)
        app = Ambilight(Config(tv_adb_host="192.168.1.77", tv_overlay=False), None, HdrRoom(), send=False)
        self.assertFalse(app.tv_factory().use_overlay)
        app.update_config({"tv_overlay": True})
        self.assertTrue(app.tv_factory().use_overlay)

    def test_page_has_the_checkbox(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
        with open(path, encoding="utf-8") as f:
            self.assertIn('name="tv_overlay"', f.read())


if __name__ == "__main__":
    unittest.main()
