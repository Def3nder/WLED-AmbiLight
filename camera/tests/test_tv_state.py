"""The TV is put back as it was after a measurement: standby, screensaver, the app that was running, the home screen."""

import os
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_calibration import FakeTv  # noqa: E402
from test_white_detect import NORMAL, HdrRoom  # noqa: E402

from ambicam import calibration  # noqa: E402
from ambicam.calibration import AdbTv, CalibrationError, TvState, parse_tv_state, restore_tv, tv_session  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402

LAUNCHER = "com.google.android.apps.tv.launcherx"
HOME_ACTIVITY = f"{LAUNCHER}/{LAUNCHER}.home.HomeActivity"
YOUTUBE = "com.google.android.youtube.tv/com.google.android.apps.youtube.tv.activity.ShellActivity"

# what the real TCL (Android 14) printed while on the home screen
REAL_HOME = f"""  mWakefulness=Awake
  mCurrentFocus=Window{{9efad11 u0 {HOME_ACTIVITY}}}
  mFocusedApp=ActivityRecord{{ff56963 u0 {LAUNCHER}/.home.HomeActivity t1721}}
mCurrentDream=null
"""


def dump(wakefulness="Awake", focus=None, app=None, dream="null"):
    lines = [f"  mWakefulness={wakefulness}"]
    lines.append(f"  mCurrentFocus=Window{{1a2b3c u0 {focus}}}" if focus else "  mCurrentFocus=null")
    if app:
        lines.append(f"  mFocusedApp=ActivityRecord{{4d5e6f u0 {app} t12}}")
    lines.append(f"mCurrentDream={dream}")
    return "\n".join(lines)


class ParseTest(unittest.TestCase):
    def test_the_real_home_screen_output(self):
        st = parse_tv_state(REAL_HOME)
        self.assertEqual(("Awake", HOME_ACTIVITY, False), (st.wakefulness, st.component, st.dream))
        self.assertEqual(LAUNCHER, st.package)
        self.assertFalse(st.asleep or st.dreaming)

    def test_an_app_in_front(self):
        st = parse_tv_state(dump(focus=YOUTUBE))
        self.assertEqual(YOUTUBE, st.component)
        self.assertEqual("com.google.android.youtube.tv", st.package)

    def test_standby_is_asleep_and_so_is_dozing(self):
        for word in ("Asleep", "Dozing"):
            st = parse_tv_state(dump(word))
            self.assertTrue(st.asleep, word)
            self.assertFalse(st.dreaming, word)

    def test_the_screensaver_is_not_standby(self):
        by_wakefulness = parse_tv_state(dump("Dreaming"))
        by_dream_manager = parse_tv_state(dump("Awake", dream="ComponentInfo{com.google.android.apps.tv.dreamx/.service.Backdrop}"))
        for st in (by_wakefulness, by_dream_manager):
            self.assertTrue(st.dreaming)
            self.assertFalse(st.asleep)

    def test_no_dream_when_the_manager_says_null(self):
        self.assertFalse(parse_tv_state(dump("Awake", focus=YOUTUBE)).dreaming)

    def test_without_a_focused_window_the_focused_app_is_used(self):
        st = parse_tv_state(dump(app="com.netflix.ninja/.MainActivity"))
        self.assertEqual("com.netflix.ninja/com.netflix.ninja.MainActivity", st.component)  # ".Main…" is made absolute

    def test_focus_wins_over_the_focused_app(self):
        st = parse_tv_state(dump(focus=YOUTUBE, app="com.netflix.ninja/.MainActivity"))
        self.assertEqual(YOUTUBE, st.component)

    def test_activities_with_dollar_signs_and_other_users(self):
        st = parse_tv_state("  mCurrentFocus=Window{1 u10 org.example.app/org.example.app.Main$Inner}")
        self.assertEqual("org.example.app/org.example.app.Main$Inner", st.component)

    def test_nothing_known_is_awake_without_a_window(self):
        self.assertEqual(TvState("Awake", "", False), parse_tv_state(""))

    def test_a_toast_or_dialog_window_is_not_mistaken_for_a_package(self):
        st = parse_tv_state("  mCurrentFocus=Window{1 u0 PopupWindow:abc}\n  mFocusedApp=ActivityRecord{2 u0 " + YOUTUBE + " t3}")
        self.assertEqual(YOUTUBE, st.component)


class Recorder:
    """Records what restore_tv asks of the TV."""

    def __init__(self, neutral=(LAUNCHER, "dev.ambilight.probe", "com.android.systemui"), overlay=False):
        self.calls, self._neutral = [], set(neutral)
        self.overlay_active = overlay  # the test picture was shown as a window above the app

    def hide_overlay(self):
        if self.overlay_active:
            self.calls.append("hide_overlay")
            self.overlay_active = False

    def neutral_packages(self):
        return self._neutral

    def home(self):
        self.calls.append("home")

    def sleep(self):
        self.calls.append("sleep")

    def wake(self):
        self.calls.append("wake")

    def resume(self, component):
        self.calls.append(f"resume {component}")

    def stop_probe(self):
        self.calls.append("stop_probe")


