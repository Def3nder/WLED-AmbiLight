"""Dated backups of the calibration: a new calibration never destroys a good one, and the old one can be brought back."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ambicam import backups, web  # noqa: E402
from ambicam.config import Config, calibration_path  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import StillSource  # noqa: E402

LAYOUT = dict(leds_top=4, leds_right=2, leds_bottom=4, leds_left=2)
CORNERS = [[10, 10], [90, 10], [90, 90], [10, 90]]


def profile(created, after, exposure_us=700, hdr=False, camera="pi"):
    cond = {"camera": camera, "exposure_us": exposure_us}
    if camera == "usb":
        cond.update(usb_gain=64, usb_white_balance_k=4000)
    else:
        cond.update(analogue_gain=1.12, colour_gains=[2.18, 1.50], sensor_hdr=hdr)
    return {"version": 1, "created": created, "summary": {"mean": {"before": 10.0, "after": after}}, "patches": [],
            "conditions": cond}


class Dir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ambicam-bk-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")

    def names(self):
        return backups._names(backups.backups_dir(self.path))

    def on_disk(self):
        with open(calibration_path(self.path), encoding="utf-8") as f:
            return json.load(f)


class MakeBackupTest(Dir):
    def test_a_replaced_profile_is_kept_with_date_and_time(self):
        old = {"corners": CORNERS, "color_profile": profile(1, 3.3)}
        name = backups.make_backup(self.path, old, {"corners": CORNERS, "color_profile": profile(2, 20.0)}, now=1_765_000_000)
        self.assertRegex(name, r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.json$")
        self.assertEqual(name, time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(1_765_000_000)) + ".json")
        cal = backups.read_backup(self.path, name)
        self.assertEqual(cal["color_profile"]["summary"]["mean"]["after"], 3.3)  # the OLD one, not the new one
        self.assertEqual(cal["corners"], CORNERS)
        self.assertEqual(backups.list_backups(self.path)[0]["reason"], "Farbprofil ersetzt")

    def test_a_deleted_profile_is_kept_too(self):
        name = backups.make_backup(self.path, {"color_profile": profile(1, 3.3)}, {"color_profile": {}})
        self.assertEqual(backups.list_backups(self.path)[0]["reason"], "Farbprofil gelöscht")
        self.assertTrue(backups.read_backup(self.path, name)["color_profile"])

    def test_nothing_is_kept_for_an_empty_calibration(self):
        self.assertIsNone(backups.make_backup(self.path, {"corners": [], "color_profile": {}}, {"corners": CORNERS}))
        self.assertEqual(self.names(), [])

    def test_corner_changes_are_kept_only_after_a_gap(self):
        t = 1_765_000_000
        old = {"corners": CORNERS, "color_profile": profile(1, 3.3)}
        self.assertIsNotNone(backups.make_backup(self.path, old, {**old, "corners": [[1, 1]] * 4}, now=t))
        self.assertIsNone(backups.make_backup(self.path, old, {**old, "corners": [[2, 2]] * 4}, now=t + 30))
        self.assertIsNotNone(backups.make_backup(self.path, old, {**old, "corners": [[3, 3]] * 4},
                                                 now=t + backups.MIN_GAP_S + 5))

    def test_a_replaced_profile_is_kept_even_right_after_another_backup(self):
        t = 1_765_000_000
        old = {"corners": CORNERS, "color_profile": profile(1, 3.3)}
        backups.make_backup(self.path, old, {**old, "corners": [[1, 1]] * 4}, now=t)
        self.assertIsNotNone(backups.make_backup(self.path, old, {**old, "color_profile": profile(2, 9.0)}, now=t + 5))

    def test_two_backups_in_the_same_second_do_not_overwrite_each_other(self):
        old = {"color_profile": profile(1, 3.3)}
        a = backups.make_backup(self.path, old, {"color_profile": profile(2, 9)}, now=1_765_000_000)
        b = backups.make_backup(self.path, old, {"color_profile": profile(3, 9)}, now=1_765_000_000)
        self.assertNotEqual(a, b)
        self.assertEqual(len(self.names()), 2)

    def test_only_the_newest_ones_are_kept(self):
        old = {"color_profile": profile(1, 3.3)}
        for i in range(backups.KEEP + 5):
            backups.make_backup(self.path, old, {"color_profile": profile(i + 2, 9)}, now=1_765_000_000 + i * 10)
        names = self.names()
        self.assertEqual(len(names), backups.KEEP)
        self.assertEqual(names[-1], time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(1_765_000_000 + (backups.KEEP + 4) * 10)) + ".json")


class ReadAndListTest(Dir):
    def test_bad_names_are_refused_and_do_not_leave_the_folder(self):
        for bad in ("../config.json", "..\\x.json", "/etc/passwd", "2026-12-15.json", "", None, 5, "2026-12-15_22-41-07.json/../../x"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                backups.read_backup(self.path, bad)

    def test_a_missing_backup_is_a_key_error_and_a_broken_one_a_value_error(self):
        with self.assertRaises(KeyError):
            backups.read_backup(self.path, "2026-12-15_22-41-07.json")
        folder = backups.backups_dir(self.path)
        os.makedirs(folder)
        open(os.path.join(folder, "2026-12-15_22-41-07.json"), "w").write("{kaputt")
        with self.assertRaises(ValueError):
            backups.read_backup(self.path, "2026-12-15_22-41-07.json")

    def test_the_list_is_newest_first_describes_the_profile_and_skips_broken_files(self):
        old = {"corners": CORNERS, "color_profile": profile(1_765_000_000, 3.3, exposure_us=700)}
        backups.make_backup(self.path, old, {"color_profile": {}}, now=1_765_000_100)
        old2 = {"color_profile": profile(1_765_000_500, 20.0, exposure_us=16600, hdr=True)}
        backups.make_backup(self.path, old2, {"color_profile": profile(9, 9)}, now=1_765_000_900)
        open(os.path.join(backups.backups_dir(self.path), "2026-12-15_22-41-07.json"), "w").write("nope")
        items = backups.list_backups(self.path)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["mean_after"], 20.0)
        self.assertIn("Sensor-HDR", items[0]["camera"])
        self.assertIn("1/60 s", items[0]["camera"])
        self.assertEqual(items[1]["mean_after"], 3.3)
        self.assertIn("1/1429 s", items[1]["camera"])
        self.assertTrue(items[1]["has_corners"])
        self.assertEqual(backups.list_backups(os.path.join(self.dir, "other", "config.json")), [])


class RestoreChangesTest(unittest.TestCase):
    def test_the_camera_settings_of_the_profile_come_back_with_it(self):
        cfg = Config(**LAYOUT, camera="pi", exposure_us=16600, sensor_hdr=True)
        changes, notes = backups.restore_changes(cfg, {"corners": CORNERS, "colour_gains": [2.0, 1.4],
                                                       "color_profile": profile(1, 3.3, exposure_us=700, hdr=False)})
        self.assertEqual(changes["exposure_us"], 700)
        self.assertIs(changes["sensor_hdr"], False)
        self.assertEqual(changes["analogue_gain"], 1.12)
        self.assertEqual(changes["colour_gains"], [2.0, 1.4])  # the calibration's own value wins
        self.assertIs(changes["color_profile_enabled"], True)
        self.assertEqual(notes, [])

    def test_a_usb_profile_brings_back_the_usb_settings_and_not_the_pi_ones(self):
        cfg = Config(**LAYOUT, camera="usb")
        changes, _ = backups.restore_changes(cfg, {"color_profile": profile(1, 3.3, exposure_us=8333, camera="usb")})
        self.assertEqual((changes["exposure_us"], changes["usb_gain"], changes["usb_white_balance_k"]), (8333, 64, 4000))
        self.assertNotIn("analogue_gain", changes)
        self.assertNotIn("sensor_hdr", changes)

    def test_a_profile_from_another_camera_leaves_the_camera_alone_and_says_so(self):
        cfg = Config(**LAYOUT, camera="usb", exposure_us=8333)
        changes, notes = backups.restore_changes(cfg, {"color_profile": profile(1, 3.3, camera="pi")})
        self.assertNotIn("exposure_us", changes)
        self.assertEqual(len(notes), 1)
        self.assertIn("anderen Kamera", notes[0])

    def test_a_profile_without_conditions_leaves_the_camera_alone_and_says_so(self):
        cfg = Config(**LAYOUT, exposure_us=1234)
        p = profile(1, 3.3)
        del p["conditions"]
        changes, notes = backups.restore_changes(cfg, {"color_profile": p})
        self.assertNotIn("exposure_us", changes)
        self.assertEqual(len(notes), 1)

    def test_a_backup_without_profile_restores_only_the_rest(self):
        changes, notes = backups.restore_changes(Config(**LAYOUT), {"corners": CORNERS})
        self.assertEqual(changes, {"corners": CORNERS})
        self.assertEqual(notes, [])


class SaveAndRestoreTest(Dir):
    def make_app(self, **kw):
        cfg = Config(**LAYOUT, **{"camera": "pi", **kw})
        app = Ambilight(cfg, self.path, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
        self.addCleanup(app.stop) if hasattr(app, "stop") else None
        return app

    def test_saving_a_new_profile_keeps_the_old_one_and_a_first_save_keeps_nothing(self):
        app = self.make_app(exposure_us=700)
        app.update_config({"corners": CORNERS, "color_profile": profile(1, 3.3)})
        self.assertEqual(self.names(), [])  # nothing was replaced yet
        app.update_config({"exposure_us": 16600, "sensor_hdr": True, "color_profile": profile(2, 20.0, 16600, True)})
        items = app.list_backups()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["mean_after"], 3.3)
        self.assertEqual(items[0]["reason"], "Farbprofil ersetzt")

    def test_restoring_brings_back_the_profile_and_the_camera_settings_and_can_be_undone(self):
        app = self.make_app(exposure_us=700)
        app.update_config({"corners": CORNERS, "color_profile": profile(1, 3.3)})
        app.update_config({"exposure_us": 16600, "sensor_hdr": True, "color_profile": profile(2, 20.0, 16600, True)})
        good = app.list_backups()[0]["name"]
        result = app.restore_backup(good)
        self.assertEqual(result["restored"], good)
        self.assertEqual(app.cfg.color_profile["summary"]["mean"]["after"], 3.3)
        self.assertEqual(app.cfg.exposure_us, 700)
        self.assertIs(app.cfg.sensor_hdr, False)
        # the profile that was replaced by the restore is itself backed up ...
        self.assertEqual(app.list_backups()[0]["mean_after"], 20.0)
        # ... so the restore can be undone
        app.restore_backup(app.list_backups()[0]["name"])
        self.assertEqual(app.cfg.color_profile["summary"]["mean"]["after"], 20.0)
        self.assertEqual(app.cfg.exposure_us, 16600)

    def test_a_restore_makes_the_letterbox_detector_start_over(self):
        app = self.make_app(exposure_us=700)
        app.update_config({"corners": CORNERS, "color_profile": profile(1, 3.3)})
        app.update_config({"color_profile": profile(2, 20.0)})
        resets = []
        app.letterbox.reset = lambda: resets.append(1)
        app.restore_backup(app.list_backups()[0]["name"])
        self.assertEqual(resets, [1])

    def test_what_is_on_disk_matches_after_a_restore(self):
        app = self.make_app(exposure_us=700)
        app.update_config({"corners": CORNERS, "color_profile": profile(1, 3.3)})
        app.update_config({"color_profile": profile(2, 20.0)})
        app.restore_backup(app.list_backups()[0]["name"])
        self.assertEqual(self.on_disk()["color_profile"]["summary"]["mean"]["after"], 3.3)

    def test_a_failing_backup_never_stops_saving(self):
        app = self.make_app()
        app.update_config({"corners": CORNERS, "color_profile": profile(1, 3.3)})
        original = backups.make_backup
        backups.make_backup = lambda *a, **k: (_ for _ in ()).throw(OSError("Platte voll"))
        self.addCleanup(setattr, backups, "make_backup", original)
        with self.assertLogs("ambicam", level="WARNING"):
            app.update_config({"color_profile": profile(2, 9.0)})
        self.assertEqual(self.on_disk()["color_profile"]["summary"]["mean"]["after"], 9.0)

    def test_restoring_something_unknown_is_refused(self):
        app = self.make_app()
        with self.assertRaises(KeyError):
            app.restore_backup("2026-01-01_00-00-00.json")
        with self.assertRaises(ValueError):
            app.restore_backup("../config.json")

    def test_without_a_config_file_there_are_no_backups(self):
        app = Ambilight(Config(**LAYOUT), None, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
        self.assertEqual(app.list_backups(), [])
        with self.assertRaises(RuntimeError):
            app.restore_backup("2026-01-01_00-00-00.json")


class WebTest(Dir):
    def setUp(self):
        super().setUp()
        self.app = Ambilight(Config(**LAYOUT, camera="pi", exposure_us=700), self.path, StillSource(np.zeros((10, 10, 3), np.uint8)), send=False)
        self.app.update_config({"corners": CORNERS, "color_profile": profile(1, 3.3)})
        self.app.update_config({"exposure_us": 16600, "color_profile": profile(2, 20.0, 16600)})
        self.server = web.serve(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_list_and_restore(self):
        status, data = self.call("/api/backups")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["backups"]), 1)
        status, result = self.call("/api/backups/restore", {"name": data["backups"][0]["name"]})
        self.assertEqual(status, 200)
        self.assertEqual(self.app.cfg.exposure_us, 700)
        self.assertEqual(self.app.cfg.color_profile["summary"]["mean"]["after"], 3.3)

    def test_bad_requests_answer_with_a_message_and_change_nothing(self):
        for body in ({"name": "../config.json"}, {"name": "2026-01-01_00-00-00.json"}, {}):
            status, data = self.call("/api/backups/restore", body)
            self.assertEqual(status, 400, body)
            self.assertIn("error", data)
        self.assertEqual(self.app.cfg.exposure_us, 16600)


if __name__ == "__main__":
    unittest.main()
