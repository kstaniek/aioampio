"""Native CAN events are occurrences, never cached/deduplicated states."""

import asyncio
from unittest.mock import AsyncMock, Mock

import can
import pytest
from aioampio import AmpioBridge, encode_native_event
from aioampio.codec.ampio import AmpioCodec
from aioampio.codec.base import CANFrame


@pytest.mark.parametrize(
    ("number", "value", "expected"),
    [
        (0, None, "fe2b0000"),
        (34, None, "fe2b2200"),
        (65535, None, "fe2bffff"),
        (256, 0, "fe2b000100"),
        (65535, 255, "fe2bffffff"),
    ],
)
def test_encoding(number, value, expected):
    assert encode_native_event(number, value).hex() == expected


@pytest.mark.parametrize(
    ("number", "value"),
    [
        (-1, None),
        (65536, None),
        (True, None),
        (1.0, None),
        ("1", None),
        (1, -1),
        (1, 256),
        (1, False),
        (1, 1.0),
        (1, "1"),
    ],
)
def test_invalid_encoding(number, value):
    with pytest.raises(ValueError):
        encode_native_event(number, value)


@pytest.mark.parametrize(
    ("payload", "number", "value"),
    [
        ("fe2b2200", 34, None),
        ("fe2bffff00", 65535, 0),
        ("fe8b0001ff", 256, 255),
        ("fe2b010002000000", 1, 2),
    ],
)
def test_decode(payload, number, value):
    messages = AmpioCodec().decode(CANFrame(0x456, memoryview(bytes.fromhex(payload))))
    assert len(messages) == 1
    message = messages[0]
    assert message.topic == "00000456.native_event"
    assert message.payload["number"] == number
    assert message.payload["value"] == value
    assert message.raw.can_id == 0x456


@pytest.mark.parametrize(
    "payload", ["fe2b", "fe2b01", "fe8b0100", "fe2b01000000000000"]
)
def test_malformed_events_are_ignored(payload):
    assert not AmpioCodec().decode(CANFrame(0x456, memoryview(bytes.fromhex(payload))))


async def test_repeated_events_bypass_cache_and_isolate_subscribers():
    bridge = AmpioBridge({}, interface="virtual", channel="native-events")
    await bridge.initialize()
    received = []
    broken = Mock(side_effect=RuntimeError("consumer failed"))
    remove_broken = bridge.native_events.subscribe(broken)
    remove = bridge.native_events.subscribe(received.append)
    for _ in range(2):
        await bridge._on_frame(
            can.Message(
                arbitration_id=0x456,
                data=bytes.fromhex("fe2b2200"),
                is_extended_id=True,
            )
        )
    assert [event.sequence for event in received] == [1, 2]
    assert [event.number for event in received] == [34, 34]
    assert all(event.protocol == "classic" for event in received)
    assert bridge.state_store.get("00000456.native_event") is None
    remove_broken()
    remove()
    remove()
    bridge.native_events.subscribe(received.append)
    assert len(received) == 2  # No replay on resubscription.


async def test_send_uses_transport_without_optimistic_receipt():
    bridge = AmpioBridge({}, interface="virtual", channel="native-events")
    bridge.send = AsyncMock()
    received = Mock()
    bridge.native_events.subscribe(received)
    await bridge.native_events.send(34)
    await bridge.native_events.send(34, 0, source_can_id=0x123)
    assert bridge.send.call_args_list[0].args == (0x0F000000, bytes.fromhex("fe2b2200"))
    assert bridge.send.call_args_list[1].args == (0x123, bytes.fromhex("fe2b220000"))
    received.assert_not_called()
    bridge.send.side_effect = OSError("offline")
    with pytest.raises(OSError):
        await bridge.native_events.send(34, 255)
    assert bridge.send.call_count == 3
    with pytest.raises(ValueError):
        await bridge.native_events.send(34, source_can_id=0x20000000)
    assert bridge.send.call_count == 3


async def test_listening_opens_filters_and_restores_whitelist():
    bridge = AmpioBridge({}, interface="virtual", channel="native-events")
    await bridge.initialize()
    bridge._whitelist = {0x123}
    bridge._bus = Mock()
    received = Mock()
    first = bridge.native_events.subscribe(received)
    second = bridge.native_events.subscribe(received)
    bridge._bus.set_filters.assert_called_once_with(None)
    # Events from an unconfigured sender pass; its ordinary states do not.
    await bridge._on_frame(
        can.Message(
            arbitration_id=0x456, data=bytes.fromhex("fe2b2200"), is_extended_id=True
        )
    )
    received.assert_called()
    bridge.state_store.apply_message = AsyncMock()
    await bridge._on_frame(
        can.Message(
            arbitration_id=0x456, data=bytes.fromhex("fe0001"), is_extended_id=True
        )
    )
    bridge.state_store.apply_message.assert_not_called()
    first()
    assert bridge._bus.set_filters.call_count == 1
    second()
    bridge._bus.set_filters.assert_called_with(
        [{"can_id": 0x123, "can_mask": 0x1FFFFFFF, "extended": True}]
    )


async def test_virtual_transport_roundtrip():
    channel = "native-loopback"
    bridge = AmpioBridge({}, interface="virtual", channel=channel)
    await bridge.initialize()
    peer = can.Bus(interface="virtual", channel=channel)
    occurrences = []
    notified = asyncio.Event()

    def received(event):
        occurrences.append(event)
        notified.set()

    remove = bridge.native_events.subscribe(received)
    try:
        await bridge.start()
        assert await bridge.wait_connected(timeout=2)
        await bridge.native_events.send(290, 255)
        sent = await asyncio.to_thread(peer.recv, 1)
        assert sent.arbitration_id == 0x0F000000
        assert bytes(sent.data) == bytes.fromhex("fe2b2201ff")
        assert not occurrences  # TX is not a received event.
        for _ in range(2):
            peer.send(
                can.Message(arbitration_id=0x456, data=sent.data, is_extended_id=True)
            )
        await asyncio.wait_for(notified.wait(), 2)
        for _ in range(50):
            if len(occurrences) == 2:
                break
            await asyncio.sleep(0.01)
        assert len(occurrences) == 2
        assert [event.value for event in occurrences] == [255, 255]
    finally:
        remove()
        await bridge.stop()
        peer.shutdown()
