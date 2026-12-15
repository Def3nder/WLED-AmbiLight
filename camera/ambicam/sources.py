"""Frame sources: Raspberry Pi camera, USB camera or video file, still image and a simulated room."""

from __future__ import annotations

import time

import cv2
import numpy as np

from .config import Config
from .sensorhdr import SensorHdr


class FrameSource:
    """read() returns the next BGR frame (blocking up to one frame period) or None."""

    supports_controls = False
    supports_colour_gains = False  # red/blue gains of the white balance can be set (and are used by cfg.colour_gains)
    supports_sensor_hdr = False    # the sensor can merge two exposures itself (see sensorhdr.py)
    kind = "other"  # "pi", "usb" or "other": decides which camera settings the web UI shows
    notes: list[str] = []  # what the camera could not be set to (shown in the web UI)
    gain_key: str | None = None  # name of the gain setting in the config, if the camera has one

    def gain_range(self) -> tuple[float, float] | None:
        """(lowest, highest) gain the camera accepts; None if it has no gain setting."""
        return None

    def read(self) -> np.ndarray | None:
        raise NotImplementedError

    def apply_controls(self, cfg: Config) -> None:
        pass

    def close(self) -> None:
        pass

    # A real camera can be switched off completely (no capture, no power for the sensor, the device is free) and
    # on again with the same settings. Sources that cannot (files, images, the simulation) just stop being read.
    can_power_down = False

    def power_down(self) -> None:
        pass

    def power_up(self, cfg: Config) -> None:
        pass


class PiCameraSource(FrameSource):
    """Raspberry Pi camera via picamera2 with fixed exposure, gain, white balance and focus."""

    supports_controls = True
    supports_colour_gains = True
    supports_sensor_hdr = True
    kind = "pi"
    gain_key = "analogue_gain"

    def gain_range(self) -> tuple[float, float]:
        try:
            lo, hi, _default = self.cam.camera_controls["AnalogueGain"]
            return float(lo), float(hi)
        except (KeyError, TypeError, ValueError, AttributeError):
            return 1.0, 16.0

    can_power_down = True
    cam = None  # None while the camera is switched off

    def __init__(self, cfg: Config, hdr: SensorHdr | None = None) -> None:
        self._hdr = hdr or SensorHdr()
        self.hdr_state: dict = {"requested": False, "active": False, "device": None, "note": ""}
        self._open(cfg)

    @property
    def notes(self) -> list[str]:  # type: ignore[override]
        h = self.hdr_state
        if h["active"]:
            return ["Sensor-HDR ist an: der Sensor liefert 2304 × 1296 (das Bild wird heruntergerechnet), die Bildrate kann niedriger "
                    "sein. Nach dem Ein- oder Ausschalten Farben neu kalibrieren."]
        if h["requested"]:
            return [f"Sensor-HDR ist angefordert, aber nicht aktiv: {h['note']} Die Kamera läuft im normalen Modus."]
        return []

    def _open(self, cfg: Config) -> None:
        try:
            from picamera2 import Picamera2  # only available on the Pi
        except ImportError:
            raise RuntimeError("picamera2 fehlt – auf dem Pi: sudo apt install python3-picamera2 "
                               "(und kein Python aus einer venv ohne --system-site-packages)") from None
        self.hdr_state = self._hdr.apply(cfg.sensor_hdr)  # before the camera is opened: it reads the sensor modes when it starts
        try:
            self.cam = Picamera2()
        except (RuntimeError, IndexError) as e:
            self._hdr.release()
            raise RuntimeError(
                "Keine Raspberry-Pi-Kamera gefunden. Pi ausschalten, Kamerakabel an beiden Enden prüfen "
                "(am Pi 5 das 22-polige Adapterkabel), dann `rpicam-hello --list-cameras` ausführen. "
                "Zum Testen ohne Kamera: --source sim --no-send"
            ) from e
        period = int(1_000_000 / max(1, cfg.fps))
        conf = self.cam.create_video_configuration(
            main={"size": (cfg.camera_width, cfg.camera_height), "format": "RGB888"},  # memory order B,G,R
            buffer_count=4,
            controls={"FrameDurationLimits": (period, period)},
        )
        self.cam.configure(conf)
        self.apply_controls(cfg)
        self.cam.start()

    def power_down(self) -> None:
        cam, self.cam = self.cam, None
        if cam is not None:
            try:
                cam.stop()
            finally:
                cam.close()  # releases the sensor and its pipeline: the camera is really off
                self._hdr.release()  # normal mode again (only if we switched HDR on), for whoever uses the camera next

    def power_up(self, cfg: Config) -> None:
        if self.cam is None:
            self._open(cfg)

    def apply_controls(self, cfg: Config) -> None:
        if self.cam is None:
            return  # switched off: the settings are applied when it is switched on again
        controls = {
            "AeEnable": False,
            "AwbEnable": False,
            "ExposureTime": int(cfg.exposure_us),
            "AnalogueGain": float(cfg.analogue_gain),
            "ColourGains": (float(cfg.colour_gains[0]), float(cfg.colour_gains[1])),
            # an exposure longer than a frame stretches the frame (the frame rate drops while it lasts)
            "FrameDurationLimits": (max(int(1_000_000 / max(1, cfg.fps)), int(cfg.exposure_us)),) * 2,
        }
        try:
            from libcamera import controls as lc

            if "AfMode" in self.cam.camera_controls:
                controls["AfMode"] = lc.AfModeEnum.Manual
                controls["LensPosition"] = float(cfg.lens_position)
        except ImportError:
            pass
        self.cam.set_controls(controls)

    def read(self) -> np.ndarray | None:
        return None if self.cam is None else self.cam.capture_array("main")

    def close(self) -> None:
        self.power_down()


