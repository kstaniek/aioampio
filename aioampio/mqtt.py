"""Ampio native MQTT hardware bridge exposed as a python-can backend.

RX: ASCII hex [length, CAN ID:be32, data], length = 4 + DLC.
TX: ASCII hex [02, 80 | DLC, CAN ID:be32, data].
All network operations run in the python-can/aioampio worker threads.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Any
from uuid import uuid4

import can
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from paho.mqtt.properties import Properties
from paho.mqtt.reasoncodes import ReasonCode

DEFAULT_MQTT_PORT = 1883
DEFAULT_RECEIVE_TOPIC = "hw/in"
DEFAULT_SEND_TOPIC = "hw/out"
MAX_TOPIC_BYTES = 65535

CONNECT_TIMEOUT = 5
QUEUE_SIZE = 1000
CAN_ID_BYTES = 4
MAX_CAN_BYTES = 8
MAX_CAN_ID = 0x1FFFFFFF
MIN_HEX_BYTES = 2
MAX_HEX_BYTES = 258


def validate_mqtt_topic(value: str) -> str:
    """Require one explicit MQTT topic, without wildcards or null characters."""
    if (
        not value
        or len(value.encode("utf-8")) > MAX_TOPIC_BYTES
        or any(char in value for char in ("+", "#", "\0"))
    ):
        msg = "Invalid MQTT topic"
        raise ValueError(msg)
    return value


def decode_frame(payload: bytes) -> can.Message | None:
    """Decode a native hardware record, ignoring non-CAN hardware messages."""
    if not MIN_HEX_BYTES <= len(payload) <= MAX_HEX_BYTES:
        msg = "Invalid hardware record length"
        raise ValueError(msg)
    record = bytes.fromhex(payload.decode("ascii"))
    if not record or len(record) != (record[0] & 0x7F) + 1:
        msg = "Invalid hardware record length"
        raise ValueError(msg)
    if record[0] & 0x80:
        return None
    if not CAN_ID_BYTES <= record[0] <= CAN_ID_BYTES + MAX_CAN_BYTES:
        msg = "Invalid CAN record length"
        raise ValueError(msg)
    return can.Message(
        timestamp=time.time(),
        arbitration_id=int.from_bytes(record[1:5], "big"),
        data=record[5:],
        is_extended_id=True,
        check=True,
    )


def encode_frame(message: can.Message) -> str:
    """Preserve aioampio's physical addressing and fragmentation on transmit."""
    if any(
        (
            not message.is_extended_id,
            message.is_fd,
            message.is_remote_frame,
            message.is_error_frame,
            not 0 <= message.arbitration_id <= MAX_CAN_ID,
            len(message.data) > MAX_CAN_BYTES,
            message.dlc != len(message.data),
        )
    ):
        msg = "Expected a classical extended CAN data frame"
        raise can.CanOperationError(msg)
    return (
        (
            bytes((2, 0x80 | len(message.data)))
            + message.arbitration_id.to_bytes(4, "big")
            + message.data
        )
        .hex()
        .upper()
    )


