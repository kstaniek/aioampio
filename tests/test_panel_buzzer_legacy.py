"""Legacy buzzer profile: captured wire bytes, duration limits and lifecycle."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import ValidationError
import pytest

from aioampio import AmpioBridge
from aioampio.models.config import Config

CAPTURE = json.loads(
    (Path(__file__).parent / "fixtures/mdot15_legacy_buzzer.json").read_text()
)
BUZZER = "000021e1_buzzer"


def configuration():
    return {
        "devices": [
            {
                "can_id": 0x21E1,
                "model": 27,
                "protocol": 11,
                "name": "Panel Salon",
                "panel_buzzers": [{"id": "buzzer", "name": "Buzzer"}],
            }
        ]
    }


@pytest.fixture
async def panel():
    api = AmpioBridge(
        configuration(), interface="virtual", channel="legacy-buzzer-test"
    )
    api.send = AsyncMock()
    await api.initialize()
    try:
        yield api
    finally:
        await api.stop()


def payloads(panel):
    groups = []
    for call in panel.send.await_args_list:
        assert call.args == (0x0F000000,)
        wire = bytes(call.kwargs["data"])
        assert wire[:5] == bytes.fromhex("000021e116")
        if wire[5] == 0:
            groups.append([])
        groups[-1].append(wire)
    results = []
    for frames in groups:
        payload = b"".join(frame[6:] for frame in frames[1:])
        assert [f[5] for f in frames] == list(range(len(frames)))
        assert frames[0][6] == (len(payload) + 1) // 2
        assert frames[0][7] == sum(payload) & 255
        results.append(payload.hex())
    return results


async def test_profile_survives_configuration_and_startup_sends_nothing(panel):
    cfg = Config.model_validate(configuration())
    assert cfg.devices[0].protocol == 11
    assert panel.devices["000021e1"].protocol == 11
    assert "command_format" not in cfg.devices[0].panel_buzzers[0].model_dump()
    assert panel.panel_buzzers[BUZZER].is_on is None
    panel.send.assert_not_awaited()


async def test_actual_wire_bytes_match_user_confirmed_hardware_trial(panel):
    await panel.panel_buzzers.beep(
        BUZZER, tone=CAPTURE["tone"], seconds=CAPTURE["requested_seconds"]
    )
    await panel.panel_buzzers.stop(BUZZER)
    assert payloads(panel) == [CAPTURE["on_payload"], CAPTURE["silent_payload"]]
    assert [
        call.kwargs["data"].hex() for call in panel.send.await_args_list
    ] == CAPTURE["on_frames"] + CAPTURE["silent_frames"]
    assert panel.panel_buzzers[BUZZER].is_on is False
    assert not panel.panel_buzzers._timers


@pytest.mark.parametrize(
    "seconds,ticks",
    [(0.01, 1), (0.1, 1), (0.11, 2), (0.2, 2), (2, 20), (2.55, 26), (25.5, 255)],
)
async def test_legacy_time_quantization_is_finite_and_uses_100ms_ticks(
    panel, seconds, ticks
):
    await panel.panel_buzzers.beep(BUZZER, seconds=seconds)
    assert payloads(panel) == [f"090006{ticks:02x}"]
    assert not panel.panel_buzzers._playbacks


async def test_legacy_uses_native_capacity_instead_of_modern_renewal_limit(panel):
    await panel.panel_buzzers.beep(BUZZER, seconds=2.7)
    assert payloads(panel) == ["0900061b"]
    assert not panel.panel_buzzers._playbacks
    assert BUZZER in panel.panel_buzzers._timers


async def test_legacy_expiry_is_assumed_and_sends_no_automatic_stop(panel):
    await panel.panel_buzzers.beep(BUZZER, seconds=0.01)
    await asyncio.sleep(0.13)
    assert panel.panel_buzzers[BUZZER].is_on is False
    assert payloads(panel) == ["09000601"]


async def test_long_legacy_renewal_uses_correct_tone_timing_and_silent_replacement(
    panel, monkeypatch
):
    """Advance only this controller's scheduling clock, with no real 25 s wait."""

    class Clock:
        now = 0.0
        waits = []

        def time(self):
            return self.now

        async def sleep(self, delay):
            self.waits.append(delay)
            self.now += delay
            await asyncio.sleep(0)

    clock = Clock()
    import aioampio.controllers.panel_buzzers as module

    monkeypatch.setattr(
        module,
        "asyncio",
        SimpleNamespace(
            get_running_loop=lambda: clock,
            create_task=asyncio.create_task,
            current_task=asyncio.current_task,
            sleep=clock.sleep,
            CancelledError=asyncio.CancelledError,
            gather=asyncio.gather,
        ),
    )
    controller = panel.panel_buzzers
    controller._send_multiframe_command = AsyncMock()
    await controller.beep(BUZZER, tone=12, seconds=25.6)
    task = controller._playbacks[BUZZER]
    await task
    assert [
        call.args[1].hex()
        for call in controller._send_multiframe_command.await_args_list
    ] == ["09000cff", "09000cff", "09000001"]
    assert clock.waits == pytest.approx([24.96, 0.6])
    assert controller[BUZZER].is_on is False
    assert not controller._playbacks


