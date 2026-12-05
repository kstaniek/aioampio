"""Recognize wired inputs through the same receive-only gesture controller."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import can
from pydantic import ValidationError
import pytest

from aioampio import AmpioBridge
from aioampio.controllers.events import EventType
from aioampio.models.config import Config
from test_touch_buttons import Clock


def configuration(model=3, state="binout.1"):
    return {
        "devices": [
            {
                "can_id": 0x196A,
                "model": model,
                "name": "Wired inputs",
                "touch_buttons": [{"id": "input1", "name": "Input", "states": [state]}],
            }
        ]
    }


@pytest.mark.parametrize("model", [3, 4, 5, 10, 12, 17, 22, 25, 26, 44])
@pytest.mark.parametrize("state", ["binout.1", "binout.24", "bin.1", "bin.144"])
def test_generic_input_bounds(model, state):
    assert Config.model_validate(configuration(model, state)).devices[0].touch_buttons


@pytest.mark.parametrize(
    "state", ["binout.0", "binout.25", "bin.0", "bin.145", "flag.1", "aout.1", "bout.1"]
)
def test_reject_outputs_flags_and_invalid_input_banks(state):
    with pytest.raises(ValidationError):
        Config.model_validate(configuration(state=state))


def test_duplicate_physical_input_and_panel_limit_remain_rejected():
    cfg = configuration()
    cfg["devices"][0]["touch_buttons"].append(
        {"id": "other", "name": "Other", "states": ["binout.01"]}
    )
    with pytest.raises(ValidationError, match="Duplicate"):
        Config.model_validate(cfg)
    with pytest.raises(ValidationError):
        Config.model_validate(configuration(model=8, state="binout.5"))
    with pytest.raises(ValidationError):
        Config.model_validate(configuration(model=8, state="bin.1"))


@pytest.mark.parametrize(("state", "frame_type"), [("binout.1", 0x0F), ("bin.1", 0x1B)])
async def test_mrol_events_from_real_frames_do_not_send_commands(
    state, frame_type, monkeypatch
):
    api = AmpioBridge(
        configuration(state=state), interface="virtual", channel="wired-input-test"
    )
    api.send = AsyncMock()
    clock = Clock()
    monkeypatch.setattr(
        "aioampio.controllers.touch_buttons.asyncio",
        SimpleNamespace(get_running_loop=lambda: clock),
    )
    events = []
    api.touch_buttons.subscribe(
        lambda _, r: events.append(r.event_type), event_filter=EventType.BUTTON_EVENT
    )

    async def report(mask):
        await api._frame_processor.process(
            can.Message(
                arbitration_id=0x196A,
                is_extended_id=True,
                data=bytes([0xFE, frame_type]) + mask.to_bytes(6, "little"),
            )
        )

    try:
        await api.initialize()
        await report(0)
        assert events == []
        await report(1)
        await report(0)
        assert events == ["press", "release"]
        events.clear()
        clock.advance(0.5)
        await report(1)
        clock.advance(0.81)
        await report(0)
        assert events == ["press", "long_press", "release"]
        events.clear()
        clock.advance(0.5)
        for _ in range(2):
            await report(1)
            clock.advance(0.05)
            await report(0)
        assert events == ["press", "release", "press", "release", "double_press"]
        api.send.assert_not_awaited()
    finally:
        await api.stop()
