"""All tests, in as few runs as possible.

    python tests/run_all.py --paho PYTHON_WITH_PAHO_1_6 --paho PYTHON_WITH_PAHO_2_1

1. The whole suite runs ONCE in the Python that runs this script. paho-mqtt is hidden from it on purpose (even when it is
   installed), so that this run also shows that AmbiCam works without it, and every test that needs paho-mqtt reports itself as
   skipped.
2. Those skipped tests (found out from the run itself, no list to keep) are run again in every `--paho` Python: one environment per
   paho-mqtt version that has to be supported (1.6 and 2.x differ in their interface). Only they run there, not the whole suite.

Options: `--skip-deploy` leaves out the slow tests of install.sh / update.sh (same as AMBICAM_SKIP_DEPLOY_TESTS=1),
`--only NAME ...` runs only these test modules (e.g. `--only test_dark_tone`), `--list` shows the tests that need paho-mqtt.

Exit code 0 only if everything passed.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
CAMERA = os.path.dirname(TESTS)
PAHO_REASON = "paho-mqtt"  # what the MQTT tests say when they are skipped (skipUnless(HAVE_PAHO, "paho-mqtt nicht installiert"))


def discover(only: list[str]) -> unittest.TestSuite:
    loader = unittest.TestLoader()
    if not only:
        return loader.discover(TESTS, pattern="test_*.py")
    return loader.loadTestsFromNames(only)


def run_default(only: list[str]) -> tuple[unittest.TestResult, list[str], float]:
    """The whole suite in this Python, paho-mqtt hidden. Returns (result, ids of the tests that need paho-mqtt, seconds)."""
    sys.modules["paho"] = None  # `import paho...` raises ImportError, even where it is installed
    sys.path.insert(0, TESTS)
    sys.path.insert(0, CAMERA)
    started = time.monotonic()
    result = unittest.TextTestRunner(verbosity=1).run(discover(only))
    needs_paho = sorted({t.id() for t, reason in result.skipped if PAHO_REASON in reason})
    return result, needs_paho, time.monotonic() - started


def paho_version(python: str) -> str:
    out = subprocess.run([python, "-c", "import paho.mqtt as m; print(m.__version__)"], capture_output=True, text=True, cwd=TESTS)
    return out.stdout.strip() if out.returncode == 0 else ""


def run_in(python: str, ids: list[str]) -> tuple[bool, str, float]:
    """Run exactly these tests in another Python; returns (passed, last lines of its output, seconds)."""
    started = time.monotonic()
    proc = subprocess.run([python, "-m", "unittest", *ids], capture_output=True, text=True, cwd=TESTS,
                          env={**os.environ, "PYTHONPATH": CAMERA + os.pathsep + os.environ.get("PYTHONPATH", "")})
    text = proc.stderr + proc.stdout
    lines = text.splitlines()
    summary = "\n".join(line for line in lines if re.match(r"^(OK|FAILED|Ran |FAIL:|ERROR:)", line))
    if proc.returncode != 0:
        # a failure shows what went wrong (the traceback), not only which test: a sporadic failure cannot be looked at again
        start = next((i for i, line in enumerate(lines) if re.match(r"^(ERROR|FAIL): ", line)), None)
        if start is not None:
            summary = "\n".join(line for line in lines[max(start - 1, 0):] if not re.match(r"^\d{4}-\d\d-\d\d |INFO ambicam|WARNING ambicam", line))
    return proc.returncode == 0, summary, time.monotonic() - started


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--paho", action="append", default=[], metavar="PYTHON",
                        help="a Python with paho-mqtt installed; give one for every version to be covered")
    parser.add_argument("--skip-deploy", action="store_true", help="leave out the slow tests of install.sh and update.sh")
    parser.add_argument("--only", nargs="+", default=[], metavar="MODULE", help="only these test modules")
    parser.add_argument("--list", action="store_true", help="only show which tests need paho-mqtt (runs the suite once)")
    args = parser.parse_args(argv)
    if args.skip_deploy:
        os.environ["AMBICAM_SKIP_DEPLOY_TESTS"] = "1"

    result, needs_paho, seconds = run_default(args.only)
    ok = result.wasSuccessful()
    print(f"\n=== {sys.executable}: {result.testsRun} Tests in {seconds:.0f} s, {'OK' if ok else 'FEHLGESCHLAGEN'}, "
          f"{len(result.skipped)} übersprungen, davon {len(needs_paho)} brauchen paho-mqtt (versteckt) ===")
    if args.list:
        print("\n".join(needs_paho))
        return 0 if ok else 1
    if not needs_paho:
        print("Keine Tests mit paho-mqtt gefunden.")
    for python in args.paho:
        version = paho_version(python)
        if not version:
            print(f"\n=== {python}: paho-mqtt ist dort nicht importierbar – übersprungen ===")
            ok = False
            continue
        passed, summary, secs = run_in(python, needs_paho)
        print(f"\n=== paho-mqtt {version} ({python}): {len(needs_paho)} MQTT-Tests in {secs:.0f} s, {'OK' if passed else 'FEHLGESCHLAGEN'} ===")
        print(summary)
        ok = ok and passed
    if needs_paho and not args.paho:
        print("\nHinweis: Es wurde keine paho-Umgebung angegeben (--paho PYTHON), die MQTT-Tests sind also nicht gelaufen.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
