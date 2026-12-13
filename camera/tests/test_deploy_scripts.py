"""install.sh and update.sh, run for real in a sandbox.

The scripts are executed with bash against a real Git repository (a bare "GitHub" and a clone). Only the commands that would
change the machine - sudo, systemctl, apt-get, usermod, visudo, install, curl - are stand-ins that write down what was asked.
"""

import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path

CAMERA = Path(__file__).resolve().parent.parent


def find_bash():
    """Git for Windows' bash next to git.exe (not the WSL launcher in System32), else the first bash on the PATH."""
    candidates = [os.environ.get("AMBICAM_TEST_BASH", "")]
    git = shutil.which("git")
    if git:
        root = Path(git).resolve().parent.parent
        candidates += [str(root / "bin" / "bash.exe"), str(root / "usr" / "bin" / "bash.exe")]
    candidates.append(shutil.which("bash") or "")
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            try:
                done = subprocess.run([candidate, "-c", "echo ok"], capture_output=True, text=True, timeout=20)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if done.stdout.strip() == "ok":
                return candidate
    return None


BASH = find_bash()
IS_WINDOWS = os.name == "nt"
# the PATH as bash itself sees it (on Windows it converts the list; an extra variable would stay in Windows form)
BASH_PATH = subprocess.run([BASH, "-c", "printf %s \"$PATH\""], capture_output=True, text=True).stdout if BASH else ""


# The sandbox tests take minutes and do not depend on the Python environment: AMBICAM_SKIP_DEPLOY_TESTS=1 leaves them out
# (e.g. when the suite is run once per paho version). The cheap checks of the script files always run.
NEEDS_BASH = unittest.skipUnless(BASH and not os.environ.get("AMBICAM_SKIP_DEPLOY_TESTS"),
                                 "bash nicht gefunden oder AMBICAM_SKIP_DEPLOY_TESTS gesetzt")
NEEDS_BASH_FAST = unittest.skipUnless(BASH, "bash nicht gefunden")


def posix(path) -> str:
    """A path as bash wants it (Git Bash: /c/Users/...; elsewhere unchanged)."""
    text = str(path)
    if not IS_WINDOWS:
        return text
    return subprocess.run([BASH, "-c", 'cygpath -u "$1"', "_", text], capture_output=True, text=True).stdout.strip()


