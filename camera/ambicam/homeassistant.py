"""Home Assistant via MQTT Discovery (entity set modelled on quiet-ambilight).

All entities appear under one device "AmbiCam": the AmbiCam switch (camera on/off), the Ambilight switch (WLED output), brightness, smoothing mode
and time, color gain, saturation, vibrance, strip blur, film-bar detection, a side-test button and diagnostic sensors.
Availability is published retained, with "offline" as last will.

Needs paho-mqtt: on Raspberry Pi OS `sudo apt install python3-paho-mqtt` (works with 1.6 and 2.x).
"""

from __future__ import annotations

import json
import logging
import threading
import time

from . import __version__
from .colors import BLUR_LEVELS, GAIN_MAX, GAIN_MIN, MOOD_MAX, MOOD_MIN, MOOD_RANGE_MAX, MOOD_RANGE_MIN, MOOD_STEP, SATURATION_MAX, SATURATION_MIN, VIBRANCE_MAX, VIBRANCE_MIN
from .config import MQTT_KEYS
from .darktone import DARK_TONE_MAX, DARK_TONE_MIN, DARK_TONE_STEP

GAIN_KNEE_MAX, GAIN_KNEE_STEP = 100.0, 5.0  # slider "Verstärkung ab Helligkeit"
from .layout import BALANCE_MAX, BALANCE_MIN, BALANCE_STEP

log = logging.getLogger("ambicam.mqtt")

MODE_LABELS = {"off": "Aus", "exponential": "Exponentiell", "spring": "Feder (wie HyperHDR)", "adaptive": "Adaptiv"}
LABEL_MODES = {v: k for k, v in MODE_LABELS.items()}
SENSOR_INTERVAL = 10.0
PICTURE_POLL = 1.0  # s: how often "TV Bild aktiv" is looked at; a change is published at once, not with the next round of sensors
WLED_CHECK_EVERY = 3  # sensor rounds between WLED reachability checks


