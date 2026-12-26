"""Settings, stored as JSON next to the program. Unknown keys are ignored, missing ones get defaults."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass, field, fields

from .layout import CORNERS, LedLayout
from .smoothing import MODES

log = logging.getLogger("ambicam.config")

CAMERA_KEYS = {"exposure_us", "analogue_gain", "colour_gains", "lens_position", "fps",
               "usb_gain", "usb_white_balance_k", "mains_hz"}
SMOOTHING_KEYS = {"smoothing_mode", "smoothing_time_ms", "smoothing_prefilter", "spring_stiffness",
                  "spring_damping", "scene_cut"}
MQTT_KEYS = {"mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_user", "mqtt_password", "mqtt_tls",
             "mqtt_base_topic", "mqtt_discovery_prefix", "mqtt_node_id"}
SECRET_KEYS = {"mqtt_password"}
FLIP_KEYS = {"flip_horizontal", "flip_vertical"}
# What the calibration *measures* (corners, black level, white balance, color profile). It lives in its own
# file next to the settings, so that the settings stay short and readable: config.json → config.calibration.json
CALIBRATION_KEYS = ("corners", "black_level_rgb", "white_gains_rgb", "colour_gains", "color_profile", "led_profile")


@dataclass
class Config:
    enabled: bool = True  # "Ambilight": send the colors to the WLED strip (independent of the camera switch "AmbiCam")
    switches_decoupled: bool = True  # a settings file without this key is from before "Ambilight" and "AmbiCam" were independent (see load)
    camera_enabled: bool = True  # "AmbiCam": the camera and the picture analysis; off = the camera is switched off completely

    # WLED
    wled_host: str = ""
    wled_timeout_s: int = 2

    # LED strip (as seen from the sofa)
    leds_top: int = 0
    leds_right: int = 0
    leds_bottom: int = 0
    leds_left: int = 0
    start_corner: str = "bottom-left"
    clockwise: bool = True
    offset: int = 0

    # sampling on the rectified picture
    depth_percent: float = 12.0
    inset_percent: float = 1.5
    letterbox: bool = True
    letterbox_delay_s: float = 3.0  # inertia of the film-bar detection: seconds of evidence before bars change
    picture_threshold: float = 3.0  # "TV Bild aktiv": mean brightness of the screen (0..255, the black level taken off) above which it shows something
    picture_off_delay_s: float = 120.0  # "TV Bild aktiv": seconds the screen has to stay dark before the sensor goes off (0..3600)
    wled_release: bool = False  # stop sending while the TV shows nothing ("TV Bild aktiv" off), so that WLED can be used from outside
    wled_resume_threshold: float = 8.0  # brightness of the screen above which AmbiCam takes a released WLED back (0..255)

    # colors
    brightness: float = 0.8
    brightness_balance: float = 0.0  # top/bottom: 0 = equal, 1 = only the top edge, -1 = only the bottom edge (-1..1)
    saturation: float = 1.25
    dark_tone: float = 0.0  # dark-tone stabilisation 0..1 (0 = off): very dark LEDs take their hue from the area around them
    gain_knee: float = 0.0  # gain, saturation and vibrance fade out below this largest channel (0 = off, 0..100)
    profile_black_subtract: bool = True  # take the black of the screen off before the profile (what it does not know of it)
    exposure_compensation: bool = False  # even out a different exposure since the profile (approximation)
    profile_exposure_us: int = 0  # exposure the profile was measured at, when it does not know (0 = unknown)
    color_gain: float = 1.0  # plain multiplier on the colors (software, not the camera); 1 = unchanged
    color_temperature: float = 0.0  # live slider "Farbtemperatur": -1 = blue … +1 = yellow (the colors keep their brightness)
    color_tint: float = 0.0  # live slider "Farbton": -1 = red … +1 = green
    color_mood_range: float = 3.0  # how far the two sliders reach: at the ends one channel is 1.8 ** range times the other (3 = 6:1)
    vibrance: float = 1.0  # like saturation, but pale colors gain more than vivid ones; 1 = off
    led_blur: int = 0  # soften along the strip: level 0..20 (0 = off), logarithmic, see colors.blur_sigma
    black_threshold: float = 12.0
    black_level_rgb: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    white_gains_rgb: list = field(default_factory=lambda: [1.0, 1.0, 1.0])
    # result of "Farben automatisch kalibrieren" (colorprofile.py); replaces black level and gains
    color_profile: dict = field(default_factory=dict)
    color_profile_enabled: bool = True
    led_profile: dict = field(default_factory=dict)  # LED calibration: what the strip really shows and what to send instead (ledcal.py)
    led_profile_enabled: bool = True

    # smoothing and output (see smoothing.py; defaults follow HyperHDR)
    smoothing_mode: str = "spring"
    smoothing_time_ms: float = 150.0  # exponential / adaptive
    smoothing_prefilter: float = 0.0  # 0..0.95, averages incoming targets
    spring_stiffness: float = 150.0
    spring_damping: float = 26.0
    scene_cut: float = 96.0  # adaptive: jump size (0..255) that is followed at once
    flicker_threshold: float = 2.0  # 8-bit steps; 0/1 = off
    output_fps: float = 50.0
    continuous_output: bool = False  # False: once settled, send only one keep-alive per second

    # screen corners in camera pixels: top-left, top-right, bottom-right, bottom-left
    corners: list = field(default_factory=list)
    drift_check: bool = True  # warn when the TV outline no longer matches the corners
    drift_tolerance_percent: float = 2.0  # of the TV width

    # automatic corner detection finds nothing at the normal exposure (TV off, dim room, short exposure for a
    # bright HDR TV): then it is repeated with the exposure multiplied by this factor (at most 0.25 s)
    corner_exposure_factor: float = 16.0
    corner_white_exposure_us: int = 500   # shortest exposure for the "TV shows white" corner detection
    exposure_settle_s: float = 0.5  # wait after changing the exposure, plus a few frames of the new length

    # one-button calibration: the Pi shows the test pictures on the TV via adb
    tv_adb_host: str = ""
    adb_path: str = "adb"
    calibration_settle_s: float = 1.5  # wait after switching the test picture
    tv_wake_wait_s: float = 8.0  # wait after waking the TV from standby before the first picture
    tv_overlay: bool = True  # test pictures as a window above the running app (it keeps playing); off = full-screen picture

    # orientation of the camera picture (software, for every camera). A camera that hangs upside down needs both.
    flip_horizontal: bool = False  # left <-> right
    flip_vertical: bool = False  # top <-> bottom

    # camera (Raspberry Pi Camera Module 3); everything fixed, nothing automatic
    camera: str = "picamera"
    camera_width: int = 1536
    camera_height: int = 864
    fps: int = 60
    exposure_us: int = 8333  # 1/120 s: one refresh period of the 120 Hz panel, avoids banding
    sensor_hdr: bool = False  # Camera Module 3: let the sensor merge two exposures (HDR mode; see sensorhdr.py). Test option
    analogue_gain: float = 2.0
    colour_gains: list = field(default_factory=lambda: [1.8, 1.6])  # red, blue
    lens_position: float = 0.25  # dioptres = 1 / distance in metres (4 m)

    # USB webcam (source "usb"): fixed values instead of its automatics; exposure_us is shared with the Pi camera
    usb_width: int = 1280
    usb_height: int = 720
    usb_fps: int = 30
    usb_format: str = "MJPG"  # "MJPG" (compressed, 720p/30 fps over USB 2) or "YUYV" (uncompressed, much slower)
    usb_gain: int = 64  # UVC gain, camera specific range (C310: 0..255)
    usb_white_balance_k: int = 4500  # color temperature in Kelvin
    mains_hz: int = 50  # 50 or 60: tells the camera which flicker of artificial light to avoid

    # web interface
    web_bind: str = "0.0.0.0"
    web_port: int = 8080
    web_token: str = ""

    # Home Assistant via MQTT Discovery
    mqtt_enabled: bool = False
    mqtt_host: str = ""
    mqtt_port: int = 1883
    mqtt_user: str = ""
    mqtt_password: str = ""
    mqtt_tls: bool = False
    mqtt_base_topic: str = "ambicam"
    mqtt_discovery_prefix: str = "homeassistant"
    mqtt_node_id: str = "ambicam"

    def public_dict(self) -> dict:
        """Settings for the web UI: secrets are never sent out, only whether they are set."""
        d = asdict(self)
        for key in SECRET_KEYS:
            d[f"{key}_set"] = bool(d[key])
            d[key] = ""
        d["color_profile_present"] = bool(d.pop("color_profile"))  # the big table has its own endpoint
        d["led_profile_present"] = bool(d.pop("led_profile"))
        return d

    def layout(self) -> LedLayout:
        return LedLayout(self.leds_top, self.leds_right, self.leds_bottom, self.leds_left,
                         self.start_corner, self.clockwise, self.offset)

    def to_dict(self) -> dict:
        """Everything, settings and calibration together."""
        return asdict(self)

    def settings_dict(self) -> dict:
        """What the user chose: goes to config.json."""
        d = asdict(self)
        for key in CALIBRATION_KEYS:
            d.pop(key)
        return d

    def calibration_dict(self) -> dict:
        """What the calibration measured: goes to config.calibration.json."""
        d = asdict(self)
        return {key: d[key] for key in CALIBRATION_KEYS}

    def update(self, changes: dict) -> set[str]:
        """Apply values from the web UI with type conversion. Returns the changed keys."""
        known = {f.name: f for f in fields(self)}
        changes = dict(changes)
        for key in SECRET_KEYS:
            # an empty secret from the web form means "unchanged"; "<key>_clear" deletes it
            if changes.pop(f"{key}_clear", False) in (True, "true", "on", "1"):
                changes[key] = ""
            elif key in changes and str(changes[key]) == "":
                del changes[key]
        changed = set()
        for key, value in changes.items():
            if key not in known:
                continue
            current = getattr(self, key)
            new = _coerce(value, current)
            if key == "start_corner" and new not in CORNERS:
                raise ValueError(f"start_corner muss eins von {CORNERS} sein")
            if key == "usb_format":
                new = new.upper()
                if new not in ("MJPG", "YUYV"):
                    raise ValueError("usb_format muss MJPG oder YUYV sein")
            if key in ("color_temperature", "color_tint"):
                new = max(-1.0, min(new, 1.0))
            if key == "color_mood_range":
                new = max(0.5, min(new, 8.0))
            if key in ("picture_threshold", "wled_resume_threshold"):
                new = max(0.0, min(new, 255.0))
            if key == "picture_off_delay_s":
                new = max(0.0, min(new, 3600.0))
            if key == "smoothing_mode" and new not in MODES:
                raise ValueError(f"smoothing_mode muss eins von {MODES} sein")
            if new != current:
                setattr(self, key, new)
                changed.add(key)
        self.layout()  # validates the counts
        return changed

    @classmethod
    def load(cls, path: str) -> "Config":
        """Read the settings and, next to them, the calibration (config.json + config.calibration.json).

        Older versions kept everything in config.json: such a file is split up on the first start
        (a copy is kept as config.json.bak).
        """
        cfg = cls()
        legacy = False
        tied = False
        if os.path.exists(path):
            data = _read_json(path)
            cfg.update(data)
            legacy = any(key in data for key in CALIBRATION_KEYS)
            if "switches_decoupled" not in data:
                # Until 2026-12-19 "Ambilight" (the output to WLED) was tied to "AmbiCam" (the camera): a stored "off" can be a leftover
                # of that and not a decision. Now the two are independent and Home Assistant has no Ambilight switch any more, so
                # the output starts on, once (the key is written with the next save).
                cfg.enabled = True
                tied = True
        cal_path = calibration_path(path)
        if os.path.exists(cal_path):
            try:
                stored = _read_json(cal_path)
            except (OSError, ValueError) as e:
                log.warning("Kalibrierdatei %s ist unlesbar (%s) – sie wird als .bad aufgehoben, es wird neu "
                            "eingemessen", cal_path, e)
                os.replace(cal_path, cal_path + ".bad")
                stored = {}
            cfg.update({k: v for k, v in stored.items() if k in CALIBRATION_KEYS})
        if tied and not legacy:
            cfg.save(path)
        if legacy:
            backup = path + ".bak"
            if not os.path.exists(backup):
                shutil.copy2(path, backup)
            cfg.save(path)
            log.info("Kalibrierdaten aus %s nach %s verschoben (Kopie der alten Datei: %s)", path, cal_path, backup)
        return cfg

    def save(self, path: str) -> None:
        """Settings to `path`, calibration to its own file. The calibration file is only rewritten when it changed
        and is not created for a fresh, uncalibrated install."""
        _write_text(path, json.dumps(self.settings_dict(), indent=2, ensure_ascii=False))
        cal_path = calibration_path(path)
        data = self.calibration_dict()
        text = json.dumps(data, indent=2, ensure_ascii=False)
        old_text = None
        try:
            with open(cal_path, encoding="utf-8") as f:
                old_text = f.read()
            if old_text == text:
                return
        except OSError:
            if data == Config().calibration_dict():
                return
        if old_text is not None:
            self._keep_backup(path, old_text, data)
        _write_text(cal_path, text)

    @staticmethod
    def _keep_backup(path: str, old_text: str, new: dict) -> None:
        """The calibration that is about to be replaced is kept with date and time (see backups.py). Never stops saving."""
        from . import backups
        try:
            old = json.loads(old_text)
            if isinstance(old, dict):
                backups.make_backup(path, old, new)
        except (OSError, ValueError) as e:
            log.warning("Sicherung der Kalibrierung nicht möglich: %s", e)


def calibration_path(path: str) -> str:
    """config.json → config.calibration.json"""
    root, ext = os.path.splitext(path)
    return f"{root}.calibration{ext or '.json'}"


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: ein JSON-Objekt wird erwartet")
    return data


def _write_text(path: str, text: str) -> None:
    """Write atomically: a power cut must not leave half a file."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _coerce(value, current):
    if isinstance(current, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "on", "yes", "ja")
        return bool(value)
    if isinstance(current, int):
        return int(round(float(value)))
    if isinstance(current, float):
        return float(value)
    if isinstance(current, dict):
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, dict):
            raise ValueError("Ein Objekt wird erwartet")
        return value
    if isinstance(current, list):
        if isinstance(value, str):
            value = json.loads(value)
        return [float(x) if not isinstance(x, list) else [float(y) for y in x] for x in value]
    return str(value).strip()