FAKES = {
    "sudo": r'''
        echo "sudo $*" >> "$FAKE_LOG"
        if [[ "$1" == "-v" ]]; then exit 0; fi
        if [[ "$1" == "-n" && "$2" == "-l" ]]; then
          [[ -f "$SUDOERS_DIR/$SERVICE_NAME" ]] && exit 0 || exit 1
        fi
        exec "$@"
    ''',
    "systemctl": r'''
        echo "systemctl $*" >> "$FAKE_LOG"
        case "$1" in
          is-active) [[ -f "$FAKE_DIR/active" ]] && exit 0 || exit 3 ;;
          start|restart) [[ -f "$FAKE_DIR/start_fails" ]] && exit 1; touch "$FAKE_DIR/active"; exit 0 ;;
          stop) rm -f "$FAKE_DIR/active"; exit 0 ;;
          *) exit 0 ;;
        esac
    ''',
    "curl": r'''
        echo "curl $*" >> "$FAKE_LOG"
        broken=$(cat "$FAKE_DIR/broken_commit" 2>/dev/null || true)
        head=$(git -C "$APP_DIR" rev-parse HEAD 2>/dev/null || true)
        if [[ -f "$FAKE_DIR/always_down" ]] || { [[ -n "$broken" ]] && [[ "$head" == "$broken"* ]]; }; then
          printf '000'; exit 7
        fi
        printf '%s' "$(cat "$FAKE_DIR/http_code" 2>/dev/null || echo 200)"
    ''',
    "apt-get": r'''
        echo "apt-get $*" >> "$FAKE_LOG"
        if [[ "$1" == "install" && -f "$FAKE_DIR/apt_fail" ]]; then
          for arg in "$@"; do grep -qx -- "$arg" "$FAKE_DIR/apt_fail" && exit 100; done
        fi
        exit 0
    ''',
    "dpkg": r'''
        echo "dpkg $*" >> "$FAKE_LOG"
        [[ -f "$FAKE_DIR/installed" ]] && grep -qx -- "$2" "$FAKE_DIR/installed"
    ''',
    "usermod": r'''
        echo "usermod $*" >> "$FAKE_LOG"
    ''',
    "visudo": r'''
        echo "visudo $*" >> "$FAKE_LOG"
        cp -- "${@: -1}" "$FAKE_DIR/visudo_input"
        [[ -f "$FAKE_DIR/visudo_fails" ]] && exit 1
        exit 0
    ''',
    "id": r'''
        case "$1" in
          -nG) echo "${FAKE_GROUPS:-ralf video}" ;;
          -un) echo "${FAKE_USER:-ralf}" ;;
          -gn) echo "${FAKE_GROUP:-ralf}" ;;
          *) PATH="$REAL_PATH" exec id "$@" ;;
        esac
    ''',
    "install": r'''
        echo "install $*" >> "$FAKE_LOG"
        dir=0; args=()
        while (( $# )); do
          case "$1" in
            -d) dir=1 ;;
            -o|-g|-m) echo "install-option $1 $2" >> "$FAKE_LOG"; shift ;;
            --) ;;
            *) args+=("$1") ;;
          esac
          shift
        done
        if (( dir )); then mkdir -p -- "${args[@]}"; else cp -- "${args[0]}" "${args[1]}"; fi
    ''',
}


class Sandbox:
    def __init__(self, test: unittest.TestCase):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.root = root
        for name in ("bin", "fake", "home", "state", "backups", "units", "sudoers.d", "opt"):
            (root / name).mkdir()
        self.log = root / "fake" / "calls.log"
        self.log.write_text("", encoding="utf-8")
        for name, body in FAKES.items():
            path = root / "bin" / name
            path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body).strip() + "\n", encoding="utf-8", newline="\n")
            path.chmod(0o755)
        python = root / "bin" / "python3"
        python.write_text(f'#!/usr/bin/env bash\nexec "{posix(sys.executable)}" "$@"\n', encoding="utf-8", newline="\n")
        python.chmod(0o755)
        # a real "GitHub": a bare repository, a working copy to push from, and the clone on the "Pi"
        git = self.git
        git(root, "init", "--bare", "-q", "-b", "main", "origin.git")
        git(root, "clone", "-q", "origin.git", "dev")
        self.dev = root / "dev"
        git(self.dev, "config", "user.email", "test@example.com")
        git(self.dev, "config", "user.name", "Test")
        shutil.copytree(CAMERA / "ambicam", self.dev / "camera" / "ambicam", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(CAMERA / "deploy", self.dev / "camera" / "deploy")
        for script in ("install.sh", "update.sh"):
            shutil.copyfile(CAMERA / script, self.dev / "camera" / script)
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-q", "-m", "Startstand")
        git(self.dev, "push", "-q", "origin", "main")
        git(root, "clone", "-q", "origin.git", "opt/ambicam")
        self.app = root / "opt" / "ambicam"
        self.camera = self.app / "camera"
        git(self.app, "config", "user.email", "pi@example.com")
        git(self.app, "config", "user.name", "Pi")

    @staticmethod
    def git(cwd, *args, check=True):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)

    def head(self, repo=None) -> str:
        return self.git(repo or self.app, "rev-parse", "HEAD").stdout.strip()

    def push_change(self, files: dict, message="Änderung") -> str:
        for name, content in files.items():
            path = self.dev / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        self.git(self.dev, "add", "-A")
        self.git(self.dev, "commit", "-q", "-m", message)
        self.git(self.dev, "push", "-q", "origin", "main")
        return self.head(self.dev)

    def fake(self, name, content=""):
        (self.root / "fake" / name).write_text(content, encoding="utf-8", newline="\n")

    def unfake(self, name):
        (self.root / "fake" / name).unlink(missing_ok=True)

    def calls(self) -> list:
        return [line for line in self.log.read_text(encoding="utf-8").splitlines() if line]

    def called(self, prefix) -> list:
        return [c for c in self.calls() if c.startswith(prefix)]

    def run(self, script, extra=None, timeout=300):
        env = dict(os.environ)
        env.update({
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "REAL_PATH": BASH_PATH,
            "HOME": posix(self.root / "home"),
            "FAKE_LOG": posix(self.log), "FAKE_DIR": posix(self.root / "fake"),
            "APP_DIR": posix(self.app), "SERVICE_NAME": "ambicam",
            "STATE_DIR": posix(self.root / "state"), "BACKUP_DIR": posix(self.root / "backups"),
            "UNIT_DIR": posix(self.root / "units"), "SUDOERS_DIR": posix(self.root / "sudoers.d"),
            "ALLOW_NO_SYSTEMD": "1", "HEALTH_INTERVAL": "0", "HEALTH_TRIES": "3",
        })
        env.update(extra or {})
        return subprocess.run([BASH, posix(self.camera / script)], capture_output=True, text=True, env=env,
                              cwd=str(self.root), timeout=timeout)

    @property
    def unit(self) -> str:
        return (self.root / "units" / "ambicam.service").read_text(encoding="utf-8")

    @property
    def sudoers(self) -> str:
        return (self.root / "sudoers.d" / "ambicam").read_text(encoding="utf-8")