class RestoreTest(unittest.TestCase):
    def restored(self, state):
        tv = Recorder()
        restore_tv(tv, state)
        return tv.calls

    def test_standby_goes_back_to_standby(self):
        self.assertEqual(["home", "sleep", "stop_probe"], self.restored(TvState("Asleep")))
        self.assertEqual(["home", "sleep", "stop_probe"], self.restored(TvState("Dozing", YOUTUBE)))

    def test_after_a_screensaver_the_tv_stays_on_the_home_screen_and_not_in_standby(self):
        calls = self.restored(TvState("Dreaming", f"{LAUNCHER}/x.Y"))
        self.assertEqual(["home", "stop_probe"], calls)  # it cannot be started again without root; it returns by itself
        self.assertNotIn("sleep", calls)

    def test_a_screensaver_that_the_dream_manager_reports_is_not_resumed_as_an_app(self):
        calls = self.restored(TvState("Awake", YOUTUBE, dream=True))
        self.assertEqual(["home", "stop_probe"], calls)

    def test_the_app_that_was_running_is_brought_back(self):
        calls = self.restored(TvState("Awake", YOUTUBE))
        self.assertEqual([f"resume {YOUTUBE}", "stop_probe"], calls)
        self.assertNotIn("home", calls)
        self.assertNotIn("sleep", calls)

    def test_the_home_screen_stays_the_home_screen(self):
        self.assertEqual(["home", "stop_probe"], self.restored(TvState("Awake", HOME_ACTIVITY)))

    def test_our_own_test_picture_or_the_system_ui_in_front_means_home(self):
        for component in ("dev.ambilight.probe/.PatternActivity", "com.android.systemui/.recents.RecentsActivity"):
            self.assertEqual(["home", "stop_probe"], self.restored(TvState("Awake", component)), component)

    def test_an_unknown_window_means_home(self):
        self.assertEqual(["home", "stop_probe"], self.restored(TvState("Awake", "")))


class SessionTest(unittest.TestCase):
    def run_session(self, state, body=lambda: None):
        tv = Recorder()
        tv.connect = lambda: tv.calls.append("connect")
        tv.state = lambda: state
        with tv_session(tv, 0.0, lambda step: None):
            tv.calls.append("measure")
            body()
        return tv.calls

    def test_standby_is_woken_and_put_back_to_sleep(self):
        self.assertEqual(["connect", "wake", "measure", "home", "sleep", "stop_probe"], self.run_session(TvState("Asleep")))

    def test_the_screensaver_is_not_standby_when_the_picture_took_over_the_screen(self):
        calls = self.run_session(TvState("Dreaming"))
        self.assertEqual(["connect", "measure", "home", "stop_probe"], calls)  # the picture itself ends the screensaver

    def test_an_app_is_left_alone_before_and_brought_back_after(self):
        calls = self.run_session(TvState("Awake", YOUTUBE))
        self.assertEqual(["connect", "measure", f"resume {YOUTUBE}", "stop_probe"], calls)

    def test_the_state_is_restored_even_if_the_measurement_fails(self):
        tv = Recorder()
        tv.connect = lambda: None
        tv.state = lambda: TvState("Awake", YOUTUBE)
        with self.assertRaises(ValueError):
            with tv_session(tv, 0.0, lambda step: None):
                raise ValueError("kaputt")
        self.assertIn(f"resume {YOUTUBE}", tv.calls)

    def test_a_tv_that_cannot_be_restored_does_not_hide_the_result(self):
        tv = Recorder()
        tv.connect = lambda: None
        tv.state = lambda: TvState("Awake", YOUTUBE)

        def broken(component):
            raise CalibrationError("adb antwortet nicht")

        tv.resume = broken
        with tv_session(tv, 0.0, lambda step: None):
            pass  # no exception: the measurement counts, the failure is only logged

    def test_the_state_is_read_before_the_tv_is_touched(self):
        tv = Recorder()
        tv.connect = lambda: tv.calls.append("connect")
        tv.state = lambda: tv.calls.append("state") or TvState("Awake", YOUTUBE)
        with tv_session(tv, 0.0, lambda step: None):
            pass
        self.assertEqual(["connect", "state"], tv.calls[:2])

    def test_progress_tells_about_the_restore(self):
        steps = []
        tv = Recorder()
        tv.connect = lambda: None
        tv.state = lambda: TvState("Awake", YOUTUBE)
        with tv_session(tv, 0.0, steps.append):
            pass
        self.assertTrue(any("wieder her" in s for s in steps), steps)