class OpenCvSource(FrameSource):
    """USB camera (index) or video file (looped, paced to its frame rate)."""

    def __init__(self, spec: str, cfg: Config) -> None:
        self.spec = spec
        self.is_file = not spec.isdigit()
        self.can_power_down = not self.is_file  # a video file cannot be switched off, only paused
        self._open(cfg)

    def _open(self, cfg: Config) -> None:
        spec = self.spec
        self.cap = cv2.VideoCapture(spec if self.is_file else int(spec))
        if not self.cap.isOpened():
            raise RuntimeError(f"Kamera/Video {spec!r} lässt sich nicht öffnen")
        if not self.is_file:
            self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.camera_width)
            self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.camera_height)
            self.cap.set(cv2.CAP_PROP_FPS, cfg.fps)
        fps = self.cap.get(cv2.CAP_PROP_FPS) or cfg.fps
        self.period = 1.0 / fps if self.is_file else 0.0
        self._next = time.monotonic()

    def power_down(self) -> None:
        if self.can_power_down and self.cap is not None:
            self.cap.release()
            self.cap = None

    def power_up(self, cfg: Config) -> None:
        if self.can_power_down and self.cap is None:
            self._open(cfg)

    def read(self) -> np.ndarray | None:
        if self.cap is None:
            return None
        if self.period:
            delay = self._next - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._next = max(self._next + self.period, time.monotonic())
        ok, frame = self.cap.read()
        if not ok and self.is_file:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.cap.read()
        return frame if ok else None

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()


class StillSource(FrameSource):
    """Always the same image, paced to `fps` (tests, demos)."""

    def __init__(self, image: np.ndarray, fps: float = 30.0) -> None:
        self.image = image
        self.period = 1.0 / fps
        self._next = time.monotonic()

    def read(self) -> np.ndarray | None:
        delay = self._next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next = max(self._next + self.period, time.monotonic())
        return self.image.copy()


# --- simulation -------------------------------------------------------------------------

SIM_CORNERS = np.array([[598, 238], [948, 244], [944, 440], [601, 436]], dtype=np.float32)
"""Where the simulated 55" TV appears in a 1536×864 frame (camera 4 m away, slightly above centre)."""


