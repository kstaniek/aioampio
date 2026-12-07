"""Independent virtual-device vectors and addressed-command boundaries."""

from unittest.mock import AsyncMock, Mock

import can
import pytest

from aioampio import AmpioBridge
from aioampio.virtual_devices import (
    VirtualDevice,
    encode_virtual_binary,
    encode_virtual_temperatures,
)

ADDRESS = 0x11001000


@pytest.fixture
async def virtual_bridge():
    api = AmpioBridge(
        {"devices": [{"can_id": 0x123, "model": 4, "name": "Real"}]},
        interface="virtual",
        channel="virtual-device-test",
    )
    await api.initialize()
    api.send = AsyncMock()
    api._bus = Mock()
    try:
        yield api
    finally:
        api.virtual_devices.configure([])
        api._bus = None
        await api.stop()


def frame(payload, source=1, destination=ADDRESS, **kwargs):
    return can.Message(
        arbitration_id=source,
        is_extended_id=True,
        data=destination.to_bytes(4, "big") + bytes.fromhex(payload),
        **kwargs,
    )


def test_native_temperature_vectors_for_lcd_and_negative_values():
    assert encode_virtual_temperatures([22.6]) == (bytes.fromhex("fe06ca04"),)
    assert encode_virtual_temperatures([-12.3, 0, 100, 21.5]) == (
        bytes.fromhex("fe066d03e803d007"),
        bytes.fromhex("fe07bf04"),
    )
    assert encode_virtual_temperatures([22.65]) == (bytes.fromhex("fe06cb04"),)


@pytest.mark.parametrize(
    "values",
    [[], [0] * 7, [True], ["22"], [float("nan")], [float("inf")], [-100], [6453.6]],
)
def test_invalid_temperature_snapshots_are_rejected(values):
    with pytest.raises(ValueError):
        encode_virtual_temperatures(values)


def test_binary_vectors_keep_input_and_output_halves_separate():
    assert encode_virtual_binary([True, False, True], [False, True]) == bytes.fromhex(
        "fe0f050000020000"
    )
    assert encode_virtual_binary([False] * 23 + [True], [True] * 24) == bytes.fromhex(
        "fe0f000080ffffff"
    )
    with pytest.raises(ValueError):
        encode_virtual_binary([1], [])
    with pytest.raises(ValueError):
        encode_virtual_binary([], [True] * 25)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"can_id": 0x123},
        {"can_id": True},
        {"can_id": ADDRESS, "outputs": -1},
        {"can_id": ADDRESS, "outputs": 25},
        {"can_id": ADDRESS, "temperatures": 7},
        {"can_id": ADDRESS, "outputs": 1, "writable_outputs": (2,)},
        {"can_id": ADDRESS, "outputs": 1, "writable_outputs": (True,)},
        {"can_id": ADDRESS, "outputs": 1, "writable_outputs": (1, 1)},
    ],
)
def test_virtual_capabilities_are_strictly_bounded(kwargs):
    with pytest.raises(ValueError):
        VirtualDevice(**kwargs)


async def test_configuration_sends_nothing_and_duplicate_replacement_is_atomic(
    virtual_bridge,
):
    api = virtual_bridge
    device = VirtualDevice(
        ADDRESS, inputs=1, outputs=2, temperatures=1, writable_outputs=(2,)
    )
    api.virtual_devices.configure([device])
    api.send.assert_not_awaited()
    with pytest.raises(ValueError):
        api.virtual_devices.configure([device, device])
    await api.virtual_devices.publish_binary(ADDRESS, [True], [False, True])
    api.send.assert_awaited_once_with(ADDRESS, bytes.fromhex("fe0f010000020000"))


async def test_temperature_validation_is_atomic_before_sending(virtual_bridge):
    api = virtual_bridge
    api.virtual_devices.configure([VirtualDevice(ADDRESS, temperatures=4)])
    with pytest.raises(ValueError):
        await api.virtual_devices.publish_temperatures(
            ADDRESS, [22.6, 0, 1, float("nan")]
        )
    api.send.assert_not_awaited()
    await api.virtual_devices.publish_temperatures(ADDRESS, [22.6, 0, 1, 21.5])
    assert [call.args for call in api.send.await_args_list] == [
        (ADDRESS, bytes.fromhex("fe06ca04e803f203")),
        (ADDRESS, bytes.fromhex("fe07bf04")),
    ]