STUB = textwrap.dedent("""
    import os, sys
    args = sys.argv[1:]
    joined = " ".join(args)
    with open(os.environ["ADB_STUB_LOG"], "a", encoding="utf-8") as f:
        f.write(joined + "\\n")
    if args[:1] == ["connect"]:
        print("connected to " + args[1])
    elif args[-1:] == ["get-state"]:
        print("device")
    elif "pm list packages" in joined:
        print("package:dev.ambilight.probe")
    elif "dumpsys power" in joined:
        print(os.environ["ADB_STUB_DUMP"])
    elif "resolve-activity" in joined:
        print("priority=2 preferredOrder=0\\ncom.google.android.apps.tv.launcherx/.home.HomeActivity")
    elif "am start -n" in joined and os.environ.get("ADB_STUB_AM_FAILS"):
        print("Error type 3\\nError: Activity class {x} does not exist.")
""")


class AdbTvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stub = os.path.join(self.tmp.name, "adb_stub.py")
        self.log = os.path.join(self.tmp.name, "calls.log")
        with open(self.stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        os.environ["ADB_STUB_LOG"] = self.log
        os.environ["ADB_STUB_DUMP"] = REAL_HOME
        os.environ.pop("ADB_STUB_AM_FAILS", None)
        self.tv = AdbTv("192.168.1.77", adb=[sys.executable, self.stub])

    def calls(self):
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def test_state_is_read_with_one_adb_call_and_parsed(self):
        os.environ["ADB_STUB_DUMP"] = dump(focus=YOUTUBE)
        st = self.tv.state()
        self.assertEqual(YOUTUBE, st.component)
        shell_calls = [c for c in self.calls() if "dumpsys" in c]
        self.assertEqual(1, len(shell_calls))
        for what in ("mWakefulness=", "mCurrentFocus", "mFocusedApp", "mCurrentDream="):
            self.assertIn(what, shell_calls[0])

    def test_the_launcher_is_found_out_and_counts_as_neutral(self):
        neutral = self.tv.neutral_packages()
        self.assertEqual({"dev.ambilight.probe", "com.android.systemui", "android", LAUNCHER}, neutral)
        self.tv.neutral_packages()
        self.assertEqual(1, sum("resolve-activity" in c for c in self.calls()), "asked again instead of remembering")

    def test_resume_starts_the_component_and_falls_back_to_the_launcher_intent(self):
        self.tv.resume(YOUTUBE)
        self.assertEqual(f"-s 192.168.1.77:5555 shell am start -n {YOUTUBE}", self.calls()[-1])
        os.environ["ADB_STUB_AM_FAILS"] = "1"
        self.tv.resume(YOUTUBE)
        self.assertEqual("-s 192.168.1.77:5555 shell monkey -p com.google.android.youtube.tv "
                         "-c android.intent.category.LAUNCHER 1", self.calls()[-1])

    def test_the_probe_app_is_stopped_with_force_stop(self):
        self.tv.stop_probe()
        self.assertEqual("-s 192.168.1.77:5555 shell am force-stop dev.ambilight.probe", self.calls()[-1])

    def test_no_command_that_needs_root_is_ever_sent(self):
        os.environ["ADB_STUB_DUMP"] = dump("Dreaming")
        self.tv.restore(self.tv.state())
        self.assertNotIn("cmd dreams", "\n".join(self.calls()))  # fails on the TCL with: Must be root

    def test_restoring_the_screensaver_through_adb_does_not_press_sleep(self):
        os.environ["ADB_STUB_DUMP"] = dump("Dreaming")
        self.tv.restore(self.tv.state())
        text = "\n".join(self.calls())
        self.assertIn("KEYCODE_HOME", text)
        self.assertNotIn("KEYCODE_SLEEP", text)

    def test_restoring_standby_through_adb_presses_sleep(self):
        os.environ["ADB_STUB_DUMP"] = dump("Asleep")
        self.tv.restore(self.tv.state())
        self.assertIn("KEYCODE_SLEEP", "\n".join(self.calls()))


class MeasurementTest(unittest.TestCase):
    """The reported problem end to end: the corner detection with the TV in the screensaver or in YouTube."""

    def detect(self, state):
        room = HdrRoom()
        tv = FakeTv(room, state=state)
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

    def test_screensaver_stays_screensaver_and_not_standby(self):
        tv = self.detect(TvState("Dreaming"))
        self.assertEqual(["connect", "show0", "home"], tv.calls)
        self.assertNotIn("sleep", tv.calls)
        self.assertTrue(tv.probe_stopped)

    def test_youtube_comes_back_and_the_tv_is_not_sent_to_standby(self):
        tv = self.detect(TvState("Awake", YOUTUBE))
        self.assertEqual(["connect", "show0", f"resume {YOUTUBE}"], tv.calls)
        self.assertNotIn("sleep", tv.calls)
        self.assertNotIn("home", tv.calls)

    def test_a_tv_in_standby_is_still_put_back_to_standby(self):
        tv = self.detect(TvState("Asleep"))
        self.assertEqual(["connect", "wake", "show0", "home", "sleep"], tv.calls)

    def test_the_home_screen_stays_the_home_screen(self):
        tv = self.detect(TvState("Awake", HOME_ACTIVITY))
        self.assertEqual(["connect", "show0", "home"], tv.calls)


if __name__ == "__main__":
    unittest.main()
