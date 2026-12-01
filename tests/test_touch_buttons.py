"""Exercise panel input decoding, gesture timing, and session boundaries."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import can
from pydantic import ValidationError
import pytest

from aioampio import AmpioBridge
from aioampio.controllers.events import EventType
from aioampio.models.config import Config, TOUCH_PANEL_INPUT_COUNTS
from aioampio.models.touch_button import TouchButton, TouchButtonEvent

BUTTON = "00001f3e_button1"


def configuration() -> dict:
    return {
        "devices": [
            {
                "can_id": 0x1F3E,
                "model": 8,
                "name": "Touch panel",
                "touch_buttons": [
                    {"id": "button1", "name": "Button 1", "states": "binout.1"},
                    {"id": "button4", "name": "Button 4", "states": ["binout.4"]},
                ],
                "binary_sensors": [
                    {"id": "input1", "name": "Input 1", "states": "binout.1"},
                ],
            }
        ],
    }


@pytest.fixture
async def panel():
    bridge = AmpioBridge(configuration(), interface="virtual", channel="touch-test")
    await bridge.initialize()
    bridge.send = AsyncMock()
    try:
        yield bridge
    finally:
        await bridge.stop()
        bridge.send.assert_not_awaited()


async def report(bridge: AmpioBridge, mask: int) -> None:
    """Feed the existing codec a complete raw FE/0F broadcast."""
    await bridge._frame_processor.process(
        can.Message(
            arbitration_id=0x1F3E,
            is_extended_id=True,
            data=b"\xfe\x0f" + mask.to_bytes(6, "little"),
        )
    )


class Clock:
    """Drive only the recognizer's clock without changing pytest's event loop."""

    def __init__(self) -> None:
        self.now = 10.0
        self.handles: list[asyncio.TimerHandle] = []

    def time(self) -> float:
        return self.now

    def call_later(self, delay, callback, *args):
        handle = asyncio.TimerHandle(
            self.now + delay, callback, args, asyncio.get_running_loop()
        )
        self.handles.append(handle)
        return handle

    def advance(self, seconds: float) -> None:
        self.now += seconds
        for handle in list(self.handles):
            if handle.when() <= self.now:
                self.handles.remove(handle)
                if not handle.cancelled():
                    handle._run()


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(
        "aioampio.controllers.touch_buttons.asyncio",
        SimpleNamespace(get_running_loop=lambda: clock),
    )
    return clock


def events(bridge: AmpioBridge, item_id: str | None = BUTTON) -> list[TouchButton]:
    received: list[TouchButton] = []
    bridge.touch_buttons.subscribe(
        lambda _, resource: received.append(resource),
        id_filter=item_id,
        event_filter=EventType.BUTTON_EVENT,
    )
    return received


async def tap(bridge: AmpioBridge, clock: Clock) -> None:
    await report(bridge, 1)
    clock.advance(0.05)
    await report(bridge, 0)


async def test_press_release_and_duplicate_broadcasts(panel, clock) -> None:
    received = events(panel)
    button = panel.touch_buttons[BUTTON]
    assert button.pressed is None
    assert panel.touch_buttons.get_device(BUTTON).model.value == 8
    await report(panel, 0)
    assert received == []
    await report(panel, 1)
    await report(panel, 1)
    await report(panel, 0)
    await report(panel, 0)
    assert [r.event_type for r in received] == ["press", "release"]
    assert [r.event_sequence for r in received] == [1, 2]
    assert [r.pressed for r in received] == [True, False]
    assert panel.binary_sensors["00001f3e_input1"].state is False
    clock.advance(2)
    assert len(received) == 2


async def test_first_held_report_does_not_invent_gestures(panel, clock) -> None:
    received = events(panel)
    await report(panel, 1)
    clock.advance(2)
    await report(panel, 0)
    assert received == []
    await tap(panel, clock)
    assert [r.event_type for r in received] == ["press", "release"]


async def test_long_press_fires_once_while_held(panel, clock) -> None:
    received = events(panel)
    await report(panel, 0)
    await report(panel, 1)
    clock.advance(0.79)
    assert len(received) == 1
    clock.advance(0.02)
    assert received[-1].event_type == "long_press"
    assert received[-1].pressed is True
    clock.advance(2)
    await report(panel, 0)
    await tap(panel, clock)
    assert [r.event_type for r in received] == [
        "press",
        "long_press",
        "release",
        "press",
        "release",
    ]


async def test_delayed_timer_still_recognizes_hold_on_release(panel, clock) -> None:
    received = events(panel)
    await report(panel, 0)
    await report(panel, 1)
    clock.now += 1
    await report(panel, 0)
    assert [r.event_type for r in received] == ["press", "long_press", "release"]
    clock.advance(1)
    assert len(received) == 3


async def test_double_press_pairs_completed_short_taps(panel, clock) -> None:
    received = events(panel)
    await report(panel, 0)
    await tap(panel, clock)
    clock.advance(0.15)
    await tap(panel, clock)
    await tap(panel, clock)
    assert [r.event_type for r in received] == [
        "press",
        "release",
        "press",
        "release",
        "double_press",
        "press",
        "release",
    ]
    assert [r.event_sequence for r in received] == list(range(1, 8))


async def test_expired_double_window_and_long_second_press(panel, clock) -> None:
    received = events(panel)
    await report(panel, 0)
    await tap(panel, clock)
    clock.advance(0.5)
    await tap(panel, clock)
    await report(panel, 1)
    clock.advance(1)
    await report(panel, 0)
    assert "double_press" not in [r.event_type for r in received]


async def test_buttons_have_independent_timers_and_double_windows(panel, clock) -> None:
    received = events(panel, None)
    await report(panel, 0)
    await report(panel, 1 | (1 << 3))
    clock.advance(0.1)
    await report(panel, 1)
    clock.advance(0.8)
    await report(panel, 0)
    assert [(r.id, r.event_type) for r in received] == [
        (BUTTON, "press"),
        ("00001f3e_button4", "press"),
        ("00001f3e_button4", "release"),
        (BUTTON, "long_press"),
        (BUTTON, "release"),
    ]


async def test_reset_cancels_holds_and_replays_unchanged_baseline(panel, clock) -> None:
    received = events(panel)
    await report(panel, 0)
    await report(panel, 1)
    await panel.touch_buttons.reset()
    clock.advance(2)
    await report(panel, 0)  # Ignore notifications while disconnected.
    assert [r.event_type for r in received] == ["press"]
    await panel.touch_buttons.resume()
    await report(panel, 0)  # Same state must still establish a fresh baseline.
    assert panel.touch_buttons[BUTTON].pressed is False
    await tap(panel, clock)
    assert [r.event_type for r in received] == ["press", "press", "release"]


async def test_stop_and_delete_cancel_timers(panel, clock) -> None:
    received = events(panel)
    await report(panel, 0)
    await report(panel, 1)
    await panel.touch_buttons._handle_event(EventType.RESOURCE_DELETED, {"id": BUTTON})
    clock.advance(1)
    assert len(received) == 1
    await report(panel, 1 << 3)
    await panel.stop()
    clock.advance(2)
    assert panel.touch_buttons["00001f3e_button4"].pressed is None


async def test_async_subscribers_receive_distinct_event_snapshots(panel, clock) -> None:
    received = []

    async def callback(_, resource):
        await asyncio.sleep(0)
        received.append(resource)

    panel.touch_buttons.subscribe(
        callback, id_filter=BUTTON, event_filter=EventType.BUTTON_EVENT
    )
    await report(panel, 0)
    await tap(panel, clock)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert [r.event_type for r in received] == ["press", "release"]
    assert [r.pressed for r in received] == [True, False]


async def test_real_event_loop_hold_timer(panel) -> None:
    panel.touch_buttons[BUTTON].long_press_ms = 10
    received = events(panel)
    await report(panel, 0)
    await report(panel, 1)
    await asyncio.sleep(0.05)
    await report(panel, 0)
    assert [r.event_type for r in received] == ["press", "long_press", "release"]


@pytest.mark.parametrize(("model", "count"), TOUCH_PANEL_INPUT_COUNTS.items())
async def test_model_input_boundaries(model, count) -> None:
    cfg = configuration()
    cfg["devices"][0]["model"] = model.value
    cfg["devices"][0]["touch_buttons"][1]["states"] = [f"binout.{count}"]
    bridge = AmpioBridge(cfg, interface="virtual", channel="model-test")
    try:
        await bridge.initialize()
        received = events(bridge, None)
        await report(bridge, 0)
        await report(bridge, 1 << (count - 1))
        assert [(r.id, r.event_type) for r in received] == [
            ("00001f3e_button4", "press")
        ]
    finally:
        await bridge.stop()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("states", []),
        ("states", ["binout.1", "binout.2"]),
        ("states", "aout.1"),
        ("states", "binout.0"),
        ("states", "binout.5"),
        ("id", " "),
        ("id", ""),
        ("long_press_ms", 0),
        ("long_press_ms", True),
        ("long_press_ms", 1.5),
        ("double_press_ms", -1),
        ("double_press_ms", 5001),
    ],
)
def test_invalid_button_configuration(field, value) -> None:
    cfg = configuration()
    cfg["devices"][0]["touch_buttons"][0][field] = value
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)


def test_duplicate_ids_inputs_and_unsupported_device() -> None:
    original = configuration()
    for key, value in [("id", "input1"), ("states", "binout.4")]:
        cfg = deepcopy(original)
        cfg["devices"][0]["touch_buttons"][0][key] = value
        with pytest.raises(ValidationError, match="Duplicate"):
            Config.model_validate(cfg)
    original["devices"][0]["model"] = 4
    with pytest.raises(ValidationError, match="supported M-DOT"):
        Config.model_validate(original)


def test_touch_button_accepts_only_boolean_states() -> None:
    button = TouchButton("test")
    for value in [None, "false", 1, {}, []]:
        assert not button.update("input", {"state": value})
    assert button.update("input", {"state": False})
    assert not button.update("input", {})
    assert set(TouchButtonEvent) == {"press", "release", "long_press", "double_press"}


async def test_captured_mdot4_frames(clock) -> None:
    """Replay user-operated physical inputs with their measured arrival timing."""
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "mdot4_touch_inputs.json").read_text(
            encoding="utf-8"
        )
    )
    cfg = {
        "devices": [
            {
                "can_id": fixture["can_id"],
                "model": fixture["model"],
                "name": "Study panel",
                "touch_buttons": [
                    {
                        "id": f"button{i}",
                        "name": f"Button {i}",
                        "states": [f"binout.{i}"],
                    }
                    for i in range(1, 5)
                ],
            }
        ],
    }
    bridge = AmpioBridge(cfg, interface="virtual", channel="mdot4-replay")
    await bridge.initialize()
    bridge.send = AsyncMock()
    received = events(bridge, None)
    previous = 0.0
    try:
        for frame in fixture["frames"]:
            clock.advance(frame["elapsed"] - previous)
            previous = frame["elapsed"]
            await bridge._frame_processor.process(
                can.Message(
                    arbitration_id=fixture["can_id"],
                    is_extended_id=True,
                    data=bytes.fromhex(frame["data"]),
                )
            )
        expected = [
            (1, "press"),
            (1, "long_press"),
            (1, "release"),
            (1, "press"),
            (1, "long_press"),
            (1, "release"),
            (1, "press"),
            (1, "release"),
            (1, "press"),
            (1, "release"),
            (1, "double_press"),
            (2, "press"),
            (2, "long_press"),
            (2, "release"),
            (3, "press"),
            (3, "long_press"),
            (3, "release"),
            (4, "press"),
            (4, "long_press"),
            (4, "release"),
        ]
        assert [(r.id, r.event_type) for r in received] == [
            (f"00001f3e_button{i}", event) for i, event in expected
        ]
        assert all(button.pressed is False for button in bridge.touch_buttons)
        bridge.send.assert_not_awaited()
    finally:
        await bridge.stop()