async def test_stopping_and_disconnect_cancel_legacy_renewal_without_replay(panel):
    controller = panel.panel_buzzers
    await controller.beep(BUZZER, seconds=30)
    task = controller._playbacks[BUZZER]
    await controller.stop(BUZZER)
    assert task.cancelled()
    assert payloads(panel) == ["090006ff", "09000001"]
    await controller.beep(BUZZER, seconds=30)
    task = controller._playbacks[BUZZER]
    panel.send.reset_mock()
    await panel.stop()
    assert task.cancelled()
    assert controller[BUZZER].is_on is None
    panel.send.assert_not_awaited()


async def test_failure_does_not_leave_legacy_assumed_on_or_stale_timer(panel):
    controller = panel.panel_buzzers
    await controller.beep(BUZZER)
    timer = controller._timers[BUZZER]
    panel.send.side_effect = OSError("partial transfer")
    with pytest.raises(OSError):
        await controller.stop(BUZZER)
    assert timer.cancelled()
    assert controller[BUZZER].is_on is None


@pytest.mark.parametrize("value", [-1, 256, True, "11", 11.5])
def test_invalid_device_protocol_is_rejected_before_connection(value):
    cfg = configuration()
    cfg["devices"][0]["protocol"] = value
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)


def test_buzzer_format_is_not_a_user_configuration_option():
    cfg = configuration()
    cfg["devices"][0]["panel_buzzers"][0]["command_format"] = "legacy"
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)


@pytest.mark.parametrize(
    "model,protocol,expected",
    [
        (27, 0, "09000614"),
        (27, 11, "09000614"),
        (27, 21, "09000614"),
        (27, 22, "0c0703700106c8"),
        (27, 23, "0c0703700106c8"),
        (27, 255, "0c0703700106c8"),
        (27, None, "0c0703700106c8"),
        (8, 11, "0c0703700106c8"),
        (8, 22, "0c0703700106c8"),
    ],
)
async def test_format_selection_uses_model_and_protocol_boundary(
    model, protocol, expected
):
    cfg = configuration()
    cfg["devices"][0].update(model=model, protocol=protocol)
    api = AmpioBridge(cfg, interface="virtual", channel="buzzer-protocol-test")
    api.send = AsyncMock()
    await api.initialize()
    try:
        await api.panel_buzzers.beep(BUZZER, seconds=2)
        assert payloads(api) == [expected]
        api.send.reset_mock()
        await api.panel_buzzers.stop(BUZZER)
        assert payloads(api) == [
            "09000001" if expected.startswith("09") else "0c070370000600"
        ]
    finally:
        await api.stop()


async def test_missing_protocol_does_not_infer_old_format_from_pcb_or_firmware():
    cfg = configuration()
    cfg["devices"][0].pop("protocol")
    cfg["devices"][0].update(pcb=2, sw_version=10032)
    api = AmpioBridge(cfg, interface="virtual", channel="buzzer-unknown-protocol")
    api.send = AsyncMock()
    await api.initialize()
    try:
        assert api.devices["000021e1"].protocol is None
        await api.panel_buzzers.beep(BUZZER, seconds=2)
        assert payloads(api) == ["0c0703700106c8"]
    finally:
        await api.stop()