def render_room(content_bgr: np.ndarray, size=(1536, 864), corners=SIM_CORNERS, noise: float = 4.0,
                wall_glow: np.ndarray | None = None, seed: int | None = None, wall: float = 38.0,
                distractors: bool = False) -> np.ndarray:
    """Draw `content` as a TV screen into a room, like the camera on the opposite wall sees it.

    `wall`: 38 = evening, 150+ = daylight. `distractors`: dark speaker, picture frame and sideboard.
    """
    w, h = size
    rng = np.random.default_rng(seed)
    room = np.full((h, w, 3), wall, dtype=np.float32)
    room[int(h * 0.72):] = wall * 0.7  # sideboard / floor
    if distractors:
        room[300:560, 420:470] = 12  # tall black speaker
        room[250:330, 1080:1170] = 20  # dark picture frame (square)
        room[470:520, 560:990] = 30  # dark sideboard below the TV
        room[440:470, 770:776] = 10  # cable from the TV
    if wall_glow is not None:  # light from the LEDs on the wall around the TV
        cx, cy = corners.mean(axis=0)
        yy, xx = np.mgrid[0:h, 0:w]
        dist = np.hypot((xx - cx) / 260.0, (yy - cy) / 170.0)
        room += np.clip(1.4 - dist, 0, 1)[..., None] * wall_glow.astype(np.float32)[None, None, :] * 0.5
    ch, cw = content_bgr.shape[:2]
    src = np.array([[0, 0], [cw, 0], [cw, ch], [0, ch]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(src, np.asarray(corners, dtype=np.float32))
    screen = cv2.warpPerspective(content_bgr.astype(np.float32), m, (w, h))
    mask2d = cv2.warpPerspective(np.ones((ch, cw), np.float32), m, (w, h))
    bezel = cv2.dilate(mask2d, np.ones((5, 5), np.uint8))[..., None]
    mask = mask2d[..., None]
    room = room * (1 - bezel) + 8 * bezel  # thin black bezel
    room = room * (1 - mask) + (screen * 0.92 + 6) * mask  # the camera never sees pure black
    if noise:
        room += rng.normal(0, noise, room.shape).astype(np.float32)
    return np.clip(room, 0, 255).astype(np.uint8)


def demo_content(t: float, size=(960, 540)) -> np.ndarray:
    """Moving colors: each edge changes hue over time, plus a bright moving disc."""
    w, h = size
    img = np.zeros((h, w, 3), np.uint8)
    xx = np.linspace(0, 1, w)[None, :]
    yy = np.linspace(0, 1, h)[:, None]
    hue = ((xx * 120 + yy * 60 + t * 25) % 180).astype(np.uint8)
    hsv = np.dstack([np.broadcast_to(hue, (h, w)), np.full((h, w), 220, np.uint8), np.full((h, w), 200, np.uint8)])
    img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    cx = int(w / 2 + w / 3 * np.sin(t * 0.7))
    cv2.circle(img, (cx, h // 2), h // 6, (255, 255, 255), -1)
    if int(t / 6) % 2 == 1:  # every other 6 s: a 2.39:1 film with black bars
        bar = int(h * 0.12)
        img[:bar] = 0
        img[-bar:] = 0
    return img


class SimulatedRoom(FrameSource):
    """A camera view of a TV in a dim room. Content: an image file or animated demo colors.

    The room and its noise are rendered once; per frame only the screen area is redrawn.
    """

    def __init__(self, image_path: str | None = None, fps: float = 30.0, size=(1536, 864),
                 wall: float = 38.0, distractors: bool = False) -> None:
        self.still = cv2.imread(image_path) if image_path else None
        if image_path and self.still is None:
            raise RuntimeError(f"Bild {image_path!r} lässt sich nicht laden")
        self.period = 1.0 / fps
        self._t0 = self._next = time.monotonic()
        self.size = size
        self.background = render_room(np.zeros((540, 960, 3), np.uint8), size, seed=7, wall=wall,
                                      distractors=distractors)
        x, y, w, h = cv2.boundingRect(SIM_CORNERS.astype(np.int32))
        self.roi = (x, y, w + 2, h + 2)
        self._noise = np.random.default_rng(8).normal(0, 4, (h + 2, w + 2, 3)).astype(np.float32)
        self._m = None
        self.screen_on = True
        self.response: tuple[np.ndarray, float] | None = None

    def set_response(self, matrix_rgb, gamma: float = 1.0) -> None:
        """Make the simulated camera see colors wrongly: out = (in/255)^gamma mixed by a 3×3 matrix (RGB)."""
        self.response = (np.asarray(matrix_rgb, dtype=np.float64), float(gamma))

    def _see(self, content: np.ndarray) -> np.ndarray:
        if self.response is None:
            return content
        matrix, gamma = self.response
        rgb = (content[..., ::-1].astype(np.float64) / 255.0) ** gamma
        return np.clip(rgb @ matrix.T * 255.0 + 0.5, 0, 255).astype(np.uint8)[..., ::-1].copy()

    def set_content(self, image: np.ndarray | None, screen_on: bool = True) -> None:
        """What the simulated TV shows (None = demo colors); screen_on=False shows the black glass."""
        self.still = image
        self.screen_on = screen_on

    def _compose(self, content: np.ndarray) -> np.ndarray:
        x, y, w, h = self.roi
        ch, cw = content.shape[:2]
        if self._m is None or self._m[0] != (cw, ch):
            src = np.array([[0, 0], [cw, 0], [cw, ch], [0, ch]], dtype=np.float32)
            m = cv2.getPerspectiveTransform(src, SIM_CORNERS - np.array([x, y], np.float32))
            mask = cv2.warpPerspective(np.ones((ch, cw), np.float32), m, (w, h)) > 0.5
            self._m = ((cw, ch), m, mask[..., None])
        _, m, mask = self._m
        if not self.screen_on:
            content = np.zeros_like(content)  # switched off: black glass, no backlight offset
        content = self._see(content)
        screen = cv2.warpPerspective(content, m, (w, h)).astype(np.float32) * 0.92 + (6 if self.screen_on else 2)
        screen += np.roll(self._noise, int(time.monotonic() * 97) % h, axis=0)
        frame = self.background.copy()
        roi = frame[y:y + h, x:x + w]
        roi[:] = np.where(mask, np.clip(screen, 0, 255).astype(np.uint8), roi)
        return frame

    def read(self) -> np.ndarray | None:
        delay = self._next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next = max(self._next + self.period, time.monotonic())
        content = self.still if self.still is not None else demo_content(time.monotonic() - self._t0)
        return self._compose(content)


def open_source(spec: str, cfg: Config) -> FrameSource:
    """spec: 'picamera', 'usb' or 'usb:/dev/video0' (webcam with fixed settings), a camera index ('0'),
    a video path, 'image:<path>', 'sim[:<image>]'
    or 'simday' (daylight room with dark furniture, TV switched off)."""
    if spec == "picamera":
        return PiCameraSource(cfg)
    if spec == "usb" or spec.startswith("usb:"):
        from .usbcam import UsbCameraSource  # imported late: usbcam itself imports this module

        return UsbCameraSource(cfg, spec[4:] or None)
    if spec == "simday":
        room = SimulatedRoom(fps=min(cfg.fps, 30), wall=160, distractors=True)
        room.set_content(None, screen_on=False)
        return room
    if spec.startswith("sim"):
        _, _, path = spec.partition(":")
        return SimulatedRoom(path or None, fps=min(cfg.fps, 30))
    if spec.startswith("image:"):
        img = cv2.imread(spec[6:])
        if img is None:
            raise RuntimeError(f"Bild {spec[6:]!r} lässt sich nicht laden")
        return StillSource(img, fps=min(cfg.fps, 30))
    return OpenCvSource(spec, cfg)
