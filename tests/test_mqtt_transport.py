"""Exercise the real Paho client and CAN backend against a loopback MQTT peer."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import can
import pytest
from aioampio import AmpioBridge

from aioampio.mqtt import MqttBus, decode_frame, encode_frame, validate_mqtt_topic

CONFIG = {"devices": [{"can_id": 0x123, "model": 4, "name": "Test module"}]}


def connection_kwargs(data: dict[str, Any]) -> dict[str, Any]:
    """Supply the public standalone library transport arguments."""
    return {
        "interface": "ampio_mqtt",
        "channel": data.get("receive_topic", "hw/in"),
        "host": data["host"],
        "port": data["port"],
        "username": data.get("username", ""),
        "password": data.get("password", ""),
        "tls": data.get("mqtt_tls", False),
        "send_topic": data.get("send_topic", "hw/out"),
        "ignore_config": True,
    }


if TYPE_CHECKING:
    from collections.abc import AsyncIterator


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """Read MQTT's variable-length framing independently from the client."""
    kind = (await reader.readexactly(1))[0]
    length, multiplier = 0, 1
    while True:
        byte = (await reader.readexactly(1))[0]
        length += (byte & 127) * multiplier
        if not byte & 128:
            break
        multiplier *= 128
        assert multiplier <= 128**3
    assert length < 65536
    return kind, await reader.readexactly(length)


def packet(kind: int, payload: bytes) -> bytes:
    """Encode a small independent MQTT server packet."""
    header = bytearray((kind,))
    length = len(payload)
    while True:
        byte = length % 128
        length //= 128
        header.append(byte | 128 if length else byte)
        if not length:
            break
    return bytes(header) + payload


class Broker:
    """Minimal MQTT 3.1.1 peer with explicit ACL and disconnect behavior."""

    def __init__(self) -> None:
        """Record all wire traffic without real credentials or hardware."""
        self.port = 0
        self.auth_code = 0
        self.sub_code = 0
        self.ack_publish = True
        self.close_on_connect = False
        self.connections: list[bytes] = []
        self.subscriptions: list[str] = []
        self.publishes: asyncio.Queue[tuple[str, bytes, int]] = asyncio.Queue()
        self.writers: list[asyncio.StreamWriter] = []
        self.tasks: set[asyncio.Task] = set()

    async def accept(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Reply to real CONNECT, SUBSCRIBE, PUBLISH and keepalive packets."""
        self.writers.append(writer)
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            if self.close_on_connect:
                return
            kind, body = await read_packet(reader)
            assert kind == 0x10
            self.connections.append(body)
            writer.write(packet(0x20, bytes((0, self.auth_code))))
            if self.auth_code:
                return
            while True:
                kind, body = await read_packet(reader)
                if kind >> 4 == 8:
                    length = int.from_bytes(body[2:4], "big")
                    self.subscriptions.append(body[4 : 4 + length].decode())
                    writer.write(packet(0x90, body[:2] + bytes((self.sub_code,))))
                elif kind >> 4 == 3:
                    length = int.from_bytes(body[:2], "big")
                    topic = body[2 : 2 + length].decode()
                    mid = body[2 + length : 4 + length]
                    await self.publishes.put((topic, body[4 + length :], kind))
                    if self.ack_publish:
                        writer.write(packet(0x40, mid))
                elif kind == 0xC0:
                    writer.write(packet(0xD0, b""))
                elif kind == 0xE0:
                    return
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            self.tasks.discard(task)

    async def incoming(self, payload: bytes, *, retained: bool = False) -> None:
        """Publish an explicit test record to the subscribed receive stream."""
        topic = self.subscriptions[-1].encode()
        self.writers[-1].write(
            packet(
                0x31 if retained else 0x30,
                len(topic).to_bytes(2, "big") + topic + payload,
            )
        )
        await self.writers[-1].drain()


@pytest.fixture
async def broker() -> AsyncIterator[Broker]:
    """Bind only loopback and clean up every session and handler."""
    peer = Broker()
    server = await asyncio.start_server(peer.accept, "127.0.0.1", 0)
    peer.port = server.sockets[0].getsockname()[1]
    try:
        yield peer
    finally:
        server.close()
        await server.wait_closed()
        for writer in peer.writers:
            writer.close()
        if peer.tasks:
            await asyncio.wait_for(asyncio.gather(*peer.tasks), timeout=3)


async def open_bus(broker: Broker, **kwargs: Any) -> MqttBus:
    """Instantiate via python-can's factory, as aioampio does at runtime."""
    options = connection_kwargs(
        {
            "transport": "mqtt",
            "host": "127.0.0.1",
            "port": broker.port,
            "username": "test-user",
            "password": "synthetic-password",
            **kwargs,
        }
    )
    return await asyncio.to_thread(can.Bus, **options)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"zz",
        b"01",
        b"0500000123",
        b"03000123",
        b"0420000000",
        b"0D00000123000000000000000000",
    ],
)
def test_invalid_records(payload: bytes) -> None:
    """Reject malformed lengths, non-hex and out-of-range CAN IDs."""
    with pytest.raises(ValueError, match=r".+"):
        decode_frame(payload)