class HomeAssistantBridge:
    def __init__(self, app) -> None:
        self.app = app
        self.connected = False
        self.error: str | None = None
        self.wled_ok: bool | None = None
        self._client = None
        self._lifecycle = threading.Lock()
        self._halt = threading.Event()
        self._sensor_thread: threading.Thread | None = None
        app.mqtt = self
        app.listeners.append(self._on_config_changed)

    # --- topics ---------------------------------------------------------------------------

    @property
    def base(self) -> str:
        return self.app.cfg.mqtt_base_topic.strip().strip("/") or "ambicam"

    def topic(self, *parts: str) -> str:
        return "/".join((self.base, *parts))

    def status(self) -> dict:
        cfg = self.app.cfg
        return {"enabled": cfg.mqtt_enabled, "connected": self.connected, "error": self.error,
                "broker": f"{cfg.mqtt_host}:{cfg.mqtt_port}" if cfg.mqtt_host else ""}

    # --- lifecycle --------------------------------------------------------------------------

    def start(self) -> None:
        with self._lifecycle:
            self._start()

    def stop(self) -> None:
        with self._lifecycle:
            self._stop()

    def restart(self) -> None:
        with self._lifecycle:
            self._stop()
            self._start()

    def _start(self) -> None:
        cfg = self.app.cfg
        self.error = None
        if not cfg.mqtt_enabled:
            return
        if not cfg.mqtt_host.strip():
            self.error = "Kein MQTT-Broker eingetragen"
            return
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            self.error = "paho-mqtt fehlt – auf dem Pi: sudo apt install python3-paho-mqtt"
            log.error(self.error)
            return
        client_id = f"ambicam-{cfg.mqtt_node_id}"
        if hasattr(mqtt, "CallbackAPIVersion"):  # paho-mqtt 2.x
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        else:  # paho-mqtt 1.x
            client = mqtt.Client(client_id=client_id)
        if cfg.mqtt_user:
            client.username_pw_set(cfg.mqtt_user, cfg.mqtt_password or None)
        if cfg.mqtt_tls:
            client.tls_set()
        client.will_set(self.topic("availability"), "offline", qos=1, retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        try:
            client.connect_async(cfg.mqtt_host.strip(), int(cfg.mqtt_port), keepalive=30)
            client.loop_start()
        except Exception as e:
            self.error = f"MQTT: {e}"
            log.warning("mqtt start failed: %s", e)
            return
        self._client = client
        self._halt.clear()
        self._sensor_thread = threading.Thread(target=self._sensor_loop, name="mqtt-sensors", daemon=True)
        self._sensor_thread.start()
        log.info("MQTT: verbinde mit %s:%s", cfg.mqtt_host, cfg.mqtt_port)

    def _stop(self) -> None:
        self._halt.set()
        client, self._client = self._client, None
        if client is None:
            return
        try:
            if self.connected:
                info = client.publish(self.topic("availability"), "offline", qos=1, retain=True)
                info.wait_for_publish(timeout=2)
            client.disconnect()
        except Exception as e:
            log.debug("mqtt stop: %s", e)
        finally:
            client.loop_stop()
            self.connected = False

    def _on_config_changed(self, changed: set[str]) -> None:
        if changed & MQTT_KEYS:
            # reconnect in the background so the web request is not blocked
            threading.Thread(target=self.restart, name="mqtt-restart", daemon=True).start()
        else:
            self.publish_state()

    # --- paho callbacks (signatures differ between paho 1.x and 2.x) -------------------

    def _on_connect(self, client, userdata, flags, rc, properties=None) -> None:
        code = getattr(rc, "value", rc)
        if code != 0:
            self.connected = False
            self.error = f"Broker lehnt ab: {rc}"
            return
        self.connected = True
        self.error = None
        self.publish_discovery()
        client.publish(self.topic("availability"), "online", qos=1, retain=True)
        client.subscribe(self.topic("set", "#"), qos=1)
        self.publish_state()

    def _on_disconnect(self, client, userdata, *args) -> None:
        self.connected = False

    def _on_message(self, client, userdata, msg) -> None:
        prefix = self.topic("set") + "/"
        if not msg.topic.startswith(prefix):
            return
        key = msg.topic[len(prefix):]
        value = msg.payload.decode("utf-8", "replace").strip()
        try:
            self.handle_command(key, value)
        except Exception as e:
            self.error = f"Befehl {key}={value!r}: {e}"
            log.warning(self.error)

    # --- commands and states -----------------------------------------------------------------

    def handle_command(self, key: str, value: str) -> None:
        app = self.app
        if key == "enabled":
            app.update_config({"enabled": value.upper() == "ON"})
        elif key == "camera_enabled":
            app.update_config({"camera_enabled": value.upper() == "ON"})
        elif key == "brightness":
            app.update_config({"brightness": max(0.0, min(float(value), 100.0)) / 100.0})
        elif key == "brightness_balance":
            steps = round(float(value) / BALANCE_STEP)  # whole steps only (-1 … 1 in 100 steps)
            app.update_config({"brightness_balance": round(max(BALANCE_MIN, min(steps * BALANCE_STEP, BALANCE_MAX)), 2)})
        elif key == "dark_tone":
            steps = round(float(value) / DARK_TONE_STEP)  # whole steps only (0 … 1 in steps of 0.05)
            app.update_config({"dark_tone": round(max(DARK_TONE_MIN, min(steps * DARK_TONE_STEP, DARK_TONE_MAX)), 2)})
        elif key == "gain_knee":
            steps = round(float(value) / GAIN_KNEE_STEP)
            app.update_config({"gain_knee": float(max(0.0, min(steps * GAIN_KNEE_STEP, GAIN_KNEE_MAX)))})
        elif key == "saturation":
            app.update_config({"saturation": round(max(SATURATION_MIN, min(float(value), SATURATION_MAX)), 2)})
        elif key == "color_gain":
            app.update_config({"color_gain": round(max(GAIN_MIN, min(float(value), GAIN_MAX)), 2)})
        elif key in ("color_temperature", "color_tint"):
            steps = round(float(value) / MOOD_STEP)  # whole steps only (-1 … 1 in 100 steps)
            app.update_config({key: round(max(MOOD_MIN, min(steps * MOOD_STEP, MOOD_MAX)), 2)})
        elif key == "color_mood_range":
            app.update_config({"color_mood_range": round(max(MOOD_RANGE_MIN, min(float(value), MOOD_RANGE_MAX)) * 2) / 2})
        elif key == "vibrance":
            app.update_config({"vibrance": round(max(VIBRANCE_MIN, min(float(value), VIBRANCE_MAX)), 2)})
        elif key == "led_blur":
            app.update_config({"led_blur": max(0, min(int(round(float(value))), BLUR_LEVELS))})
        elif key == "smoothing_mode":
            app.update_config({"smoothing_mode": LABEL_MODES.get(value, value)})
        elif key == "smoothing_time":
            app.update_config({"smoothing_time_ms": float(value)})
        elif key == "letterbox":
            app.update_config({"letterbox": value.upper() == "ON"})
        elif key == "wled_release":
            app.update_config({"wled_release": value.upper() == "ON"})
        elif key == "picture_off_delay":
            app.update_config({"picture_off_delay_s": round(float(value))})  # kept in 0..3600 by the settings
        elif key == "test_sides":
            app.test_sides()
        elif key == "led_profile_enabled":
            app.update_config({"led_profile_enabled": value.upper() == "ON"})
        elif key in ("calibrate", "calibrate_colors", "calibrate_corners", "calibrate_leds"):
            from . import calibration

            calibration.start(app, kind={"calibrate_colors": "colors", "calibrate_corners": "corners",
                                         "calibrate_leds": "leds"}.get(key, "basic"))
        else:
            raise ValueError("unbekannter Befehl")
        self.publish_state()  # echo, so Home Assistant shows the real value even if nothing changed

    def publish_discovery(self) -> None:
        cfg = self.app.cfg
        node, prefix = cfg.mqtt_node_id, cfg.mqtt_discovery_prefix.strip("/")
        device = {"identifiers": [node], "name": "AmbiCam", "manufacturer": "TCL-WLED-AmbiLight",
                  "model": "Kamera-Ambilight", "sw_version": __version__}
        avail = self.topic("availability")

        def entity(component: str, object_id: str, name: str, **extra) -> None:
            # no "object_id": deprecated in newer Home Assistant; entity ids come from device + name
            payload = {"name": name, "unique_id": f"{node}_{object_id}",
                       "availability_topic": avail, "device": device, **extra}
            self._publish(f"{prefix}/{component}/{node}/{object_id}/config", json.dumps(payload), retain=True, qos=1)

        def st(k: str) -> str:
            return self.topic("state", k)

        def cmd(k: str) -> str:
            return self.topic("set", k)

        # name None: the main switch of the device, shown simply as "AmbiCam" (the entity takes the device's name)
        entity("switch", "camera_enabled", None, command_topic=cmd("camera_enabled"), state_topic=st("camera_enabled"),
               icon="mdi:camera")
        # The "Ambilight" switch is gone: the WLED strip always has power, so the one switch "AmbiCam" is all there is to switch.
        # An empty retained message removes the old entity (and its state) from Home Assistant by itself.
        self._publish(f"{prefix}/switch/{node}/enabled/config", "", retain=True, qos=1)
        self._publish(st("enabled"), "", retain=True, qos=1)
        entity("number", "brightness", "Helligkeit", command_topic=cmd("brightness"), state_topic=st("brightness"),
               min=0, max=100, step=1, mode="slider", unit_of_measurement="%", icon="mdi:brightness-6")
        entity("number", "brightness_balance", "Helligkeitsverteilung", command_topic=cmd("brightness_balance"),
               state_topic=st("brightness_balance"), min=BALANCE_MIN, max=BALANCE_MAX, step=BALANCE_STEP, mode="slider",
               icon="mdi:arrow-up-down")
        entity("number", "dark_tone", "Dunkelton-Stabilisierung", command_topic=cmd("dark_tone"),
               state_topic=st("dark_tone"), min=DARK_TONE_MIN, max=DARK_TONE_MAX, step=DARK_TONE_STEP, mode="slider",
               icon="mdi:weather-night")
        entity("number", "gain_knee", "Verstärkung ab Helligkeit", command_topic=cmd("gain_knee"),
               state_topic=st("gain_knee"), min=0, max=GAIN_KNEE_MAX, step=GAIN_KNEE_STEP, mode="slider",
               icon="mdi:brightness-auto")
        entity("select", "smoothing_mode", "Glättung", command_topic=cmd("smoothing_mode"),
               state_topic=st("smoothing_mode"), options=list(MODE_LABELS.values()), icon="mdi:sine-wave")
        entity("number", "smoothing_time", "Glättungszeit", command_topic=cmd("smoothing_time"),
               state_topic=st("smoothing_time"), min=25, max=2000, step=25, mode="box",
               unit_of_measurement="ms", icon="mdi:timer-sand")
        entity("number", "saturation", "Sättigung", command_topic=cmd("saturation"), state_topic=st("saturation"),
               min=SATURATION_MIN, max=SATURATION_MAX, step=0.1, mode="slider", icon="mdi:palette-outline")
        entity("number", "color_gain", "Farbverstärkung", command_topic=cmd("color_gain"), state_topic=st("color_gain"),
               min=GAIN_MIN, max=GAIN_MAX, step=0.1, mode="slider", icon="mdi:brightness-7")
        entity("number", "color_temperature", "Farbtemperatur", command_topic=cmd("color_temperature"),
               state_topic=st("color_temperature"), min=MOOD_MIN, max=MOOD_MAX, step=MOOD_STEP, mode="slider",
               icon="mdi:sun-thermometer-outline")
        entity("number", "color_tint", "Farbton", command_topic=cmd("color_tint"), state_topic=st("color_tint"),
               min=MOOD_MIN, max=MOOD_MAX, step=MOOD_STEP, mode="slider", icon="mdi:palette")
        entity("number", "color_mood_range", "Farbtemperatur und Farbton: Bereich", command_topic=cmd("color_mood_range"),
               state_topic=st("color_mood_range"), min=MOOD_RANGE_MIN, max=MOOD_RANGE_MAX, step=0.5, mode="box",
               entity_category="config", icon="mdi:arrow-expand-horizontal")
        entity("number", "vibrance", "Vibrance", command_topic=cmd("vibrance"), state_topic=st("vibrance"),
               min=VIBRANCE_MIN, max=VIBRANCE_MAX, step=0.1, mode="slider", icon="mdi:palette-swatch-variant")
        entity("number", "led_blur", "Weichzeichnung", command_topic=cmd("led_blur"), state_topic=st("led_blur"),
               min=0, max=BLUR_LEVELS, step=1, mode="slider", icon="mdi:blur")
        entity("switch", "letterbox", "Filmbalken erkennen", command_topic=cmd("letterbox"),
               state_topic=st("letterbox"), icon="mdi:movie-open-outline")
        entity("switch", "wled_release", "WLED freigeben ohne TV-Bild", command_topic=cmd("wled_release"),
               state_topic=st("wled_release"), icon="mdi:led-strip-variant-off")
        entity("button", "test_sides", "LED-Seiten prüfen", command_topic=cmd("test_sides"),
               payload_press="PRESS", entity_category="diagnostic")
        entity("button", "calibrate_corners", "Ecken automatisch erkennen", command_topic=cmd("calibrate_corners"),
               payload_press="PRESS", entity_category="config", icon="mdi:crop-free")
        entity("button", "calibrate", "Automatisch einmessen", command_topic=cmd("calibrate"),
               payload_press="PRESS", entity_category="config", icon="mdi:target")
        entity("button", "calibrate_leds", "LEDs kalibrieren", command_topic=cmd("calibrate_leds"),
               payload_press="PRESS", entity_category="config", icon="mdi:led-strip-variant")
        entity("switch", "led_profile_enabled", "LED-Korrektur", command_topic=cmd("led_profile_enabled"),
               state_topic=st("led_profile_enabled"), icon="mdi:led-strip-variant")
        entity("button", "calibrate_colors", "Farben automatisch kalibrieren", command_topic=cmd("calibrate_colors"),
               payload_press="PRESS", entity_category="config", icon="mdi:palette")
        entity("binary_sensor", "profile_mismatch", "Farbprofil passt nicht", state_topic=st("profile_mismatch"),
               payload_on="ON", payload_off="OFF", device_class="problem", entity_category="diagnostic")
        entity("binary_sensor", "camera_moved", "Kamera verschoben", state_topic=st("camera_moved"),
               payload_on="ON", payload_off="OFF", device_class="problem", entity_category="diagnostic")
        entity("sensor", "fps", "Kamera-Bildrate", state_topic=st("fps"), unit_of_measurement="fps",
               state_class="measurement", entity_category="diagnostic")
        entity("sensor", "output_fps", "Ausgaberate", state_topic=st("output_fps"), unit_of_measurement="fps",
               state_class="measurement", entity_category="diagnostic")
        entity("sensor", "process_ms", "Verarbeitungszeit", state_topic=st("process_ms"), unit_of_measurement="ms",
               state_class="measurement", entity_category="diagnostic")
        # "TV Bild aktiv" shows "off" without a camera (switched off, or no frames because of an error): an automation wants a plain on/off
        entity("binary_sensor", "picture_active", "TV Bild aktiv", state_topic=st("picture_active"), payload_on="ON",
               payload_off="OFF", icon="mdi:television-play")
        # the number that the thresholds of "TV Bild aktiv" and of the release of WLED are compared with
        entity("sensor", "picture_level", "Bildhelligkeit", state_topic=st("picture_level"), state_class="measurement",
               suggested_display_precision=1, entity_category="diagnostic", icon="mdi:brightness-percent")
        entity("number", "picture_off_delay", "TV Bild aktiv: Nachlaufzeit", command_topic=cmd("picture_off_delay"),
               state_topic=st("picture_off_delay"), min=0, max=3600, step=10, mode="box", unit_of_measurement="s",
               entity_category="config", icon="mdi:timer-outline")
        entity("binary_sensor", "camera_on", "Kamera aktiv", state_topic=st("camera_on"), payload_on="ON",
               payload_off="OFF", device_class="running", entity_category="diagnostic")
        entity("binary_sensor", "wled", "WLED erreichbar", state_topic=st("wled"), payload_on="ON",
               payload_off="OFF", device_class="connectivity", entity_category="diagnostic")
        entity("sensor", "error", "Letzter Fehler", state_topic=st("error"), entity_category="diagnostic",
               icon="mdi:alert-circle-outline")

    def publish_state(self) -> None:
        if not self.connected:
            return
        cfg = self.app.cfg
        states = {
            "camera_enabled": "ON" if cfg.camera_enabled else "OFF",
            "brightness": str(round(cfg.brightness * 100)),
            "brightness_balance": f"{cfg.brightness_balance:.2f}",
            "dark_tone": f"{cfg.dark_tone:.2f}",
            "gain_knee": str(int(round(cfg.gain_knee))),
            "smoothing_mode": MODE_LABELS.get(cfg.smoothing_mode, cfg.smoothing_mode),
            "smoothing_time": str(round(cfg.smoothing_time_ms)),
            "saturation": f"{cfg.saturation:.2f}",
            "vibrance": f"{cfg.vibrance:.2f}",
            "color_temperature": f"{cfg.color_temperature:.2f}",
            "color_tint": f"{cfg.color_tint:.2f}",
            "color_mood_range": f"{cfg.color_mood_range:.1f}",
            "color_gain": f"{cfg.color_gain:.2f}",
            "led_blur": str(int(cfg.led_blur)),
            "letterbox": "ON" if cfg.letterbox else "OFF",
            "led_profile_enabled": "ON" if cfg.led_profile_enabled else "OFF",
            "wled_release": "ON" if cfg.wled_release else "OFF",
            "picture_off_delay": str(int(round(cfg.picture_off_delay_s))),
        }
        for key, value in states.items():
            self._publish(self.topic("state", key), value, retain=True)
        self.publish_sensors()

    def publish_sensors(self) -> None:
        if not self.connected:
            return
        s = self.app.stats
        level = self.app.picture_level
        wled = self.wled_ok
        if wled is None:
            wled = bool(self.app.cfg.wled_host) and self.app.sender.last_error is None
        values = {
            "fps": f"{s.get('fps', 0.0):.1f}",
            "output_fps": f"{s.get('output_fps', 0.0):.1f}",
            "process_ms": f"{s.get('process_ms', 0.0):.1f}",
            "wled": "ON" if wled else "OFF",
            "camera_on": "ON" if self.app.camera_on else "OFF",
            "picture_active": "ON" if self.app.picture_active else "OFF",
            "picture_level": "None" if level is None else f"{level:.1f}",  # "None" = "unknown" in Home Assistant
            "camera_moved": "ON" if self.app.drift.get("moved") else "OFF",
            "profile_mismatch": "ON" if self.app.profile_check.get("state") == "mismatch" else "OFF",
            "error": s.get("error") or self.app.sender.last_error or self.app.calibration.get("error") or "keiner",
        }
        for key, value in values.items():
            self._publish(self.topic("state", key), value)

    def _sensor_loop(self) -> None:
        rounds = 0
        every = max(int(round(SENSOR_INTERVAL / PICTURE_POLL)), 1)
        ticks = 0
        shown = None
        while not self._halt.wait(PICTURE_POLL):
            ticks += 1
            if ticks % every:
                active = self.app.picture_active
                if active != shown and self.connected:
                    self._publish(self.topic("state", "picture_active"), "ON" if active else "OFF")
                    shown = active
                continue
            if rounds % WLED_CHECK_EVERY == 0 and self.app.cfg.wled_host:
                try:
                    self.app.wled_info()
                    self.wled_ok = True
                except Exception:
                    self.wled_ok = False
            rounds += 1
            self.publish_sensors()
            shown = self.app.picture_active

    def _publish(self, topic: str, payload: str, retain: bool = False, qos: int = 0) -> None:
        client = self._client
        if client is not None:
            client.publish(topic, payload, qos=qos, retain=retain)