async def test_listener_widens_filters_only_for_writable_devices(virtual_bridge):
    api = virtual_bridge
    api.virtual_devices.configure([VirtualDevice(ADDRESS, outputs=1)])
    callback = Mock()
    unsubscribe = api.virtual_devices.subscribe(callback)
    assert not api.virtual_devices.listening
    api.virtual_devices.configure(
        [VirtualDevice(ADDRESS, outputs=1, writable_outputs=(1,))]
    )
    assert api.virtual_devices.listening
    api._bus.set_filters.assert_called_with(None)
    unsubscribe()
    unsubscribe()
    api._bus.set_filters.assert_called_with(
        [{"can_id": 0x123, "can_mask": 0x1FFFFFFF, "extended": True}]
    )


@pytest.mark.parametrize(
    "payload,channel,action",
    [
        ("30f90100", 1, "on"),
        ("30f90001", 2, "off"),
        ("30f90200", 1, "toggle"),
        ("15ff01", 2, "on"),
        ("15000000", 1, "off"),
        ("14ff0300", None, "on"),
    ],
)
async def test_direct_and_original_designer_requests(
    virtual_bridge, payload, channel, action
):
    api = virtual_bridge
    api.virtual_devices.configure(
        [VirtualDevice(ADDRESS, outputs=2, writable_outputs=(1, 2))]
    )
    callback = Mock()
    api.virtual_devices.subscribe(callback)
    await api._on_frame(frame(payload))
    requests = [c.args[0] for c in callback.call_args_list]
    assert [(r.can_id, r.channel, r.action, r.source_can_id) for r in requests] == [
        (ADDRESS, n, action, 1) for n in ((1, 2) if channel is None else (channel,))
    ]
    api.send.assert_not_awaited()  # A request never invents state feedback.


async def test_f22_requests_need_complete_ordered_valid_checksum(virtual_bridge):
    api = virtual_bridge
    api.virtual_devices.configure(
        [VirtualDevice(ADDRESS, outputs=1, writable_outputs=(1,))]
    )
    callback = Mock()
    api.virtual_devices.subscribe(callback)
    # Original monitor payload 30 F9 01 00, additive checksum 2A.
    for data in ("1600022a", "160130f9"):
        await api._on_frame(frame(data))
    callback.assert_not_called()
    await api._on_frame(frame("16020100"))
    assert callback.call_count == 1
    callback.reset_mock()
    for data in ("1600022b", "160130f9", "16020100"):
        await api._on_frame(frame(data))
    callback.assert_not_called()


async def test_fragment_sources_order_timeout_and_connection_reset(
    virtual_bridge, monkeypatch
):
    import aioampio.virtual_devices as module

    now = [0.0]
    monkeypatch.setattr(module, "monotonic", lambda: now[0])
    api = virtual_bridge
    api.virtual_devices.configure(
        [VirtualDevice(ADDRESS, outputs=1, writable_outputs=(1,))]
    )
    callback = Mock()
    api.virtual_devices.subscribe(callback)
    for data, source in [("1600022a", 1), ("160130f9", 2), ("16020100", 1)]:
        await api._on_frame(frame(data, source))
    callback.assert_not_called()
    for data in ("1600022a", "160130f9"):
        await api._on_frame(frame(data))
    now[0] = 3
    await api._on_frame(frame("16020100"))
    callback.assert_not_called()
    for data in ("1600022a", "160130f9"):
        await api._on_frame(frame(data))
    api.virtual_devices.reset()
    await api._on_frame(frame("16020100"))
    callback.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    ["30f90100", "14ff0300", "15ff00", "30f90300", "15c800", "1600022a", "fe0f0000"],
)
async def test_read_only_unmapped_and_invalid_requests_never_write(
    virtual_bridge, payload
):
    api = virtual_bridge
    api.virtual_devices.configure(
        [VirtualDevice(ADDRESS, outputs=2, writable_outputs=(2,))]
    )
    callback = Mock()
    api.virtual_devices.subscribe(callback)
    await api._on_frame(frame(payload))
    callback.assert_not_called()
    api.send.assert_not_awaited()


async def test_command_listener_does_not_cache_unrelated_module_states(virtual_bridge):
    api = virtual_bridge
    api.virtual_devices.configure(
        [VirtualDevice(ADDRESS, outputs=1, writable_outputs=(1,))]
    )
    api.virtual_devices.subscribe(Mock())
    await api._on_frame(
        can.Message(
            arbitration_id=0x456, is_extended_id=True, data=bytes.fromhex("fe06ca04")
        )
    )
    assert api.state_store.get("00000456.temperature.1") is None