class MqttBus(can.BusABC):
    """Connect only after CONNACK and a successful raw-topic SUBACK.

    aioampio owns reconnection. Each session has a fresh clean MQTT client so
    commands from a failed session cannot be queued for later replay.
    """

    def __init__(  # noqa: PLR0913 - python-can backend connection options.
        self,
        channel: str = DEFAULT_RECEIVE_TOPIC,
        *,
        host: str,
        port: int = DEFAULT_MQTT_PORT,
        username: str = "",
        password: str = "",
        tls: bool = False,
        send_topic: str = DEFAULT_SEND_TOPIC,
        **kwargs: Any,
    ) -> None:
        """Open a bounded receive stream without publishing any commands."""
        validate_mqtt_topic(channel)
        validate_mqtt_topic(send_topic)
        if channel == send_topic:
            msg = "Receive and send topics must differ"
            raise ValueError(msg)
        super().__init__(channel=channel, **kwargs)
        self.channel_info = f"Ampio MQTT {host}:{port} / {channel}"
        self._receive_topic = channel
        self._send_topic = send_topic
        self._queue: queue.Queue[can.Message] = queue.Queue(QUEUE_SIZE)
        self._ready = threading.Event()
        self._failed = threading.Event()
        self._client = mqtt.Client(
            CallbackAPIVersion.VERSION2,
            client_id=f"ha-ampio-{uuid4().hex}",
            clean_session=True,
            reconnect_on_failure=False,
        )
        self._client.connect_timeout = CONNECT_TIMEOUT
        self._client.max_queued_messages_set(1)
        self._client.on_connect = self._on_connect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        try:
            if username:
                self._client.username_pw_set(username, password)
            if tls:
                self._client.tls_set()  # System trust store and hostname verification.
            self._client.connect(host, port, keepalive=15)
            self._client.loop_start()
            if not self._ready.wait(CONNECT_TIMEOUT) or self._failed.is_set():
                msg = "MQTT connection or raw receive subscription failed"
                raise can.CanInitializationError(msg)  # noqa: TRY301
        except BaseException:
            self.shutdown()
            raise

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: mqtt.ConnectFlags,
        reason: ReasonCode,
        properties: Properties | None,
    ) -> None:
        """Subscribe to hardware traffic after the broker accepts the login."""
        if reason.is_failure:
            self._fail()
            return
        result, _mid = client.subscribe(self._receive_topic, qos=0)
        if result != mqtt.MQTT_ERR_SUCCESS:
            self._fail()

    def _on_subscribe(
        self,
        client: mqtt.Client,
        userdata: Any,
        mid: int,
        reasons: list[ReasonCode],
        properties: Properties | None,
    ) -> None:
        """Require the broker to grant the raw receive subscription."""
        if len(reasons) != 1 or any(reason.is_failure for reason in reasons):
            self._fail()
            return
        self._ready.set()

    def _fail(self) -> None:
        """Wake startup and let aioampio replace the failed session."""
        self._failed.set()
        self._ready.set()

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: mqtt.DisconnectFlags,
        reason: ReasonCode,
        properties: Properties | None,
    ) -> None:
        """Propagate a closed broker connection to the CAN receive loop."""
        self._fail()

    def _on_message(
        self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage
    ) -> None:
        """Ignore retained or malformed records and queue live CAN frames."""
        if message.retain or message.topic != self._receive_topic:
            return
        try:
            frame = decode_frame(message.payload)
        except (ValueError, UnicodeError):
            return
        if frame is not None:
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                # End the session rather than silently hide a lost touch edge.
                self._fail()

    def _recv_internal(self, timeout: float | None) -> tuple[can.Message | None, bool]:
        """Provide bounded reads and expose failures to python-can Notifier."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._is_shutdown and not self._failed.is_set():
            remaining = None if deadline is None else deadline - time.monotonic()
            try:
                return self._queue.get(
                    timeout=min(0.1, max(0, remaining))
                    if remaining is not None
                    else 0.1
                ), False
            except queue.Empty:
                if remaining is not None and remaining <= 0:
                    return None, False
        msg = "MQTT hardware connection closed"
        raise can.CanOperationError(msg)

    def send(self, msg: can.Message, timeout: float | None = None) -> None:
        """Wait for broker receipt; never retain commands or replay a session."""
        if (
            self._is_shutdown
            or self._failed.is_set()
            or not self._client.is_connected()
        ):
            error = "MQTT hardware connection closed"
            raise can.CanOperationError(error)
        payload = encode_frame(msg)
        try:
            info = self._client.publish(self._send_topic, payload, qos=1, retain=False)
            info.wait_for_publish(
                timeout=CONNECT_TIMEOUT if timeout is None else timeout
            )
            if info.rc != mqtt.MQTT_ERR_SUCCESS or not info.is_published():
                error = "MQTT publish was not acknowledged"
                raise can.CanOperationError(error)  # noqa: TRY301
        except (RuntimeError, ValueError) as err:
            self._fail()
            error = "MQTT publish failed"
            raise can.CanOperationError(error) from err
        except can.CanOperationError:
            self._fail()
            raise

    def shutdown(self) -> None:
        """Stop the network thread and discard this session's pending messages."""
        if self._is_shutdown:
            return
        super().shutdown()
        self._fail()
        self._client.disconnect()
        self._client.loop_stop()