def test_native_codec() -> None:
    """Use independently documented wire examples with no Waveshare padding."""
    frame = decode_frame(b"0C00001ECCFE1B00000140054E")
    assert frame.arbitration_id == 0x1ECC
    assert frame.data == bytes.fromhex("FE1B00000140054E")
    assert (
        encode_frame(
            can.Message(arbitration_id=0x0F000000, data=b"\xef", is_extended_id=True)
        )
        == "02810F000000EF"
    )
    assert decode_frame(b"8100") is None


async def test_real_mqtt_receive_publish_and_shutdown(broker: Broker) -> None:
    """Authenticate, subscribe, filter stale records and acknowledge CAN writes."""
    bus = await open_bus(broker, receive_topic="test/in", send_topic="test/out")
    try:
        assert broker.subscriptions == ["test/in"]
        assert b"test-user" in broker.connections[0]
        assert b"synthetic-password" in broker.connections[0]
        assert broker.connections[0][7] & 2  # Clean session.
        assert broker.publishes.empty()  # Connecting never transmits commands.
        await broker.incoming(b"0600000123FEFF", retained=True)
        await broker.incoming(b"invalid")
        await broker.incoming(b"8100")
        await broker.incoming(b"0600000123FEFF")
        frame = await asyncio.to_thread(bus.recv, 1)
        assert frame.arbitration_id == 0x123
        assert frame.data == b"\xfe\xff"
        assert await asyncio.to_thread(bus.recv, 0.05) is None
        await asyncio.to_thread(
            bus.send,
            can.Message(arbitration_id=0x0F000000, data=b"\xef", is_extended_id=True),
            1,
        )
        topic, payload, kind = await broker.publishes.get()
        assert topic == "test/out"
        assert payload == b"02810F000000EF"
        assert kind == 0x32  # QoS 1, non-retained.
    finally:
        await asyncio.to_thread(bus.shutdown)
        await asyncio.to_thread(bus.shutdown)
    with pytest.raises(can.CanOperationError):
        bus.recv(0)


@pytest.mark.parametrize("rejection", ["auth", "subscription"])
async def test_rejected_handshake(broker: Broker, rejection: str) -> None:
    """Neither a rejected login nor denied subscription creates a connected bus."""
    if rejection == "auth":
        broker.auth_code = 5
    else:
        broker.sub_code = 128
    with pytest.raises(can.CanInitializationError):
        await open_bus(broker)
    assert broker.publishes.empty()


async def test_unacknowledged_write_ends_session(broker: Broker) -> None:
    """Report uncertain delivery and prevent subsequent writes on that session."""
    broker.ack_publish = False
    bus = await open_bus(broker)
    frame = can.Message(arbitration_id=0x123, data=b"\x01", is_extended_id=True)
    try:
        with pytest.raises(can.CanOperationError):
            await asyncio.to_thread(bus.send, frame, 0.05)
        assert (await broker.publishes.get())[1] == b"02810000012301"
        with pytest.raises(can.CanOperationError):
            await asyncio.to_thread(bus.send, frame, 0.05)
        assert broker.publishes.empty()
    finally:
        await asyncio.to_thread(bus.shutdown)


async def test_tls_rejects_plain_peer(broker: Broker) -> None:
    """TLS must perform a handshake rather than silently fall back to plaintext."""
    broker.close_on_connect = True
    with pytest.raises(OSError, match=r".+"):
        await open_bus(broker, mqtt_tls=True)
    assert broker.connections == []


async def test_aioampio_reconnects_with_fresh_session(broker: Broker) -> None:
    """Drive the real library, notifier, metrics and reconnect loop through MQTT."""
    api = AmpioBridge(
        CONFIG,
        **connection_kwargs(
            {
                "transport": "mqtt",
                "host": "127.0.0.1",
                "port": broker.port,
            }
        ),
    )
    await api.initialize()
    try:
        await api.start()
        assert await api.wait_connected(timeout=2)
        assert broker.publishes.empty()
        await broker.incoming(b"0600000123FEFF")
        async with asyncio.timeout(2):
            while not api.metrics.rx_total:  # noqa: ASYNC110 - Library has no RX event.
                await asyncio.sleep(0.01)
        await api.send(0x0F000000, b"\xef")
        assert (await broker.publishes.get())[1] == b"02810F000000EF"
        broker.writers[-1].close()
        await broker.writers[-1].wait_closed()
        async with asyncio.timeout(8):
            while len(broker.connections) < 2 or not api.connected:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        assert broker.connections[0] != broker.connections[1]  # New client ID.
        assert broker.publishes.empty()  # No replay from the failed session.
        assert api.metrics.reconnects >= 1
        await broker.incoming(b"0600000123FEFF")
        async with asyncio.timeout(2):
            while api.metrics.rx_total < 2:  # noqa: ASYNC110 - Observe public metrics.
                await asyncio.sleep(0.01)
    finally:
        await api.stop()


@pytest.mark.parametrize("topic", ["", "hw/+", "hw/#", "bad\0topic", "x" * 65536])
def test_invalid_topics(topic: str) -> None:
    """Reject invalid MQTT topics before connecting."""
    with pytest.raises(ValueError, match="Invalid MQTT topic"):
        validate_mqtt_topic(topic)


def test_valid_topic() -> None:
    """Preserve explicit topic names and supported prefixes verbatim."""
    assert validate_mqtt_topic("bridge/ampio/hw/in") == "bridge/ampio/hw/in"