def installed_everything(sandbox):
    sandbox.fake("installed", "python3-opencv\npython3-numpy\ngit\ncurl\npython3-picamera2\npython3-paho-mqtt\nadb\nv4l-utils\n")


@NEEDS_BASH_FAST
class ScriptFilesTest(unittest.TestCase):
    def test_the_scripts_are_plain_bash_with_unix_line_endings(self):
        for name in ("install.sh", "update.sh"):
            raw = (CAMERA / name).read_bytes()
            self.assertTrue(raw.startswith(b"#!/usr/bin/env bash\n"), name)
            self.assertNotIn(b"\r", raw, f"{name} has a carriage return: bash would stop with \"bad interpreter\"")
            self.assertIn(b"set -Eeuo pipefail", raw, name)
            done = subprocess.run([BASH, "-n", posix(CAMERA / name)], capture_output=True, text=True)
            self.assertEqual("", done.stderr, f"{name}: {done.stderr}")

    def test_git_is_told_to_keep_them_lf(self):
        attributes = (CAMERA.parent / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("*.sh text eol=lf", attributes)

    def test_the_package_list_has_the_pi_packages(self):
        lines = [l.strip() for l in (CAMERA / "deploy" / "apt-packages.txt").read_text(encoding="utf-8").splitlines()]
        packages = {l.lstrip("?") for l in lines if l and not l.startswith("#")}
        self.assertTrue({"python3-opencv", "python3-numpy", "python3-picamera2", "adb", "v4l-utils", "curl", "git"} <= packages)
        self.assertIn("python3-opencv", [l for l in lines if not l.startswith("?") and not l.startswith("#")])  # required
        self.assertIn("?python3-picamera2", lines)  # optional: it does not exist without a Pi


@NEEDS_BASH
class InstallTest(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(self)

    def install(self, **env):
        return self.sb.run("install.sh", env)

    def test_a_fresh_install_succeeds_and_sets_everything_up(self):
        done = self.install()
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("Einrichtung abgeschlossen", done.stdout)
        self.assertTrue(self.sb.unit.startswith("[Unit]"))
        self.assertNotIn("sed:", done.stderr, "a fresh install (no config.json yet) must not print tool errors")

    def test_the_unit_starts_the_program_after_boot_in_the_right_place(self):
        self.install()
        unit = self.sb.unit
        self.assertIn("WantedBy=multi-user.target", unit)  # started at boot
        self.assertIn("After=network-online.target", unit)
        self.assertRegex(unit, r"(?m)^User=\S+$")
        self.assertRegex(unit, rf"(?m)^WorkingDirectory=.*{re.escape(posix(self.sb.camera))}$")
        self.assertRegex(unit, rf"(?m)^ExecStart=\S*python3 -m ambicam --config {re.escape(posix(self.sb.root / 'state'))}/config.json$")
        self.assertIn("Restart=on-failure", unit)
        self.assertIn("SupplementaryGroups=video", unit)  # camera access
        self.assertIn("NoNewPrivileges=true", unit)
        # the settings live outside the repository: git pull can never overwrite them
        self.assertRegex(unit, r"(?m)^User=ralf$")
        self.assertNotIn("config.json", posix(self.sb.app))  # (the settings are not inside the repository)
        self.assertNotIn(posix(self.sb.app), re.search(r"--config (\S+)", unit).group(1))

    def test_the_service_is_enabled_for_boot_and_started(self):
        self.install()
        calls = self.sb.calls()
        reload_at = calls.index("systemctl daemon-reload")
        enable_at = calls.index("systemctl enable ambicam")
        self.assertLess(reload_at, enable_at)
        self.assertIn("systemctl restart ambicam", calls)
        self.assertLess(enable_at, calls.index("systemctl restart ambicam"))

    def test_the_sudoers_rule_allows_exactly_start_stop_restart_of_this_service(self):
        self.install()
        rule = [l for l in self.sb.sudoers.splitlines() if "NOPASSWD" in l]
        self.assertEqual(1, len(rule), self.sb.sudoers)
        user, rest = rule[0].split(" ALL=(root) NOPASSWD: ")
        self.assertRegex(user, r"^\S+$")
        commands = [c.strip() for c in rest.split(",")]
        self.assertTrue(commands)
        for command in commands:
            self.assertRegex(command, r"^\S*systemctl (start|stop|restart) ambicam$", command)
        self.assertEqual({"start", "stop", "restart"}, {c.split()[1] for c in commands})
        self.assertNotIn("ALL", rest.replace("ALL=(root)", ""))  # no blanket permission, no wildcard
        self.assertNotIn("*", rest)
        for forbidden in ("apt", "bash", "sh ", "rm", "tee", "cp", "chmod", "visudo", "usermod"):
            self.assertNotRegex(rest, rf"\b{forbidden}\b", forbidden)

    def test_the_sudoers_file_is_checked_before_it_is_installed_and_owned_by_root_read_only(self):
        self.install()
        calls = self.sb.calls()
        check = next(i for i, c in enumerate(calls) if c.startswith("sudo visudo -cqf"))
        put = next(i for i, c in enumerate(calls) if "install -o root -g root -m 440" in c and "sudoers.d" in c)
        self.assertLess(check, put)
        self.assertIn("install-option -m 440", calls)
        checked = (self.sb.root / "fake" / "visudo_input").read_text(encoding="utf-8")
        self.assertEqual(self.sb.sudoers.strip(), checked.strip())  # what was checked is what was installed

    def test_an_invalid_sudoers_rule_is_not_installed(self):
        self.sb.fake("visudo_fails")
        done = self.install()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("NICHT installiert", done.stderr)
        self.assertFalse((self.sb.root / "sudoers.d" / "ambicam").exists())

    def test_sudoers_can_be_left_out(self):
        done = self.install(SUDOERS="0")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertFalse((self.sb.root / "sudoers.d" / "ambicam").exists())
        self.assertEqual([], self.sb.called("sudo visudo"))
        self.assertIn("SUDOERS=0", done.stdout)

    def test_a_second_run_changes_nothing(self):
        self.assertEqual(0, self.install().returncode)
        unit, sudoers = self.sb.unit, self.sb.sudoers
        self.sb.log.write_text("", encoding="utf-8")
        again = self.install()
        self.assertEqual(0, again.returncode, again.stderr)
        self.assertEqual((unit, sudoers), (self.sb.unit, self.sb.sudoers))
        self.assertIn("bereits aktuell", again.stdout)
        self.assertEqual([], self.sb.called("sudo tee"), "the unit was written again")
        self.assertEqual([], [c for c in self.sb.calls() if "sudoers.d" in c and "install" in c], "the sudoers rule was installed again")

    def test_missing_packages_are_installed_and_an_unavailable_optional_one_is_only_a_warning(self):
        self.sb.fake("apt_fail", "python3-picamera2\n")
        done = self.install()
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        installs = self.sb.called("sudo apt-get install")
        required = [c for c in installs if "python3-opencv" in c]
        self.assertEqual(1, len(required), installs)
        self.assertTrue(all(p in required[0] for p in ("python3-numpy", "git", "curl")))
        self.assertNotIn("picamera2", required[0])  # optional ones are tried one by one
        self.assertTrue(any(c.endswith("python3-picamera2") for c in installs))
        # the warning names the package that failed, and only that one
        self.assertEqual(1, done.stdout.count("ließ sich nicht installieren"), done.stdout)
        self.assertIn("Hinweis: python3-picamera2 ließ sich nicht installieren", done.stdout)
        self.assertIn("sudo apt-get update -qq", self.sb.calls())

    def test_nothing_is_installed_when_everything_is_there(self):
        installed_everything(self.sb)
        done = self.install()
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], self.sb.called("sudo apt-get"))
        self.assertIn("Alle Pakete sind schon installiert", done.stdout)

    def test_packages_can_be_skipped(self):
        done = self.install(SKIP_APT="1")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual([], self.sb.called("sudo apt-get"))
        self.assertIn("SKIP_APT=1", done.stdout)

    def test_the_user_joins_the_video_group_only_when_needed(self):
        self.install(FAKE_GROUPS="ralf adm")
        self.assertEqual(1, len(self.sb.called("sudo usermod -aG video")))
        self.sb.log.write_text("", encoding="utf-8")
        self.install(FAKE_GROUPS="ralf adm video")
        self.assertEqual([], self.sb.called("sudo usermod"))

    def test_the_settings_of_the_manual_setup_are_taken_over_and_never_overwritten(self):
        legacy = self.sb.root / "home" / "ambicam"
        legacy.mkdir()
        (legacy / "config.json").write_text('{"camera": "usb", "web_port": 8123}\n', encoding="utf-8")
        (legacy / "config.calibration.json").write_text('{"corners": [[1, 2]]}\n', encoding="utf-8")
        done = self.install()
        self.assertEqual(0, done.returncode, done.stderr)
        state = self.sb.root / "state"
        self.assertEqual('{"camera": "usb", "web_port": 8123}\n', (state / "config.json").read_text(encoding="utf-8"))
        self.assertEqual('{"corners": [[1, 2]]}\n', (state / "config.calibration.json").read_text(encoding="utf-8"))
        # the old copy is only copied, not moved
        self.assertTrue((legacy / "config.json").exists())
        # a later run with a different old file must not touch the live settings
        (legacy / "config.json").write_text('{"camera": "picamera"}\n', encoding="utf-8")
        (state / "config.json").write_text('{"camera": "usb", "web_port": 8123, "led": 1}\n', encoding="utf-8")
        self.install()
        self.assertIn('"led": 1', (state / "config.json").read_text(encoding="utf-8"))

    def test_without_old_settings_it_says_the_program_creates_them(self):
        done = self.install()
        self.assertIn("legt beim ersten Start eine Standarddatei an", done.stdout)

    def test_the_web_port_comes_from_the_settings(self):
        (self.sb.root / "state" / "config.json").write_text('{\n  "web_port": 9191,\n  "x": 1\n}\n', encoding="utf-8")
        done = self.install()
        self.assertIn("Port 9191", done.stdout)
        self.assertTrue(any("127.0.0.1:9191/api/status" in c for c in self.sb.called("curl")))

    def test_a_server_that_wants_a_token_counts_as_running(self):
        self.sb.fake("http_code", "401")
        done = self.install()
        self.assertIn("Die Weboberfläche antwortet", done.stdout)

    def test_a_server_that_does_not_answer_is_a_warning_not_a_failure_with_the_reason(self):
        self.sb.fake("always_down")
        done = self.install()
        self.assertEqual(0, done.returncode)
        self.assertIn("antwortet nicht", done.stderr)
        self.assertIn("rpicam-hello --list-cameras", done.stderr)

    def test_the_repository_is_told_to_ignore_file_mode_changes(self):
        self.sb.git(self.sb.app, "config", "core.fileMode", "true")  # (Git for Windows starts with false, Linux with true)
        self.install()
        mode = self.sb.git(self.sb.app, "config", "--get", "core.fileMode").stdout.strip()
        self.assertEqual("false", mode)

    def test_it_stops_when_opencv_is_missing(self):
        broken = self.sb.root / "bin" / "python3"
        broken.write_text('#!/usr/bin/env bash\nif [[ "$*" == *"import cv2"* ]]; then exit 1; fi\n'
                          f'exec "{posix(sys.executable)}" "$@"\n', encoding="utf-8", newline="\n")
        done = self.install(SKIP_APT="1")
        self.assertNotEqual(0, done.returncode)
        self.assertIn("OpenCV", done.stderr)
        self.assertEqual([], self.sb.called("systemctl restart"))

    def test_the_summary_names_the_address_and_the_commands(self):
        done = self.install()
        for text in ("http://", ":8080/", "update.sh", "journalctl -u ambicam", "systemctl restart ambicam"):
            self.assertIn(text, done.stdout)

    def test_it_refuses_to_run_outside_a_repository(self):
        outside = self.sb.root / "loose" / "camera"
        shutil.copytree(self.sb.camera / "ambicam", outside / "ambicam")
        shutil.copyfile(CAMERA / "install.sh", outside / "install.sh")
        env = dict(os.environ, PATH=f"{self.sb.root / 'bin'}{os.pathsep}{os.environ['PATH']}", ALLOW_NO_SYSTEMD="1")
        done = subprocess.run([BASH, posix(outside / "install.sh")], capture_output=True, text=True, env=env)
        self.assertNotEqual(0, done.returncode)
        self.assertIn("Git-Repository", done.stderr)


