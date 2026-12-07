#!/usr/bin/env python3
"""
Request a JPEG from the ESP32-CAM through the local MQTT broker.

Legacy single-photo recovery sequence:
  1. Try an image request N times.
  2. If all N attempts fail, send one ESP32 restart request.
  3. Wait for the camera to publish an online status again when possible.
  4. Try an image request M more times.
  5. Report failure only if both phases fail.

Adapted from the supplied Cam (1).py. Matches this project's src/main.cpp:
  CAM <id>/get
  CAM <id>/restart
  CAM <id>/meta
  CAM <id>/done
  CAM <id>/status
  CAM <id>/image/<request_id>/chunk/<index>

Install the MQTT dependency (HDR also uses numpy and OpenCV):
  python3 -m pip install paho-mqtt

Run with CONFIG below:
  python3 Cam.py

Useful command line overrides:
  python3 Cam.py --quality 12 --exposure -2 --warmup 4 --label tray-A
  python3 Cam.py --hdr --white-balance daylight
  python3 Cam.py --broker auto
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import random
import re
import sys
import threading
import tempfile
import time
import uuid
import zlib
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, Iterable, Optional, Tuple

try:
    import paho.mqtt.client as mqtt
except ImportError:
    mqtt = None  # type: ignore[assignment]


# =============================================================================
# CONFIG
# Command line options override these values.
# =============================================================================
SCRIPT_DIR = Path(__file__).resolve().parent
IN_PROJECT = (SCRIPT_DIR / "platformio.ini").is_file() and SCRIPT_DIR.name == "camera_firmware"
PROJECT_ROOT = SCRIPT_DIR.parent if IN_PROJECT else SCRIPT_DIR

CONFIG: Dict[str, Any] = {
    "cam_id": 2,
    # Local Raspberry Pi Mosquitto broker. Use 127.0.0.1 when this script runs
    # on the Pi. Use a LAN IP when it runs on another computer. Set to "auto"
    # to read the retained Pi address from the cloud discovery topic.
    "mqtt_broker": "127.0.0.1",
    "mqtt_port": 1883,
    "mqtt_username": "",
    "mqtt_password": "",

    # Used only when mqtt_broker is "auto".
    "discovery_broker": "broker.hivemq.com",
    "discovery_port": 1883,
    "discovery_topic": "raspi/greenhouse1/pi1/ip",
    "discovery_username": "",
    "discovery_password": "",
    "discovery_timeout_s": 20.0,

    # N attempts before one restart, followed by M attempts after restart.
    "attempts_before_restart": 3,       # N
    "attempts_after_restart": 3,        # M
    "request_timeout_s": 90.0,
    "between_attempt_s": 1.5,

    # Restart monitoring. The M image attempts still run if the status messages
    # are missed or the ESP32 does not return online before this timeout.
    "restart_timeout_s": 75.0,
    "post_restart_settle_s": 1.5,

    # MQTT settings.
    "mqtt_connect_timeout_s": 15.0,
    "mqtt_publish_timeout_s": 5.0,
    "mqtt_keepalive_s": 30,

    # Output and image validation.
    "out_dir": str(PROJECT_ROOT / "results" / "camera" if IN_PROJECT else SCRIPT_DIR / "captures"),
    # None uses the camera's compiled setting. CLI flags override these values.
    "quality": None,            # 8..32, lower is higher JPEG quality
    "exposure": None,           # -5..5 auto-exposure target
    "warmup": None,             # 1..8 discarded frames per exposure attempt
    "highlight_balance": None,  # True or False
    "white_balance": None,      # auto, daylight, cloudy, office, home
    "hdr": False,               # Three separate MQTT captures, fused on the Pi
    "label": "",                # Optional tray, treatment or reference identifier
    "write_latest": True,
    "min_jpeg_bytes": 1024,
    "max_image_bytes": 8 * 1024 * 1024,
    "require_jpeg_eoi": True,

    "verbose": True,
}


REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
CRC32_RE = re.compile(r"^[0-9A-Fa-f]{8}$")
MAX_CHUNK_BYTES = 128 * 1024
MAX_CHUNKS = 8192
DONE_GRACE_S = 0.75
STATUS_HISTORY_SIZE = 64
WB_MODES = {"auto": 0, "daylight": 1, "cloudy": 2, "office": 3, "home": 4}
SHOT_LIMITS = {"q": (8, 32), "ae": (-5, 5), "warmup": (1, 8), "balance": (0, 1), "wb": (0, 4)}
HDR_LEVELS = (-4, -2, 0)


def encode_shot(request_id: str, settings: dict) -> str:
    """Format a scoped get command after checking the same bounds as CAM 2."""
    if not REQUEST_ID_RE.fullmatch(request_id):
        raise ValueError("invalid camera request ID")
    parts = [f"get:{request_id}"]
    for key, value in settings.items():
        if key not in SHOT_LIMITS:
            raise ValueError(f"unknown camera setting {key!r}")
        low, high = SHOT_LIMITS[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
        parts.append(f"{key}={value}")
    return ";".join(parts)


def confirmed_settings(meta: dict, settings: dict, cam_id: int) -> bool:
    """Check that this camera applied each requested field before accepting the image."""
    if not settings:
        return True
    if meta.get("mqtt_shot_version") != 1 or meta.get("cam_id") != cam_id:
        return False
    fields = {"q": "jpeg_quality", "ae": "ae_start", "warmup": "warmup_frames",
              "balance": "auto_highlight_balance", "wb": "wb_mode"}
    if any(meta.get(fields[key]) != value for key, value in settings.items()):
        return False
    if "ae" in settings and not meta.get("auto_highlight_balance"):
        return meta.get("last_exposure", {}).get("ae_level") == settings["ae"]
    return True


# =============================================================================
# General helpers
# =============================================================================

def now_tag() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]


def short_exception(exc: BaseException, max_len: int = 220) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= max_len else text[: max_len - 3] + "..."


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A Pi may save images on a mounted drive. Atomic replacement needs a
    # temporary file on that same filesystem.
    temporary_dir = PROJECT_ROOT / "tmp" / "camera" if IN_PROJECT else path.parent
    temporary_dir.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=temporary_dir, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def validate_jpeg(
    data: bytes,
    min_bytes: int,
    require_eoi: bool,
) -> Tuple[bool, str]:
    if not data:
        return False, "empty image"
    if len(data) < min_bytes:
        return False, f"image too small: {len(data)} < {min_bytes} bytes"
    if data[:2] != b"\xFF\xD8":
        return False, f"missing JPEG SOI marker, first bytes={data[:12]!r}"
    if data[-2:] != b"\xFF\xD9":
        if require_eoi:
            return False, f"missing JPEG EOI marker, last bytes={data[-12:]!r}"
        return True, "jpeg_ok_without_eoi"
    return True, "jpeg_ok"


def make_request_id(prefix: str, cam_id: int) -> str:
    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    request_id = f"{prefix}{cam_id}-{timestamp}-{uuid.uuid4().hex[:10]}"
    if not REQUEST_ID_RE.fullmatch(request_id):
        raise RuntimeError(f"generated invalid request ID: {request_id!r}")
    return request_id


def rc_value(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        nested = getattr(value, "value", None)
        try:
            return int(nested)
        except (TypeError, ValueError):
            return -1


def subscription_failed(value: Any) -> bool:
    marker = getattr(value, "is_failure", None)
    if isinstance(marker, bool):
        return marker
    code = rc_value(value)
    return code == 0x80 or code >= 128


def require_paho() -> None:
    if mqtt is None:
        raise RuntimeError(
            "paho-mqtt is not installed. Run: python3 -m pip install paho-mqtt"
        )


def create_mqtt_client(client_id: str) -> Any:
    require_paho()
    assert mqtt is not None

    callback_api = getattr(mqtt, "CallbackAPIVersion", None)
    if callback_api is not None:
        try:
            return mqtt.Client(
                callback_api_version=callback_api.VERSION1,
                client_id=client_id,
                clean_session=True,
                protocol=mqtt.MQTTv311,
            )
        except (AttributeError, TypeError):
            pass

    return mqtt.Client(
        client_id=client_id,
        clean_session=True,
        protocol=mqtt.MQTTv311,
    )


def set_credentials(client: Any, username: str, password: str) -> None:
    if username:
        client.username_pw_set(username, password)


def wait_for_publish(info: Any, timeout_s: float) -> None:
    require_paho()
    assert mqtt is not None

    if rc_value(getattr(info, "rc", -1)) != mqtt.MQTT_ERR_SUCCESS:
        raise ConnectionError(f"MQTT publish returned rc={getattr(info, 'rc', None)}")

    waiter = getattr(info, "wait_for_publish", None)
    if callable(waiter):
        try:
            waiter(timeout=timeout_s)
        except TypeError:
            # Some old Paho releases do not accept a timeout. Poll instead of
            # calling an unbounded wait.
            published = getattr(info, "is_published", None)
            deadline = time.monotonic() + timeout_s
            while (
                callable(published)
                and not published()
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)

    published = getattr(info, "is_published", None)
    if callable(published) and not published():
        raise TimeoutError(f"MQTT publish did not finish within {timeout_s:.1f}s")


def parse_ipv4_payload(payload: bytes) -> str:
    text = payload.decode("utf-8", errors="strict").strip()
    candidate = text

    if text.startswith("{"):
        value = json.loads(text)
        if not isinstance(value, dict) or not isinstance(value.get("ip"), str):
            raise ValueError("discovery JSON must contain a string 'ip' field")
        candidate = value["ip"].strip()

    address = ipaddress.ip_address(candidate)
    if address.version != 4:
        raise ValueError(f"expected an IPv4 address, received {candidate!r}")
    return str(address)


def is_auto_broker(value: Optional[str]) -> bool:
    return value is None or value.strip().lower() in {"", "auto", "discover"}


def read_cached_broker(path: Path) -> Optional[str]:
    try:
        value = path.read_text(encoding="utf-8").strip()
        return value or None
    except OSError:
        return None


def write_cached_broker(path: Path, broker: str) -> None:
    try:
        atomic_write(path, (broker.strip() + "\n").encode("utf-8"))
    except OSError:
        pass


# =============================================================================
# Optional cloud discovery of the local Raspberry Pi broker
# =============================================================================

def discover_local_broker(
    *,
    broker: str,
    port: int,
    topic: str,
    username: str,
    password: str,
    timeout_s: float,
) -> str:
    require_paho()
    assert mqtt is not None

    result: Dict[str, Optional[str]] = {"ip": None, "error": None}
    finished = threading.Event()
    client = create_mqtt_client(
        f"pi-ip-discovery-{os.getpid()}-{random.randint(1000, 9999)}"
    )
    set_credentials(client, username, password)

    def on_connect(
        inner_client: Any,
        userdata: Any,
        flags: Any,
        rc: Any,
        properties: Any = None,
    ) -> None:
        del userdata, flags, properties
        if rc_value(rc) != 0:
            result["error"] = f"cloud broker rejected connection, rc={rc_value(rc)}"
            finished.set()
            return
        subscribe_rc, _ = inner_client.subscribe(topic, qos=0)
        if rc_value(subscribe_rc) != mqtt.MQTT_ERR_SUCCESS:
            result["error"] = f"cloud subscribe failed, rc={rc_value(subscribe_rc)}"
            finished.set()

    def on_message(inner_client: Any, userdata: Any, message: Any) -> None:
        del inner_client, userdata
        try:
            result["ip"] = parse_ipv4_payload(bytes(message.payload))
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            result["error"] = short_exception(exc)
        finished.set()

    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=4)

    loop_started = False
    try:
        connect_rc = client.connect(broker, int(port), keepalive=20)
        if rc_value(connect_rc) != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(f"cloud connect returned rc={rc_value(connect_rc)}")
        client.loop_start()
        loop_started = True

        if not finished.wait(timeout_s):
            raise TimeoutError(
                f"no retained broker IP within {timeout_s:.1f}s on {topic}"
            )
        if result["ip"]:
            return str(result["ip"])
        raise RuntimeError(result["error"] or "cloud broker discovery failed")
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
        if loop_started:
            try:
                client.loop_stop()
            except Exception:
                pass


# =============================================================================
# MQTT image receiver
# =============================================================================

@dataclass
class TransferState:
    request_id: str
    metadata: Optional[Dict[str, Any]] = None
    done: Optional[Dict[str, Any]] = None
    chunks: Dict[int, bytes] = field(default_factory=dict)
    received_bytes: int = 0
    error: Optional[str] = None
    complete_since: Optional[float] = None


@dataclass(frozen=True)
class CaptureResult:
    ok: bool
    request_id: str
    reason: str
    data: Optional[bytes] = None
    metadata: Optional[Dict[str, Any]] = None
    camera_reply: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class StatusEvent:
    sequence: int
    payload: str


class MqttCameraReceiver:
    def __init__(
        self,
        *,
        cam_id: int,
        broker: str,
        port: int,
        username: str,
        password: str,
        keepalive_s: int,
        connect_timeout_s: float,
        publish_timeout_s: float,
        min_jpeg_bytes: int,
        max_image_bytes: int,
        require_jpeg_eoi: bool,
        verbose: bool,
    ) -> None:
        if cam_id < 1:
            raise ValueError("cam_id must be positive")
        if not broker.strip():
            raise ValueError("broker must not be empty")
        if not 1 <= int(port) <= 65535:
            raise ValueError("MQTT port must be between 1 and 65535")
        if max_image_bytes < min_jpeg_bytes:
            raise ValueError("max_image_bytes must be at least min_jpeg_bytes")

        self.cam_id = int(cam_id)
        self.broker = broker.strip()
        self.port = int(port)
        self.keepalive_s = int(keepalive_s)
        self.connect_timeout_s = float(connect_timeout_s)
        self.publish_timeout_s = float(publish_timeout_s)
        self.min_jpeg_bytes = int(min_jpeg_bytes)
        self.max_image_bytes = int(max_image_bytes)
        self.require_jpeg_eoi = bool(require_jpeg_eoi)
        self.verbose = bool(verbose)

        self.base_topic = f"CAM {self.cam_id}"
        self.topic_get = f"{self.base_topic}/get"
        self.topic_restart = f"{self.base_topic}/restart"
        self.topic_meta = f"{self.base_topic}/meta"
        self.topic_done = f"{self.base_topic}/done"
        self.topic_status = f"{self.base_topic}/status"
        self.topic_scoped_chunks = f"{self.base_topic}/image/+/chunk/+"
        self.topic_legacy_chunks = f"{self.base_topic}/chunk/+"

        client_id = (
            f"cam-receiver-{self.cam_id}-{os.getpid()}-"
            f"{random.randint(1000, 9999)}"
        )
        self.client = create_mqtt_client(client_id)
        set_credentials(self.client, username, password)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_subscribe = self._on_subscribe
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=8)

        self._condition = threading.Condition(threading.RLock())
        self._ready = threading.Event()
        self._connected = threading.Event()
        self._subscribe_mid: Optional[int] = None
        self._connection_error: Optional[str] = None
        self._active: Optional[TransferState] = None
        self._status_sequence = 0
        self._status_history: Deque[StatusEvent] = deque(
            maxlen=STATUS_HISTORY_SIZE
        )
        self._loop_started = False
        self._closing = False

    def log(self, message: str) -> None:
        if self.verbose:
            print(message, flush=True)

    def connect(self) -> None:
        require_paho()
        assert mqtt is not None

        self.log(f"[MQTT] Connecting to {self.broker}:{self.port}")
        try:
            connect_rc = self.client.connect(
                self.broker,
                self.port,
                keepalive=self.keepalive_s,
            )
        except Exception as exc:
            raise ConnectionError(
                f"MQTT connect call failed: {short_exception(exc)}"
            ) from exc

        if rc_value(connect_rc) != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(f"MQTT connect returned rc={rc_value(connect_rc)}")

        self.client.loop_start()
        self._loop_started = True
        if not self._ready.wait(self.connect_timeout_s):
            detail = self._connection_error or "connect or subscription timeout"
            raise TimeoutError(
                f"local MQTT session was not ready within "
                f"{self.connect_timeout_s:.1f}s: {detail}"
            )
        self.log("[MQTT] Connected and subscriptions acknowledged")

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._ready.clear()
        self._connected.clear()
        try:
            self.client.disconnect()
        except Exception:
            pass
        if self._loop_started:
            try:
                self.client.loop_stop()
            except Exception:
                pass
            self._loop_started = False

    def __enter__(self) -> "MqttCameraReceiver":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        del exc_type, exc, traceback
        self.close()

    # -------------------------------------------------------------------------
    # Paho callbacks
    # -------------------------------------------------------------------------

    def _on_connect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        rc: Any,
        properties: Any = None,
    ) -> None:
        del userdata, flags, properties
        require_paho()
        assert mqtt is not None

        code = rc_value(rc)
        if code != 0:
            self._connection_error = f"broker rejected connection, rc={code}"
            self._ready.clear()
            self._connected.clear()
            return

        self._connected.set()
        self._ready.clear()
        subscriptions = [
            (self.topic_meta, 0),
            (self.topic_done, 0),
            (self.topic_status, 0),
            (self.topic_scoped_chunks, 0),
            (self.topic_legacy_chunks, 0),
        ]
        subscribe_rc, mid = client.subscribe(subscriptions)
        if rc_value(subscribe_rc) != mqtt.MQTT_ERR_SUCCESS:
            self._connection_error = (
                f"subscription request failed, rc={rc_value(subscribe_rc)}"
            )
            return
        with self._condition:
            self._subscribe_mid = int(mid)

    def _on_subscribe(
        self,
        client: Any,
        userdata: Any,
        mid: int,
        granted_qos: Any,
        properties: Any = None,
    ) -> None:
        del client, userdata, properties
        with self._condition:
            expected_mid = self._subscribe_mid
        if expected_mid is not None and int(mid) != expected_mid:
            return

        granted: Iterable[Any]
        if isinstance(granted_qos, (list, tuple)):
            granted = granted_qos
        else:
            granted = [granted_qos]
        if any(subscription_failed(item) for item in granted):
            self._connection_error = "broker rejected at least one subscription"
            return

        self._connection_error = None
        self._ready.set()
        with self._condition:
            self._condition.notify_all()

    def _on_disconnect(
        self,
        client: Any,
        userdata: Any,
        rc: Any,
        properties: Any = None,
    ) -> None:
        del client, userdata, properties
        self._ready.clear()
        self._connected.clear()
        if not self._closing:
            self.log(f"[MQTT] Disconnected, rc={rc_value(rc)}")
        with self._condition:
            self._condition.notify_all()

    def _on_message(self, client: Any, userdata: Any, message: Any) -> None:
        del client, userdata
        topic = str(message.topic)
        payload = bytes(message.payload)

        if topic == self.topic_status:
            self._handle_status(payload)
        elif topic == self.topic_meta:
            self._handle_metadata(payload)
        elif topic == self.topic_done:
            self._handle_done(payload)
        else:
            self._handle_chunk(topic, payload)

    def _handle_status(self, payload: bytes) -> None:
        text = payload.decode("utf-8", errors="replace").strip()
        with self._condition:
            self._status_sequence += 1
            self._status_history.append(
                StatusEvent(self._status_sequence, text)
            )
            self._condition.notify_all()
        self.log(f"[STATUS] {text or '<empty>'}")

    def latest_status(self, timeout_s: float) -> dict:
        """Read the latest status received on this subscription (possibly retained)."""
        with self._condition:
            if not self._condition.wait_for(lambda: bool(self._status_history), timeout_s):
                raise TimeoutError("No camera status received from the broker")
            return json.loads(self._status_history[-1].payload)

    @staticmethod
    def _decode_json(payload: bytes, label: str) -> Tuple[Optional[Dict[str, Any]], str]:
        try:
            value = json.loads(payload.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, f"invalid {label} JSON: {short_exception(exc)}"
        if not isinstance(value, dict):
            return None, f"{label} JSON is not an object"
        return value, "ok"

    def _handle_metadata(self, payload: bytes) -> None:
        metadata, reason = self._decode_json(payload, "metadata")
        if metadata is None:
            self.log(f"[RX] {reason}")
            return

        request_id = metadata.get("req_id")
        if not isinstance(request_id, str):
            return

        with self._condition:
            state = self._active
            if state is None or request_id != state.request_id:
                return
            if state.metadata is not None and state.metadata != metadata:
                state.error = "conflicting duplicate metadata"
            else:
                state.metadata = metadata
                shape_error = self._metadata_shape_error(metadata, request_id)
                if shape_error:
                    state.error = shape_error
                self._check_existing_chunks_locked(state)
                self._mark_complete_locked(state)
            self._condition.notify_all()

    def _handle_done(self, payload: bytes) -> None:
        done, reason = self._decode_json(payload, "done")
        if done is None:
            self.log(f"[RX] {reason}")
            return

        request_id = done.get("req_id")
        if not isinstance(request_id, str):
            return

        with self._condition:
            state = self._active
            if state is None or request_id != state.request_id:
                return
            if state.done is not None and state.done != done:
                state.error = "conflicting duplicate done message"
            else:
                state.done = done
                if done.get("status") != "ok":
                    state.error = (
                        f"ESP32 transfer status={done.get('status')!r}, "
                        f"err={done.get('err', '')!r}, "
                        f"sent={done.get('sent_chunks')!r}/"
                        f"{done.get('expected_chunks')!r}"
                    )
            self._condition.notify_all()

    def _handle_chunk(self, topic: str, payload: bytes) -> None:
        with self._condition:
            state = self._active
            if state is None or state.error is not None:
                return

            index = self._chunk_index_for_state(topic, state)
            if index is None:
                return
            if index < 0 or index >= MAX_CHUNKS:
                state.error = f"invalid chunk index {index}"
                self._condition.notify_all()
                return
            if not payload or len(payload) > MAX_CHUNK_BYTES:
                state.error = f"invalid chunk size {len(payload)} at index {index}"
                self._condition.notify_all()
                return

            if state.metadata is not None:
                expected = state.metadata.get("chunks")
                if (
                    isinstance(expected, int)
                    and not isinstance(expected, bool)
                    and index >= expected
                ):
                    state.error = (
                        f"out-of-range chunk {index}; metadata chunks={expected}"
                    )
                    self._condition.notify_all()
                    return

            previous = state.chunks.get(index)
            if previous is not None:
                if previous != payload:
                    state.error = f"conflicting duplicate chunk {index}"
                self._condition.notify_all()
                return

            projected = state.received_bytes + len(payload)
            if projected > self.max_image_bytes:
                state.error = (
                    f"received data exceeds max_image_bytes={self.max_image_bytes}"
                )
                self._condition.notify_all()
                return

            state.chunks[index] = payload
            state.received_bytes = projected
            self._mark_complete_locked(state)
            self._condition.notify_all()

    def _chunk_index_for_state(
        self,
        topic: str,
        state: TransferState,
    ) -> Optional[int]:
        scoped_prefix = (
            f"{self.base_topic}/image/{state.request_id}/chunk/"
        )
        legacy_prefix = f"{self.base_topic}/chunk/"
        if topic.startswith(scoped_prefix):
            suffix = topic[len(scoped_prefix):]
        elif topic.startswith(legacy_prefix):
            suffix = topic[len(legacy_prefix):]
        else:
            return None
        if not suffix.isdigit():
            return None
        return int(suffix, 10)

    def _check_existing_chunks_locked(self, state: TransferState) -> None:
        if state.metadata is None or state.error is not None:
            return
        expected = state.metadata.get("chunks")
        image_length = state.metadata.get("len")
        if isinstance(expected, int) and not isinstance(expected, bool):
            invalid = [index for index in state.chunks if index >= expected]
            if invalid:
                state.error = (
                    f"received out-of-range chunk {min(invalid)} before metadata"
                )
                return
        if isinstance(image_length, int) and not isinstance(image_length, bool):
            if state.received_bytes > image_length:
                state.error = (
                    f"received {state.received_bytes} bytes, metadata len={image_length}"
                )

    @staticmethod
    def _mark_complete_locked(state: TransferState) -> None:
        if state.metadata is None or state.complete_since is not None:
            return
        count = state.metadata.get("chunks")
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            return
        if len(state.chunks) == count and all(
            index in state.chunks for index in range(count)
        ):
            state.complete_since = time.monotonic()

    def _metadata_shape_error(
        self,
        metadata: Dict[str, Any],
        request_id: str,
    ) -> Optional[str]:
        if metadata.get("req_id") != request_id:
            return "metadata request ID mismatch"
        if metadata.get("status") != "ready":
            return (
                f"ESP32 metadata status={metadata.get('status')!r}, "
                f"err={metadata.get('err', '')!r}"
            )

        values: Dict[str, int] = {}
        for key in ("len", "chunk_size", "chunks"):
            value = metadata.get(key)
            if isinstance(value, bool) or not isinstance(value, int):
                return f"metadata field {key!r} is not an integer"
            values[key] = value

        image_length = values["len"]
        chunk_size = values["chunk_size"]
        chunk_count = values["chunks"]
        if image_length < self.min_jpeg_bytes or image_length > self.max_image_bytes:
            return f"invalid metadata image length {image_length}"
        if chunk_size < 1 or chunk_size > MAX_CHUNK_BYTES:
            return f"invalid metadata chunk_size {chunk_size}"
        if chunk_count < 1 or chunk_count > MAX_CHUNKS:
            return f"invalid metadata chunks {chunk_count}"
        calculated = (image_length + chunk_size - 1) // chunk_size
        if chunk_count != calculated:
            return (
                f"metadata chunk count mismatch: announced={chunk_count}, "
                f"calculated={calculated}"
            )

        expected_scoped = (
            f"{self.base_topic}/image/{request_id}/chunk"
        )
        expected_legacy = f"{self.base_topic}/chunk"
        prefix = metadata.get("chunk_topic_prefix")
        if prefix not in {expected_scoped, expected_legacy}:
            return f"unexpected chunk_topic_prefix={prefix!r}"

        crc = metadata.get("crc32")
        if not isinstance(crc, str) or not CRC32_RE.fullmatch(crc):
            return f"invalid metadata crc32={crc!r}"
        return None

    # -------------------------------------------------------------------------
    # Commands and validation
    # -------------------------------------------------------------------------

    def _publish_command(self, topic: str, payload: str) -> None:
        require_paho()
        assert mqtt is not None

        if not self._ready.wait(self.connect_timeout_s):
            raise ConnectionError("local MQTT connection is not ready")
        info = self.client.publish(topic, payload=payload, qos=1, retain=False)
        wait_for_publish(info, self.publish_timeout_s)

    def request_image_once(self, timeout_s: float, settings: Optional[dict] = None) -> CaptureResult:
        request_id = make_request_id("img", self.cam_id)
        settings = dict(settings or {})
        payload = encode_shot(request_id, settings)
        state = TransferState(request_id=request_id)

        with self._condition:
            if self._active is not None:
                return CaptureResult(
                    False,
                    request_id,
                    "another image request is active",
                )
            self._active = state

        try:
            self.log(f"[IMAGE] Publishing {payload}")
            try:
                self._publish_command(self.topic_get, payload)
            except Exception as exc:
                return CaptureResult(
                    False,
                    request_id,
                    f"image request publish failed: {short_exception(exc)}",
                )

            deadline = time.monotonic() + timeout_s
            with self._condition:
                while True:
                    if state.error is not None:
                        break

                    done_status = (
                        state.done.get("status")
                        if state.done is not None
                        else None
                    )
                    if done_status is not None and done_status != "ok":
                        break
                    if done_status == "ok" and state.complete_since is not None:
                        break
                    if (
                        state.done is None
                        and state.complete_since is not None
                        and time.monotonic() - state.complete_since >= DONE_GRACE_S
                    ):
                        break

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(timeout=min(remaining, 0.25))

                snapshot = TransferState(
                    request_id=state.request_id,
                    metadata=dict(state.metadata) if state.metadata else None,
                    done=dict(state.done) if state.done else None,
                    chunks=dict(state.chunks),
                    received_bytes=state.received_bytes,
                    error=state.error,
                    complete_since=state.complete_since,
                )

            if snapshot.error:
                return CaptureResult(
                    False,
                    request_id,
                    snapshot.error,
                    metadata=snapshot.metadata,
                    camera_reply=snapshot.done,
                )
            result = self._assemble_result(snapshot)
            if result.ok and not confirmed_settings(result.metadata or {}, settings, self.cam_id):
                return CaptureResult(False, request_id, "camera settings confirmation mismatch",
                                     metadata=result.metadata, camera_reply=snapshot.done)
            return result
        finally:
            with self._condition:
                if self._active is state:
                    self._active = None

    def _assemble_result(self, state: TransferState) -> CaptureResult:
        metadata = state.metadata
        if metadata is None:
            return CaptureResult(
                False,
                state.request_id,
                (
                    "request timed out before metadata; "
                    f"received_chunks={len(state.chunks)}"
                ),
            )

        shape_error = self._metadata_shape_error(metadata, state.request_id)
        if shape_error:
            return CaptureResult(
                False,
                state.request_id,
                shape_error,
                metadata=metadata,
            )

        image_length = int(metadata["len"])
        chunk_size = int(metadata["chunk_size"])
        chunk_count = int(metadata["chunks"])

        done = state.done
        if done is not None:
            if done.get("req_id") != state.request_id:
                return CaptureResult(
                    False, state.request_id, "done request ID mismatch", metadata=metadata
                )
            if done.get("status") != "ok":
                return CaptureResult(
                    False,
                    state.request_id,
                    f"ESP32 done status={done.get('status')!r}",
                    metadata=metadata,
                )
            if done.get("sent_chunks") != chunk_count:
                return CaptureResult(
                    False,
                    state.request_id,
                    "done sent_chunks does not match metadata",
                    metadata=metadata,
                )
            if done.get("expected_chunks") != chunk_count:
                return CaptureResult(
                    False,
                    state.request_id,
                    "done expected_chunks does not match metadata",
                    metadata=metadata,
                )

        missing = [index for index in range(chunk_count) if index not in state.chunks]
        if missing:
            preview = ",".join(str(index) for index in missing[:12])
            suffix = "..." if len(missing) > 12 else ""
            return CaptureResult(
                False,
                state.request_id,
                f"missing {len(missing)} chunks: {preview}{suffix}",
                metadata=metadata,
            )

        for index in range(chunk_count):
            expected_size = (
                chunk_size
                if index < chunk_count - 1
                else image_length - chunk_size * (chunk_count - 1)
            )
            actual_size = len(state.chunks[index])
            if actual_size != expected_size:
                return CaptureResult(
                    False,
                    state.request_id,
                    f"chunk {index} size mismatch: {actual_size} != {expected_size}",
                    metadata=metadata,
                )

        data = b"".join(state.chunks[index] for index in range(chunk_count))
        if len(data) != image_length:
            return CaptureResult(
                False,
                state.request_id,
                f"assembled length mismatch: {len(data)} != {image_length}",
                metadata=metadata,
            )

        actual_crc = zlib.crc32(data) & 0xFFFFFFFF
        expected_crc = int(str(metadata["crc32"]), 16)
        if actual_crc != expected_crc:
            return CaptureResult(
                False,
                state.request_id,
                (
                    f"CRC32 mismatch: actual={actual_crc:08X}, "
                    f"expected={expected_crc:08X}"
                ),
                metadata=metadata,
            )

        jpeg_ok, jpeg_reason = validate_jpeg(
            data,
            self.min_jpeg_bytes,
            self.require_jpeg_eoi,
        )
        if not jpeg_ok:
            return CaptureResult(
                False,
                state.request_id,
                jpeg_reason,
                metadata=metadata,
            )

        done_note = "" if done is not None else ", complete_without_done"
        return CaptureResult(
            True,
            state.request_id,
            f"{jpeg_reason}, crc32={actual_crc:08X}{done_note}",
            data=data,
            metadata=metadata,
        )

    def request_restart(self, timeout_s: float) -> Tuple[bool, str]:
        request_id = make_request_id("rst", self.cam_id)
        with self._condition:
            baseline = self._status_sequence

        self.log(f"[RESET] Publishing restart:{request_id}")
        try:
            self._publish_command(
                self.topic_restart,
                f"restart:{request_id}",
            )
        except Exception as exc:
            return False, f"restart publish failed: {short_exception(exc)}"

        deadline = time.monotonic() + timeout_s
        saw_restart = False
        restart_sequence: Optional[int] = None

        with self._condition:
            while True:
                events = [
                    event for event in self._status_history
                    if event.sequence > baseline
                ]
                for event in events:
                    state, event_request_id = self._parse_status(event.payload)
                    if state == "restarting" and event_request_id in (None, request_id):
                        saw_restart = True
                        restart_sequence = event.sequence
                    elif state == "online":
                        if restart_sequence is None or event.sequence > restart_sequence:
                            if saw_restart:
                                return True, "restart acknowledged and camera is online"
                            return True, "camera published online after restart request"

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(timeout=min(remaining, 0.5))

        if saw_restart:
            return False, "restart acknowledged, but camera did not return online"
        return False, "no restart acknowledgement or new online status was observed"

    @staticmethod
    def _parse_status(payload: str) -> Tuple[Optional[str], Optional[str]]:
        text = payload.strip()
        if not text:
            return None, None
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            value = None

        if isinstance(value, dict):
            state = value.get("state")
            request_id = value.get("req_id")
            state_text = state.lower() if isinstance(state, str) else None
            request_text = request_id if isinstance(request_id, str) else None
            return state_text, request_text

        lower = text.lower()
        if lower.startswith("online cam"):
            return "online", None
        if lower.startswith("offline cam"):
            return "offline", None
        if lower.startswith("restarting"):
            return "restarting", None
        return None, None


# =============================================================================
# Arguments
# =============================================================================

def add_bool_pair(parser: argparse.ArgumentParser, name: str, help_text: str) -> None:
    destination = name.replace("-", "_")
    parser.add_argument(
        f"--{name}",
        dest=destination,
        action="store_const",
        const=True,
        default=None,
        help=help_text,
    )
    parser.add_argument(
        f"--no-{name}",
        dest=destination,
        action="store_const",
        const=False,
        default=None,
        help=f"Disable: {help_text}",
    )


def parse_args(defaults=None) -> argparse.Namespace:
    defaults = CONFIG if defaults is None else defaults
    parser = argparse.ArgumentParser(
        description=(
            "Request an ESP32-CAM image over MQTT. Try N times, restart once, "
            "then try M more times."
        )
    )
    parser.add_argument("--cam-id", type=int, default=None)
    parser.add_argument("--status", action="store_true", help="Save the last advertised status and exit")
    parser.add_argument("--quality", type=int, help="JPEG quality 8..32 (lower = higher quality)")
    parser.add_argument("--exposure", type=int, help="Auto-exposure target -5..5")
    parser.add_argument("--warmup", type=int, help="Discard 1..8 frames per exposure")
    parser.add_argument("--white-balance", choices=WB_MODES)
    parser.add_argument("--label", help="Treatment or reference identifier saved with the image")
    add_bool_pair(parser, "hdr", "Acquire and fuse a three-frame exposure bracket on the Pi")
    add_bool_pair(parser, "highlight-balance", "Lower the AE target when bright pixels clip")
    parser.add_argument("--broker", default=None, help="Local MQTT host or 'auto'")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--username", default=None)
    parser.add_argument("--password", default=None)

    parser.add_argument("--discovery-broker", default=None)
    parser.add_argument("--discovery-port", type=int, default=None)
    parser.add_argument("--discovery-topic", default=None)
    parser.add_argument("--discovery-username", default=None)
    parser.add_argument("--discovery-password", default=None)
    parser.add_argument("--discovery-timeout-s", type=float, default=None)

    parser.add_argument(
        "--n",
        "--attempts-before-restart",
        dest="attempts_before_restart",
        type=int,
        default=None,
    )
    parser.add_argument(
        "--m",
        "--attempts-after-restart",
        dest="attempts_after_restart",
        type=int,
        default=None,
    )
    parser.add_argument("--request-timeout-s", type=float, default=None)
    parser.add_argument("--between-attempt-s", type=float, default=None)
    parser.add_argument("--restart-timeout-s", type=float, default=None)
    parser.add_argument("--post-restart-settle-s", type=float, default=None)
    parser.add_argument("--mqtt-connect-timeout-s", type=float, default=None)
    parser.add_argument("--mqtt-publish-timeout-s", type=float, default=None)
    parser.add_argument("--mqtt-keepalive-s", type=int, default=None)

    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--min-jpeg-bytes", type=int, default=None)
    parser.add_argument("--max-image-bytes", type=int, default=None)
    add_bool_pair(parser, "write-latest", "Also write latest_CAM<ID>.jpg")
    add_bool_pair(parser, "require-jpeg-eoi", "Require the JPEG EOI marker")
    add_bool_pair(parser, "verbose", "Show detailed MQTT status messages")

    args = parser.parse_args()

    def choose(value: Any, key: str) -> Any:
        return defaults[key] if value is None else value

    for key in ("quality", "exposure", "warmup", "white_balance", "highlight_balance", "hdr", "label"):
        setattr(args, key, choose(getattr(args, key), key))

    args.cam_id = choose(args.cam_id, "cam_id")
    args.mqtt_broker = choose(args.broker, "mqtt_broker")
    args.mqtt_port = choose(args.port, "mqtt_port")
    args.mqtt_username = choose(args.username, "mqtt_username")
    args.mqtt_password = choose(args.password, "mqtt_password")
    args.discovery_broker = choose(args.discovery_broker, "discovery_broker")
    args.discovery_port = choose(args.discovery_port, "discovery_port")
    args.discovery_topic = choose(args.discovery_topic, "discovery_topic")
    args.discovery_username = choose(
        args.discovery_username, "discovery_username"
    )
    args.discovery_password = choose(
        args.discovery_password, "discovery_password"
    )
    args.discovery_timeout_s = choose(
        args.discovery_timeout_s, "discovery_timeout_s"
    )
    args.attempts_before_restart = choose(
        args.attempts_before_restart, "attempts_before_restart"
    )
    args.attempts_after_restart = choose(
        args.attempts_after_restart, "attempts_after_restart"
    )
    args.request_timeout_s = choose(args.request_timeout_s, "request_timeout_s")
    args.between_attempt_s = choose(
        args.between_attempt_s, "between_attempt_s"
    )
    args.restart_timeout_s = choose(args.restart_timeout_s, "restart_timeout_s")
    args.post_restart_settle_s = choose(
        args.post_restart_settle_s, "post_restart_settle_s"
    )
    args.mqtt_connect_timeout_s = choose(
        args.mqtt_connect_timeout_s, "mqtt_connect_timeout_s"
    )
    args.mqtt_publish_timeout_s = choose(
        args.mqtt_publish_timeout_s, "mqtt_publish_timeout_s"
    )
    args.mqtt_keepalive_s = choose(args.mqtt_keepalive_s, "mqtt_keepalive_s")
    args.out_dir = choose(args.out_dir, "out_dir")
    args.min_jpeg_bytes = choose(args.min_jpeg_bytes, "min_jpeg_bytes")
    args.max_image_bytes = choose(args.max_image_bytes, "max_image_bytes")
    args.write_latest = choose(args.write_latest, "write_latest")
    args.require_jpeg_eoi = choose(args.require_jpeg_eoi, "require_jpeg_eoi")
    args.verbose = choose(args.verbose, "verbose")
    return args


def validate_args(args: argparse.Namespace) -> None:
    if int(args.cam_id) < 1:
        raise ValueError("cam_id must be at least 1")
    if not 1 <= int(args.mqtt_port) <= 65535:
        raise ValueError("mqtt_port must be between 1 and 65535")
    if int(args.attempts_before_restart) < 1:
        raise ValueError("N must be at least 1")
    if int(args.attempts_after_restart) < 1:
        raise ValueError("M must be at least 1")
    for name in (
        "request_timeout_s",
        "restart_timeout_s",
        "mqtt_connect_timeout_s",
        "mqtt_publish_timeout_s",
    ):
        if float(getattr(args, name)) <= 0:
            raise ValueError(f"{name} must be positive")
    if float(args.between_attempt_s) < 0:
        raise ValueError("between_attempt_s cannot be negative")
    if float(args.post_restart_settle_s) < 0:
        raise ValueError("post_restart_settle_s cannot be negative")
    if int(args.min_jpeg_bytes) < 4:
        raise ValueError("min_jpeg_bytes must be at least 4")
    if int(args.max_image_bytes) < int(args.min_jpeg_bytes):
        raise ValueError("max_image_bytes must be at least min_jpeg_bytes")


# =============================================================================
# Main workflow
# =============================================================================

def run_capture_phase(
    receiver: MqttCameraReceiver,
    *,
    label: str,
    attempts: int,
    request_timeout_s: float,
    between_attempt_s: float,
    settings: Optional[dict] = None,
    on_failure=None,
) -> Tuple[Optional[CaptureResult], str]:
    last_reason = "no attempt made"
    for attempt in range(1, attempts + 1):
        print(f"[{label}] Image attempt {attempt}/{attempts}", flush=True)
        result = receiver.request_image_once(request_timeout_s, settings)
        if result.ok:
            print(
                f"[{label}] Image received, request_id={result.request_id}",
                flush=True,
            )
            return result, result.reason

        last_reason = result.reason
        if on_failure:
            on_failure(result)
        print(
            f"[{label}] Attempt {attempt}/{attempts} failed: {result.reason}",
            flush=True,
        )
        if attempt < attempts and between_attempt_s > 0:
            time.sleep(between_attempt_s + random.uniform(0.0, 0.35))
    return None, last_reason


def resolve_local_broker(args: argparse.Namespace, output_dir: Path) -> str:
    configured = None if args.mqtt_broker is None else str(args.mqtt_broker)
    if not is_auto_broker(configured):
        assert configured is not None
        return configured.strip()

    cache_path = output_dir / "local_mqtt_broker.txt"
    cached = read_cached_broker(cache_path)
    try:
        print(
            f"[DISCOVERY] Waiting for retained Pi IP on "
            f"{args.discovery_broker}:{args.discovery_port} "
            f"topic={args.discovery_topic}",
            flush=True,
        )
        discovered = discover_local_broker(
            broker=str(args.discovery_broker),
            port=int(args.discovery_port),
            topic=str(args.discovery_topic),
            username=str(args.discovery_username),
            password=str(args.discovery_password),
            timeout_s=float(args.discovery_timeout_s),
        )
        write_cached_broker(cache_path, discovered)
        print(f"[DISCOVERY] Local broker is {discovered}", flush=True)
        return discovered
    except Exception as exc:
        if cached:
            print(
                f"[DISCOVERY] Failed ({short_exception(exc)}). "
                f"Using cached broker {cached}",
                flush=True,
            )
            return cached
        raise


def requested_settings(args: argparse.Namespace) -> dict:
    if args.hdr and (args.exposure is not None or args.highlight_balance is True):
        raise ValueError("HDR sets the three exposure targets and disables highlight retries")
    settings = {key: value for key, value in (
        ("q", args.quality), ("ae", args.exposure), ("warmup", args.warmup)
    ) if value is not None}
    if args.white_balance is not None:
        settings["wb"] = WB_MODES[args.white_balance]
    if args.highlight_balance is not None:
        if type(args.highlight_balance) is not bool:
            raise ValueError("highlight_balance must be True, False, or None")
        settings["balance"] = int(args.highlight_balance)
    elif args.exposure is not None:
        settings["balance"] = 0
    encode_shot("validate", settings)
    if len(args.label) > 128:
        raise ValueError("Use at most 128 characters for the experiment label")
    return settings


def save_json(path: Path, document: dict) -> None:
    atomic_write(path, (json.dumps(document, indent=2) + "\n").encode("utf-8"))


def record_error(args, stage, reason, *, settings=None, result=None, group=None) -> None:
    record = {"time_utc": datetime.now(timezone.utc).isoformat(), "cam_id": args.cam_id,
              "label": args.label, "stage": stage, "reason": reason, "requested": settings,
              "hdr_group": group}
    if result is not None:
        record.update(req_id=result.request_id, camera_reply=result.camera_reply,
                      metadata=result.metadata)
    with (Path(args.out_dir) / "errors.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def acquire_photo(receiver, args, settings, group):
    def log_failure(result):
        source = "camera" if result.camera_reply and result.camera_reply.get("status") == "error" else "receiver"
        record_error(args, source, result.reason, settings=settings, result=result, group=group)

    # An experiment capture with settings is one bounded attempt. A failure leaves
    # the shared camera available to the next client and preserves earlier originals.
    controlled = bool(settings)
    common = dict(request_timeout_s=args.request_timeout_s,
                  between_attempt_s=args.between_attempt_s, settings=settings,
                  on_failure=log_failure)
    result, _ = run_capture_phase(receiver, label="CAPTURE", attempts=1 if controlled
                                  else args.attempts_before_restart, **common)
    if result is not None or controlled:
        return result
    print("[RESET] Requesting restart after failed default captures.", flush=True)
    ok, reason = receiver.request_restart(args.restart_timeout_s)
    print(f"[RESET] {reason}", flush=True)
    if not ok:
        record_error(args, "restart", reason)
    time.sleep(args.post_restart_settle_s)
    result, _ = run_capture_phase(receiver, label="AFTER RESET",
                                  attempts=args.attempts_after_restart, **common)
    return result


def save_photo(path, result, args, settings, group):
    metadata = dict(result.metadata)
    metadata.update(received_utc=datetime.now(timezone.utc).isoformat(),
                    label=args.label, requested=settings, hdr_group=group)
    atomic_write(path, result.data)
    save_json(path.with_suffix(".json"), metadata)
    print(f"[OK] Saved {len(result.data)} bytes, {metadata.get('w')}x{metadata.get('h')} "
          f"to {path} ({result.reason})", flush=True)


def fuse_saved_bracket(paths, output, cv2, np):
    images = [cv2.imread(str(path), cv2.IMREAD_COLOR) for path in paths]
    if any(image is None for image in images):
        raise ValueError("Could not decode an HDR original")
    means = [float(image.mean()) for image in images]
    if max(means) - min(means) < 3:
        raise ValueError("Bracket brightness barely changed; originals are saved")
    if any(image.shape != images[0].shape for image in images):
        raise ValueError("HDR source dimensions changed; originals are saved")
    merged = cv2.createMergeMertens(1.0, 1.0, 1.0).process(images)
    if not np.isfinite(merged).all():
        raise ValueError("Exposure fusion produced invalid pixels")
    pixels = np.rint(np.clip(merged, 0, 1) * 255).astype(np.uint8)
    ok, png = cv2.imencode(".png", pixels)
    if not ok:
        raise OSError("Could not encode fused image")
    atomic_write(output, png.tobytes())


def main(defaults=None) -> int:
    args = parse_args(defaults)
    output_dir = Path(args.out_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    args.out_dir = str(output_dir)
    receiver = None
    settings = {}
    group = None
    stage = "configuration"
    try:
        validate_args(args)
        require_paho()
        settings = requested_settings(args)
        if args.hdr and not args.status:
            try:
                import cv2
                import numpy as np
            except ImportError as exc:
                raise RuntimeError("HDR requires OpenCV (cv2) and numpy on the receiver") from exc
            cv2.setNumThreads(1)
        stage = "broker_discovery"
        broker = resolve_local_broker(args, output_dir)
        stage = "broker_connection"
        receiver = MqttCameraReceiver(
            cam_id=int(args.cam_id),
            broker=broker,
            port=int(args.mqtt_port),
            username=str(args.mqtt_username),
            password=str(args.mqtt_password),
            keepalive_s=int(args.mqtt_keepalive_s),
            connect_timeout_s=float(args.mqtt_connect_timeout_s),
            publish_timeout_s=float(args.mqtt_publish_timeout_s),
            min_jpeg_bytes=int(args.min_jpeg_bytes),
            max_image_bytes=int(args.max_image_bytes),
            require_jpeg_eoi=bool(args.require_jpeg_eoi),
            verbose=bool(args.verbose),
        )

        receiver.connect()
        if args.status:
            stage = "status"
            status = receiver.latest_status(args.mqtt_connect_timeout_s)
            filename = output_dir / f"latest_CAM{args.cam_id}_status.json"
            save_json(filename, {"received_utc": datetime.now(timezone.utc).isoformat(),
                                 "status": status})
            print(f"[STATUS] Saved to {filename}")
            return 0

        group = make_request_id("hdr", args.cam_id) if args.hdr else None
        folder = output_dir / group if group else output_dir
        if group:
            folder.mkdir(exist_ok=False)
        sources = []
        camera_mac = None
        for level in HDR_LEVELS if group else (None,):
            shot = {**settings, "ae": level, "balance": 0} if group else settings
            stage = "capture"
            result = acquire_photo(receiver, args, shot, group)
            if result is None:
                return 3
            stage = "save_original"
            filename = f"ae_{level:+d}.jpg" if group else f"CAM{args.cam_id}_{now_tag()}.jpg"
            path = folder / filename
            save_photo(path, result, args, shot, group)
            sources.append(path)
            if group:
                mac = result.metadata.get("mac")
                if not mac or (camera_mac and mac != camera_mac):
                    raise ValueError("HDR sources must all confirm the same camera MAC")
                camera_mac = mac
            elif args.write_latest:
                atomic_write(output_dir / f"latest_CAM{args.cam_id}.jpg", result.data)
        if group:
            stage = "hdr_fusion"
            fused = folder / "exposure_fused.png"
            fuse_saved_bracket(sources, fused, cv2, np)
            save_json(fused.with_suffix(".json"), {
                "method": "Mertens exposure fusion", "cam_id": args.cam_id,
                "mac": camera_mac, "label": args.label, "hdr_group": group,
                "ae_targets": list(HDR_LEVELS), "sources": [p.name for p in sources],
                "created_utc": datetime.now(timezone.utc).isoformat()})
            print(f"[OK] Saved {fused}", flush=True)
        return 0
    except KeyboardInterrupt:
        record_error(args, stage, "interrupted", settings=settings, group=group)
        return 130
    except Exception as exc:
        reason = short_exception(exc)
        record_error(args, stage, reason, settings=settings, group=group)
        print(f"[ERR] {stage}: {reason}", file=sys.stderr, flush=True)
        return 2
    finally:
        if receiver is not None:
            receiver.close()


if __name__ == "__main__":
    raise SystemExit(main())
