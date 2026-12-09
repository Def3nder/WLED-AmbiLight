"""Settings, stored as JSON next to the program. Unknown keys are ignored, missing ones get defaults."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields

from .layout import CORNERS, LedLayout
from .smoothing import MODES

CAMERA_KEYS = {"exposure_us", "analogue_gain", "colour_gains", "lens_position", "fps"}
SMOOTHING_KEYS = {"smoothing_mode", "smoothing_time_ms", "smoothing_prefilter", "spring_stiffness",
                  "spring_damping", "scene_cut"}
MQTT_KEYS = {"mqtt_enabled", "mqtt_host", "mqtt_port", "mqtt_user", "mqtt_password", "mqtt_tls",
             "mqtt_base_topic", "mqtt_discovery_prefix", "mqtt_node_id"}
SECRET_KEYS = {"mqtt_password"}


@dataclass
class Config:
    enabled: bool = True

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

    # colors
    brightness: float = 0.8
    saturation: float = 1.25
    black_threshold: float = 12.0
    black_level_rgb: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    white_gains_rgb: list = field(default_factory=lambda: [1.0, 1.0, 1.0])
    # result of "Farben automatisch kalibrieren" (colorprofile.py); replaces black level and gains
    color_profile: dict = field(default_factory=dict)
    color_profile_enabled: bool = True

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

    # one-button calibration: the Pi shows the test pictures on the TV via adb
    tv_adb_host: str = ""
    adb_path: str = "adb"
    calibration_settle_s: float = 1.5  # wait after switching the test picture

    # camera (Raspberry Pi Camera Module 3); everything fixed, nothing automatic
    camera: str = "picamera"
    camera_width: int = 1536
    camera_height: int = 864
    fps: int = 60
    exposure_us: int = 8333  # 1/120 s: one refresh period of the 120 Hz panel, avoids banding
    analogue_gain: float = 2.0
    colour_gains: list = field(default_factory=lambda: [1.8, 1.6])  # red, blue
    lens_position: float = 0.25  # dioptres = 1 / distance in metres (4 m)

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
        return d

    def layout(self) -> LedLayout:
        return LedLayout(self.leds_top, self.leds_right, self.leds_bottom, self.leds_left,
                         self.start_corner, self.clockwise, self.offset)

    def to_dict(self) -> dict:
        return asdict(self)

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
            if key == "smoothing_mode" and new not in MODES:
                raise ValueError(f"smoothing_mode muss eins von {MODES} sein")
            if new != current:
                setattr(self, key, new)
                changed.add(key)
        self.layout()  # validates the counts
        return changed

    @classmethod
    def load(cls, path: str) -> "Config":
        cfg = cls()
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            cfg.update({k: v for k, v in data.items()})
        return cfg

    def save(self, path: str) -> None:
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)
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
