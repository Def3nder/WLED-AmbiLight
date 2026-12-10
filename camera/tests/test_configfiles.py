"""Settings and calibration live in two files: config.json and config.calibration.json."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ambicam import config as config_module  # noqa: E402
from ambicam.colorprofile import PATCHES, build_profile, make_stored  # noqa: E402
from ambicam.config import CALIBRATION_KEYS, Config, calibration_path  # noqa: E402
from ambicam.pipeline import Ambilight  # noqa: E402
from ambicam.sources import SIM_CORNERS, SimulatedRoom  # noqa: E402


def calibrated_config(**extra) -> Config:
    sent = np.array([p.rgb for p in PATCHES], float)
    profile, report = build_profile(np.clip(sent ** 1.1 / 255 ** 0.1 * 0.9 + 6, 0, 255))
    return Config(leds_top=64, leds_right=36, leds_bottom=64, leds_left=36, brightness=0.5,
                  corners=SIM_CORNERS.tolist(), black_level_rgb=[6.0, 6.5, 7.0], white_gains_rgb=[1.1, 1.0, 1.2],
                  colour_gains=[1.7, 1.5], color_profile=make_stored(profile, report), **extra)


class SplitFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "config.json")
        self.cal = os.path.join(self.tmp.name, "config.calibration.json")

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def test_calibration_goes_to_its_own_file_and_settings_stay_short(self):
        cfg = calibrated_config()
        cfg.save(self.path)
        settings, calibration = self.read(self.path), self.read(self.cal)
        self.assertEqual(set(CALIBRATION_KEYS), set(calibration))
        self.assertFalse(set(CALIBRATION_KEYS) & set(settings))
        self.assertEqual(0.5, settings["brightness"])
        self.assertEqual(64, settings["leds_top"])
        self.assertIn("patches", calibration["color_profile"])
        self.assertLess(os.path.getsize(self.path), 3000)  # was dominated by the 36-row color table
        self.assertGreater(os.path.getsize(self.cal), 3 * os.path.getsize(self.path))

    def test_load_puts_both_files_together_again(self):
        cfg = calibrated_config()
        cfg.save(self.path)
        again = Config.load(self.path)
        self.assertEqual(cfg.to_dict(), again.to_dict())

    def test_calibration_file_name(self):
        self.assertEqual(os.path.join("x", "config.calibration.json"), calibration_path(os.path.join("x", "config.json")))
        self.assertEqual("demo.calibration.json", calibration_path("demo.json"))
        self.assertEqual("raum.calibration.json", calibration_path("raum"))

    def test_fresh_install_writes_only_one_file(self):
        Config(leds_top=10).save(self.path)
        self.assertTrue(os.path.exists(self.path))
        self.assertFalse(os.path.exists(self.cal))

    def test_calibration_file_is_not_rewritten_for_a_setting_change(self):
        cfg = calibrated_config()
        cfg.save(self.path)
        cfg.update({"brightness": 0.7})
        with mock.patch.object(config_module, "_write_text", wraps=config_module._write_text) as write:
            cfg.save(self.path)
        self.assertEqual([self.path], [c.args[0] for c in write.call_args_list])
        cfg.update({"black_level_rgb": [9, 9, 9]})
        with mock.patch.object(config_module, "_write_text", wraps=config_module._write_text) as write:
            cfg.save(self.path)
        self.assertEqual([self.path, self.cal], [c.args[0] for c in write.call_args_list])
        self.assertEqual([9, 9, 9], Config.load(self.path).black_level_rgb)

    def test_resetting_the_calibration_is_written_even_if_it_equals_the_defaults(self):
        cfg = calibrated_config()
        cfg.save(self.path)
        cfg.update({"corners": [], "color_profile": {}, "black_level_rgb": [0, 0, 0],
                    "white_gains_rgb": [1, 1, 1], "colour_gains": [1.8, 1.6]})
        cfg.save(self.path)
        self.assertEqual([], Config.load(self.path).corners)

    def test_a_running_app_saves_both_files(self):
        cfg = calibrated_config()
        app = Ambilight(cfg, self.path, SimulatedRoom(fps=30), send=False)
        app.update_config({"brightness": 0.3})
        app.set_corners(SIM_CORNERS + 1)
        self.assertEqual(0.3, self.read(self.path)["brightness"])
        self.assertAlmostEqual(float(SIM_CORNERS[0][0] + 1), self.read(self.cal)["corners"][0][0], places=3)


class MigrationTest(unittest.TestCase):
    """Files written by earlier versions contain everything in config.json."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "config.json")
        self.cal = calibration_path(self.path)
        self.old = calibrated_config().to_dict()
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.old, f, indent=2)
        with open(self.path, "rb") as f:
            self.original_bytes = f.read()

    def tearDown(self):
        self.tmp.cleanup()

    def test_old_file_is_split_up_and_nothing_is_lost(self):
        cfg = Config.load(self.path)
        self.assertEqual(self.old, cfg.to_dict())
        with open(self.path, encoding="utf-8") as f:
            self.assertFalse(set(CALIBRATION_KEYS) & set(json.load(f)))
        self.assertTrue(os.path.exists(self.cal))
        self.assertEqual(self.old, Config.load(self.path).to_dict())  # and it reads back the same afterwards

    def test_a_copy_of_the_old_file_is_kept(self):
        Config.load(self.path)
        with open(self.path + ".bak", "rb") as f:
            self.assertEqual(self.original_bytes, f.read())

    def test_an_existing_backup_is_not_overwritten(self):
        with open(self.path + ".bak", "w", encoding="utf-8") as f:
            f.write('{"mein": "altes backup"}')
        Config.load(self.path)
        with open(self.path + ".bak", encoding="utf-8") as f:
            self.assertIn("altes backup", f.read())

    def test_the_calibration_file_wins_if_both_exist(self):
        newer = {"corners": [[1, 2], [3, 4], [5, 6], [7, 8]], "black_level_rgb": [1.0, 1.0, 1.0]}
        with open(self.cal, "w", encoding="utf-8") as f:
            json.dump(newer, f)
        cfg = Config.load(self.path)
        self.assertEqual(newer["corners"], cfg.corners)
        self.assertEqual([1.0, 1.0, 1.0], cfg.black_level_rgb)
        self.assertEqual(self.old["color_profile"], cfg.color_profile)  # not in the newer file: kept from the old one

    def test_a_new_style_file_is_not_touched_on_load(self):
        Config.load(self.path)  # migrates
        before = (os.stat(self.path).st_mtime_ns, os.stat(self.cal).st_mtime_ns)
        Config.load(self.path)
        self.assertEqual(before, (os.stat(self.path).st_mtime_ns, os.stat(self.cal).st_mtime_ns))

    def test_settings_without_any_calibration_need_no_migration(self):
        os.remove(self.path + ".bak") if os.path.exists(self.path + ".bak") else None
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"leds_top": 12}, f)
        Config.load(self.path)
        self.assertFalse(os.path.exists(self.path + ".bak"))
        self.assertFalse(os.path.exists(self.cal))


class BrokenFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "config.json")
        self.cal = calibration_path(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_unreadable_calibration_is_kept_as_bad_and_the_program_starts_uncalibrated(self):
        calibrated_config().save(self.path)
        with open(self.cal, "w", encoding="utf-8") as f:
            f.write('{"corners": [[1, 2], ')  # cut off, e.g. by an unlucky power loss on a copied file
        cfg = Config.load(self.path)
        self.assertEqual([], cfg.corners)
        self.assertEqual(64, cfg.leds_top)  # the settings are fine
        self.assertFalse(os.path.exists(self.cal))
        with open(self.cal + ".bad", encoding="utf-8") as f:
            self.assertIn('"corners"', f.read())  # nothing was thrown away

    def test_calibration_file_with_wrong_content_type(self):
        calibrated_config().save(self.path)
        with open(self.cal, "w", encoding="utf-8") as f:
            f.write("[1, 2, 3]")
        self.assertEqual([], Config.load(self.path).corners)
        self.assertTrue(os.path.exists(self.cal + ".bad"))

    def test_unknown_keys_in_the_calibration_file_are_ignored(self):
        calibrated_config().save(self.path)
        with open(self.cal, encoding="utf-8") as f:
            data = json.load(f)
        data.update({"leds_top": 999, "unbekannt": 1})  # a settings key must not sneak in through this file
        with open(self.cal, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.assertEqual(64, Config.load(self.path).leds_top)


if __name__ == "__main__":
    unittest.main()
