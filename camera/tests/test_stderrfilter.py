"""The JPEG warning from libjpeg is filtered out of fd 2, everything else passes through untouched."""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import cv2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_usbcam import FakeCam, FakeCapture  # noqa: E402

from ambicam import usbcam  # noqa: E402
from ambicam.config import Config  # noqa: E402
from ambicam.stderrfilter import StderrFilter  # noqa: E402
from ambicam.usbcam import UsbCameraSource  # noqa: E402

WARNING = b"Corrupt JPEG data: 33 extraneous bytes before marker 0xd0\n"


class Redirected:
    """Point fd 2 at a temp file for the duration of a test, so that 'the terminal' can be read back."""

    def __enter__(self):
        self.saved = os.dup(2)
        self.file = tempfile.TemporaryFile()
        os.dup2(self.file.fileno(), 2)
        return self

    def __exit__(self, *exc):
        os.dup2(self.saved, 2)
        os.close(self.saved)

    def text(self) -> bytes:
        self.file.seek(0)
        return self.file.read()


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class FilterTest(unittest.TestCase):
    def test_warning_is_dropped_everything_else_arrives_in_order(self):
        with Redirected() as term:
            f = StderrFilter()
            f.install()
            try:
                os.write(2, b"erste Zeile\n")
                os.write(2, WARNING)
                os.write(2, b"zweite Zeile\n")
                os.write(2, WARNING * 5)
                self.assertTrue(wait_for(lambda: f.count_last() == 6))
                os.write(2, b"letzte Zeile\n")
            finally:
                f.remove()
            out = term.text()
        self.assertEqual(b"erste Zeile\nzweite Zeile\nletzte Zeile\n", out)
        self.assertEqual(6, f.total)

    def test_lines_that_arrive_in_pieces_are_put_together(self):
        with Redirected() as term:
            f = StderrFilter()
            f.install()
            try:
                os.write(2, b"Corrupt JPEG ")
                time.sleep(0.05)
                os.write(2, b"data: 3 extraneous bytes\nteil")
                time.sleep(0.05)
                os.write(2, b"weise\n")
            finally:
                f.remove()
            out = term.text()
        self.assertEqual(b"teilweise\n", out)
        self.assertEqual(1, f.total)

    def test_an_unfinished_last_line_is_not_lost_on_removal(self):
        with Redirected() as term:
            f = StderrFilter()
            f.install()
            try:
                os.write(2, b"ohne Zeilenende")
            finally:
                f.remove()
            out = term.text()
        self.assertEqual(b"ohne Zeilenende", out)

    def test_python_errors_are_not_swallowed(self):
        with Redirected() as term:
            f = StderrFilter()
            f.install()
            try:
                print("Traceback (most recent call last): ...", file=sys.__stderr__, flush=True)
            finally:
                f.remove()
            out = term.text()
        self.assertIn(b"Traceback", out)

    def test_fd_2_is_restored_and_nothing_leaks(self):
        with Redirected() as term:
            f = StderrFilter()
            f.install()
            self.assertTrue(f.installed)
            f.remove()
            self.assertFalse(f.installed)
            os.write(2, WARNING)  # filter gone: this one is shown again
            out = term.text()
        self.assertEqual(WARNING, out)
        f.remove()  # removing twice is harmless

    def test_old_hits_fall_out_of_the_counting_window(self):
        f = StderrFilter()
        f._hits.extend([time.monotonic() - 90, time.monotonic() - 5])
        self.assertEqual(1, f.count_last(60))
        self.assertEqual(2, f.count_last(120))


class CameraIntegrationTest(unittest.TestCase):
    def open(self, **kw):
        with mock.patch.object(usbcam, "IS_WINDOWS", False), mock.patch.object(usbcam.cv2, "VideoCapture", FakeCapture):
            return UsbCameraSource(Config(), "/dev/video0", run=FakeCam(), **kw)

    def test_the_camera_installs_the_filter_and_reports_the_count_as_a_note(self):
        with Redirected() as term:
            src = self.open()
            try:
                self.assertTrue(usbcam.stderr_filter.installed)
                for _ in range(7):
                    os.write(2, WARNING)
                self.assertTrue(wait_for(lambda: any("7 beschädigte JPEG-Bilder" in n for n in src.notes)), src.notes)
                self.assertTrue(any("Fixfokus" in n for n in src.notes))  # the other notes are still there
            finally:
                src.close()
            self.assertFalse(usbcam.stderr_filter.installed)
            self.assertEqual(b"", term.text())  # nothing of the 7 warnings reached the terminal

    def test_without_the_filter_the_camera_changes_nothing(self):
        with Redirected() as term:
            src = self.open(filter_stderr=False)
            self.assertFalse(usbcam.stderr_filter.installed)
            os.write(2, WARNING)
            self.assertFalse(any("JPEG" in n for n in src.notes))
            src.close()
            self.assertEqual(WARNING, term.text())


if __name__ == "__main__":
    unittest.main()