@NEEDS_BASH
class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(self)
        installed_everything(self.sb)
        done = self.sb.run("install.sh")
        assert done.returncode == 0, done.stdout + done.stderr
        (self.sb.root / "state" / "config.json").write_text('{\n  "web_port": 8080,\n  "camera": "usb"\n}\n', encoding="utf-8")
        (self.sb.root / "state" / "config.calibration.json").write_text('{"corners": [[1, 2]]}\n', encoding="utf-8")
        self.sb.log.write_text("", encoding="utf-8")
        self.sb.fake("active")  # the service runs

    def update(self, **env):
        return self.sb.run("update.sh", env)

    def test_nothing_new_means_nothing_happens(self):
        done = self.update()
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("schon aktuell", done.stdout)
        self.assertEqual([], self.sb.called("systemctl stop"))
        self.assertEqual([], self.sb.called("systemctl start"))

    def test_force_restarts_even_without_news(self):
        done = self.update(FORCE="1")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("systemctl start ambicam", self.sb.calls())
        self.assertIn("Update erfolgreich", done.stdout)

    def test_a_new_commit_is_pulled_the_service_restarted_and_checked(self):
        new = self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"}, "Neue Funktion")
        done = self.update()
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertEqual(new, self.sb.head())
        self.assertTrue((self.sb.camera / "ambicam" / "marker.py").exists())
        self.assertIn("Neue Funktion", done.stdout)  # what is new is listed
        self.assertIn("Update erfolgreich", done.stdout)
        calls = self.sb.calls()
        self.assertLess(calls.index("systemctl stop ambicam"), calls.index("systemctl start ambicam"))
        self.assertTrue(self.sb.called("curl"), "no health check")

    def test_without_asking_for_a_password(self):
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        done = self.update()
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn("sudo ohne Passwort", done.stdout)
        self.assertEqual([], self.sb.called("sudo -v"), "it asked for the sudo password")

    def test_without_the_sudoers_rule_the_password_is_asked_once_at_the_start(self):
        (self.sb.root / "sudoers.d" / "ambicam").unlink()
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        done = self.update()
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(["sudo -v"], self.sb.called("sudo -v"))
        self.assertIn("keine sudo-Regel", done.stdout)

    def test_only_the_service_is_touched_with_sudo(self):
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        self.update()
        for call in self.sb.called("sudo "):
            self.assertRegex(call, r"^sudo (-n -l systemctl (stop|start) ambicam|systemctl (stop|start|restart) ambicam|install -d .*)$", call)

    def test_the_settings_are_backed_up_before_the_update(self):
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        done = self.update()
        self.assertEqual(0, done.returncode, done.stderr)
        archives = sorted((self.sb.root / "backups").glob("ambicam-*.tar.gz"))
        self.assertEqual(1, len(archives))
        with tarfile.open(archives[0]) as archive:
            listing = archive.getnames()
        self.assertIn("state/config.json", listing)
        self.assertIn("state/config.calibration.json", listing)
        self.assertRegex(archives[0].name, r"^ambicam-\d{8}-\d{6}-[0-9a-f]{7}\.tar\.gz$")
        calls = self.sb.calls()
        self.assertLess(calls.index("systemctl stop ambicam"), len(calls))  # stopped first: consistent files

    def test_only_the_newest_ten_backups_are_kept(self):
        backups = self.sb.root / "backups"
        for i in range(12):
            (backups / f"ambicam-2025010{i % 10}-0000{i:02d}-aaaaaaa.tar.gz").write_bytes(b"x")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        self.update()
        self.assertEqual(10, len(list(backups.glob("ambicam-*.tar.gz"))))

    def test_the_settings_are_never_changed_by_an_update(self):
        before = (self.sb.root / "state" / "config.json").read_text(encoding="utf-8")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        self.update()
        self.assertEqual(before, (self.sb.root / "state" / "config.json").read_text(encoding="utf-8"))

    def test_local_changes_stop_the_update_before_anything_is_touched(self):
        (self.sb.camera / "ambicam" / "__init__.py").write_text("# lokal geändert\n", encoding="utf-8")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        before = self.sb.head()
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("lokale Änderungen", done.stderr)
        self.assertEqual(before, self.sb.head())
        self.assertEqual([], self.sb.called("systemctl stop"))

    def test_untracked_files_do_not_matter(self):
        (self.sb.camera / "ambicam" / "notizen.txt").write_text("egal\n", encoding="utf-8")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        self.assertEqual(0, self.update().returncode)

    def test_a_changed_file_mode_does_not_count_as_a_local_change(self):
        # install.sh sets core.fileMode=false; a chmod (or Windows) must not block updates
        (self.sb.camera / "update.sh").chmod(0o644)
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        self.assertEqual(0, self.update().returncode)

    def test_a_repository_that_cannot_fast_forward_is_not_touched(self):
        (self.sb.camera / "ambicam" / "lokal.py").write_text("X = 1\n", encoding="utf-8")
        self.sb.git(self.sb.app, "add", "-A")
        self.sb.git(self.sb.app, "commit", "-q", "-m", "lokaler Commit")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        before = self.sb.head()
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("Fast-Forward", done.stderr)
        self.assertEqual(before, self.sb.head())
        self.assertEqual([], self.sb.called("systemctl stop"))

    def test_a_new_stand_that_cannot_be_loaded_is_rolled_back_and_the_service_keeps_running(self):
        before = self.sb.head()
        self.sb.push_change({"camera/ambicam/pipeline.py": "def kaputt(:\n"}, "Kaputt")
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("lässt sich nicht laden", done.stderr)
        self.assertEqual(before, self.sb.head(), "the repository was left on the broken commit")
        self.assertEqual([], self.sb.called("systemctl stop"), "the running service must not be stopped for this")
        self.assertTrue((self.sb.root / "fake" / "active").exists())

    def test_a_new_stand_that_starts_but_does_not_answer_is_rolled_back_automatically(self):
        before = self.sb.head()
        bad = self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"}, "Startet nicht")
        self.sb.fake("broken_commit", bad)
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertEqual(before, self.sb.head(), "the repository was not rolled back")
        self.assertFalse((self.sb.camera / "ambicam" / "marker.py").exists())
        self.assertIn("zurückgenommen", done.stderr)
        calls = self.sb.calls()
        self.assertIn("systemctl restart ambicam", calls)  # the old stand was started again
        self.assertTrue((self.sb.root / "fake" / "active").exists())

    def test_if_even_the_old_stand_does_not_start_it_says_the_update_is_probably_not_to_blame(self):
        self.sb.fake("always_down")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("nicht am Update", done.stderr)

    def test_a_service_that_cannot_be_started_is_reported_with_the_way_back(self):
        self.sb.fake("start_fails")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("gestoppt", done.stderr)  # the error hint names the stopped service
        self.assertIn("systemctl start ambicam", done.stderr)

    def test_a_changed_install_script_is_pointed_out(self):
        self.sb.push_change({"camera/install.sh": (CAMERA / "install.sh").read_text(encoding="utf-8") + "\n# neu\n"})
        done = self.update()
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        self.assertIn("./install.sh", done.stdout)

    def test_a_missing_state_directory_says_to_run_install_first(self):
        shutil.rmtree(self.sb.root / "state")
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("install.sh", done.stderr)

    def test_the_wrong_branch_is_refused(self):
        self.sb.git(self.sb.app, "checkout", "-q", "-b", "experiment")
        done = self.update()
        self.assertNotEqual(0, done.returncode)
        self.assertIn("Branch", done.stderr)

    def test_the_output_has_no_color_codes_when_it_goes_to_a_file_or_over_ssh_without_a_terminal(self):
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        done = self.update()
        self.assertNotIn("\x1b[", done.stdout + done.stderr)

    def test_the_tests_can_be_run_before_the_restart(self):
        tests = self.sb.camera / "tests"
        tests.mkdir()
        (tests / "test_x.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_fail(self):\n        self.fail('rot')\n",
                                         encoding="utf-8")
        self.sb.git(self.sb.app, "add", "-A")
        self.sb.git(self.sb.app, "commit", "-q", "-m", "Test dazu")
        self.sb.git(self.sb.app, "push", "-q", "origin", "main")
        self.sb.git(self.sb.dev, "pull", "-q", "--ff-only", "origin", "main")
        self.sb.push_change({"camera/ambicam/marker.py": "MARKER = 1\n"})
        before = self.sb.head()
        done = self.update(RUN_TESTS="1")
        self.assertNotEqual(0, done.returncode)
        self.assertIn("Tests sind fehlgeschlagen", done.stderr)
        self.assertEqual([], self.sb.called("systemctl stop"))
        self.assertEqual(before, self.sb.head(), "the pull was not undone")  # back on the commit before the update
        self.assertFalse((self.sb.camera / "ambicam" / "marker.py").exists())


if __name__ == "__main__":
    unittest.main()
