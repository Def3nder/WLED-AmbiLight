"""Filter known, harmless warnings out of the process's error output (file descriptor 2) and count them.

Some warnings are printed by C libraries inside OpenCV straight to fd 2, so neither `logging` nor Python's
`warnings` can silence them. A webcam's MJPEG stream makes libjpeg print "Corrupt JPEG data: 33 extraneous bytes
before marker 0xd0" for every disturbed frame, 10 times a second on a bad USB link, which buries every other message.

The filter puts a pipe in place of fd 2, passes every other line through to the original error output unchanged
and only counts the filtered ones, so that the information "the camera link is disturbed" is not lost.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque

DEFAULT_PATTERNS = (b"Corrupt JPEG data",)
RETAIN = 600.0  # seconds a filtered warning is remembered


class StderrFilter:
    def __init__(self, patterns: tuple[bytes, ...] = DEFAULT_PATTERNS) -> None:
        self.patterns = patterns
        self._hits: deque[float] = deque()
        self._lock = threading.Lock()
        self._saved: int | None = None
        self._thread: threading.Thread | None = None
        self.total = 0

    @property
    def installed(self) -> bool:
        return self._saved is not None

    def install(self) -> None:
        if self.installed:
            return
        read_fd, write_fd = os.pipe()
        self._saved = os.dup(2)
        os.dup2(write_fd, 2)
        os.close(write_fd)
        self._thread = threading.Thread(target=self._pump, args=(read_fd, self._saved), name="stderr-filter", daemon=True)
        self._thread.start()

    def remove(self) -> None:
        """Restore the original error output (what is still in the pipe is passed on first)."""
        if not self.installed:
            return
        saved = self._saved
        os.dup2(saved, 2)  # closes the pipe's write end: the pump sees end-of-file and finishes
        if self._thread is not None:
            self._thread.join(timeout=2)
        os.close(saved)
        self._saved = self._thread = None

    def count_last(self, seconds: float = 60.0) -> int:
        """How many warnings were filtered in the last `seconds` (at most RETAIN seconds are remembered)."""
        now = time.monotonic()
        with self._lock:
            while self._hits and self._hits[0] < now - RETAIN:
                self._hits.popleft()
            return sum(1 for t in self._hits if t >= now - seconds)

    # --- internals -----------------------------------------------------------------------

    def _pump(self, read_fd: int, out_fd: int) -> None:
        pending = b""
        try:
            while True:
                chunk = os.read(read_fd, 65536)
                if not chunk:
                    break
                pending += chunk
                *lines, pending = pending.split(b"\n")
                for line in lines:
                    self._handle(line + b"\n", out_fd)
            if pending:
                self._handle(pending, out_fd)
        except OSError:
            pass
        finally:
            os.close(read_fd)

    def _handle(self, line: bytes, out_fd: int) -> None:
        if any(p in line for p in self.patterns):
            with self._lock:
                self._hits.append(time.monotonic())
                self.total += 1
            return
        try:
            os.write(out_fd, line)
        except OSError:
            pass


# one filter for the whole process: fd 2 can only be replaced once
shared = StderrFilter()


def selftest() -> bool:
    """Make OpenCV print the real warning and check that the filter catches it. For `python3 -m ambicam.stderrfilter`."""
    import numpy as np
    import cv2

    img = np.random.default_rng(1).integers(0, 255, (180, 320, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80, cv2.IMWRITE_JPEG_RST_INTERVAL, 4])
    data = bytearray(buf.tobytes())
    at = data.find(b"\xff\xd0", 200)  # the first restart marker (RST0) after the header
    data[at:at] = b"\x13" * 33  # 33 extraneous bytes before marker 0xd0, as the webcam delivers them
    own = StderrFilter()
    own.install()
    try:
        cv2.imdecode(np.frombuffer(bytes(data), np.uint8), cv2.IMREAD_COLOR)
        time.sleep(0.5)
        caught = own.total
    finally:
        own.remove()
    if caught:
        print(f"Filter funktioniert: die JPEG-Warnung wurde abgefangen ({caught}×) und nicht ausgegeben.")
    else:
        print("Filter wirkt NICHT: diese OpenCV-Version schreibt die Warnung an ihm vorbei. "
              "Mit `2>/dev/null` starten oder die Meldung ignorieren.")
    return bool(caught)


if __name__ == "__main__":
    raise SystemExit(0 if selftest() else 1)
