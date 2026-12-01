"""Exercise bounded buzzer commands through the actual CAN fragment encoder."""

import asyncio
import json
from pathlib import Path
from copy import deepcopy
from dataclasses import asdict
from unittest.mock import AsyncMock

from pydantic import ValidationError
import pytest

from aioampio import AmpioBridge
from aioampio.controllers.events import EventType
from aioampio.models.config import Config

from test_panel_lights import configuration, payloads

BUZZER = "00001f3e_buzzer"


def buzzer_configuration() -> dict:
    """Keep buzzer, touch input, and panel lights on one destination."""
    cfg = configuration()
    cfg["devices"][0]["panel_buzzers"] = [{"id": "buzzer", "name": "Panel buzzer"}]
    return cfg


@pytest.fixture
async def panel():
    api = AmpioBridge(
        buzzer_configuration(), interface="virtual", channel="buzzer-test"
    )
    api.send = AsyncMock()
    await api.initialize()
    try:
        yield api
    finally:
        await api.stop()


async def test_opt_in_unknown_and_no_feedback_or_startup_writes(panel) -> None:
    assert len(panel.panel_buzzers) == 1
    assert len(panel.panel_lights) == 8
    assert len(panel.touch_buttons) == 1
    buzzer = panel.panel_buzzers[BUZZER]
    assert buzzer.owner == "00001f3e" and buzzer.is_on is None
    assert buzzer.states == []
    assert buzzer.update("binout.25", {"state": True}) is False
    assert buzzer.is_on is None
    panel.send.assert_not_awaited()


async def test_beep_uses_simple_action_and_expires_without_host_stop(panel) -> None:
    await panel.panel_buzzers.beep(BUZZER, seconds=0.01)
    assert payloads(panel) == ["0c070370010601"]
    assert panel.panel_buzzers[BUZZER].is_on is True
    calls = panel.send.await_count
    await asyncio.sleep(0.03)
    assert panel.panel_buzzers[BUZZER].is_on is False
    assert panel.send.await_count == calls
    assert not panel.panel_buzzers._timers


@pytest.mark.parametrize(
    "seconds, ticks", [(0.01, 1), (0.2, 20), (0.5, 50), (0.26, 26), (2.55, 255)]
)
async def test_simple_duration_byte_matches_accepted_command(
    panel, seconds, ticks
) -> None:
    """Match the audibly calibrated 10 ms time base and native byte limits."""
    await panel.panel_buzzers.beep(BUZZER, seconds=seconds)
    assert payloads(panel) == [f"0c0703700106{ticks:02x}"]


async def test_simple_command_matches_independent_designer_capture(panel) -> None:
    """Use the Designer wire capture, not library output, as the regression oracle."""
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/mdot4_buzzer_designer.json").read_text()
    )
    parameters = fixture["user_parameters"]
    await panel.panel_buzzers.beep(
        BUZZER, tone=parameters["tone"], seconds=fixture["api_seconds_for_captured_on"]
    )
    assert payloads(panel) == [fixture["logical_payloads"][0]]
    assert [call.kwargs["data"].hex() for call in panel.send.await_args_list] == [
        frame["data"] for frame in fixture["frames"][:5]
    ]


async def test_selected_tone_and_explicit_stop(panel) -> None:
    await panel.panel_buzzers.beep(BUZZER, tone=32, seconds=2.55)
    assert payloads(panel) == ["0c0703700120ff"]
    panel.send.reset_mock()
    await panel.panel_buzzers.stop(BUZZER)
    assert payloads(panel) == ["0c070370000600"]
    assert panel.panel_buzzers[BUZZER].is_on is False
    assert not panel.panel_buzzers._timers


async def test_new_playback_cancels_old_expiry(panel) -> None:
    await panel.panel_buzzers.beep(BUZZER, seconds=2)
    old_timer = panel.panel_buzzers._timers[BUZZER]
    await panel.panel_buzzers.beep(BUZZER, tone=20, seconds=2.55)
    assert old_timer.cancelled()
    assert panel.panel_buzzers._timers[BUZZER] is not old_timer


async def test_long_playback_renews_bounded_native_tones_and_sends_off(panel) -> None:
    """Keep every ON finite, then stop after the requested real duration."""
    await panel.panel_buzzers.beep(BUZZER, seconds=2.7)
    assert payloads(panel) == ["0c0703700106ff"]
    assert panel.panel_buzzers[BUZZER].is_on is True
    await asyncio.sleep(2.85)
    assert payloads(panel) == ["0c0703700106ff", "0c0703700106ff", "0c070370000600"]
    assert panel.panel_buzzers[BUZZER].is_on is False
    assert not panel.panel_buzzers._playbacks


async def test_new_beep_and_stop_cancel_long_playback(panel) -> None:
    """A replaced or stopped renewal task cannot reassert the previous tone."""
    controller = panel.panel_buzzers
    await controller.beep(BUZZER, seconds=10)
    old = controller._playbacks[BUZZER]
    await controller.beep(BUZZER, tone=20, seconds=1)
    assert old.cancelled()
    assert not controller._playbacks
    assert payloads(panel) == ["0c0703700106ff", "0c070370011464"]
    await controller.beep(BUZZER, seconds=10)
    old = controller._playbacks[BUZZER]
    await controller.stop(BUZZER)
    assert old.cancelled()
    assert not controller._playbacks
    assert payloads(panel)[-1] == "0c070370000600"


async def test_disconnect_cancels_long_playback_without_sending_stop(panel) -> None:
    """Disconnect ends host renewal without relying on an unavailable transport."""
    await panel.panel_buzzers.beep(BUZZER, seconds=10)
    task = panel.panel_buzzers._playbacks[BUZZER]
    panel.send.reset_mock()
    await panel.stop()
    assert task.cancelled()
    assert panel.panel_buzzers[BUZZER].is_on is None
    assert not panel.panel_buzzers._playbacks
    panel.send.assert_not_awaited()


async def test_failed_background_refresh_marks_unknown(panel) -> None:
    """A later send failure cannot leave a confident playing state or a retry loop."""
    await panel.panel_buzzers.beep(BUZZER, seconds=10)
    panel.send.side_effect = OSError("renewal failed")
    await asyncio.sleep(2.6)
    assert panel.panel_buzzers[BUZZER].is_on is None
    assert not panel.panel_buzzers._playbacks


@pytest.mark.parametrize(
    "kwargs",
    [
        {"tone": 0},
        {"tone": 33},
        {"tone": True},
        {"tone": 6.5},
        {"seconds": 0},
        {"seconds": -1},
        {"seconds": 0.001},
        {"seconds": 655.36},
        {"seconds": 0.009},
        {"seconds": float("nan")},
        {"seconds": float("inf")},
        {"seconds": True},
        {"seconds": "0.2"},
    ],
)
async def test_invalid_beeps_send_nothing(panel, kwargs) -> None:
    with pytest.raises(ValueError):
        await panel.panel_buzzers.beep(BUZZER, **kwargs)
    panel.send.assert_not_awaited()


async def test_failed_or_cancelled_replacement_clears_expiry_and_state(panel) -> None:
    await panel.panel_buzzers.beep(BUZZER, seconds=2)
    timer = panel.panel_buzzers._timers[BUZZER]
    panel.send.side_effect = [None, OSError("partial transfer")]
    with pytest.raises(OSError):
        await panel.panel_buzzers.beep(BUZZER)
    assert timer.cancelled()
    assert panel.panel_buzzers[BUZZER].is_on is None
    assert not panel.panel_buzzers._timers

    entered = asyncio.Event()
    blocked = asyncio.Event()

    async def blocked_send(*args, **kwargs):
        entered.set()
        await blocked.wait()

    panel.send.side_effect = blocked_send
    task = asyncio.create_task(panel.panel_buzzers.stop(BUZZER))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    panel.send.side_effect = None
    panel.send.reset_mock()
    await asyncio.wait_for(panel.panel_buzzers.stop(BUZZER), 2)
    assert payloads(panel) == ["0c070370000600"]


async def test_buzzer_and_led_transactions_do_not_interleave(panel) -> None:
    async def yield_send(*args, **kwargs):
        await asyncio.sleep(0)

    panel.send.side_effect = yield_send
    await asyncio.gather(
        panel.panel_buzzers.stop(BUZZER),
        panel.panel_lights.set_state("00001f3e_status2", rgb_color=(0, 0, 255)),
    )
    assert payloads(panel) == [
        "0c070370000600",
        "30f9ff01",
        "0c070360010000ff020000",
    ]


async def test_session_reset_cancels_timer_without_replaying_or_stopping(panel) -> None:
    await panel.panel_buzzers.beep(BUZZER, seconds=2)
    timer = panel.panel_buzzers._timers[BUZZER]
    panel.send.reset_mock()
    await panel.stop()
    assert timer.cancelled()
    assert panel.panel_buzzers[BUZZER].is_on is None
    panel.send.assert_not_awaited()


async def test_resource_replacement_deletion_and_close_cancel_expiry(panel) -> None:
    """Resource disposal cannot leave an expiry callback for an obsolete object."""
    controller = panel.panel_buzzers
    await controller.beep(BUZZER, seconds=2)
    old_timer = controller._timers[BUZZER]
    data = asdict(controller[BUZZER])
    data["is_on"] = None
    await controller._handle_event(EventType.RESOURCE_ADDED, data)
    assert old_timer.cancelled()
    assert controller[BUZZER].is_on is None
    await controller.beep(BUZZER, seconds=2)
    old_timer = controller._timers[BUZZER]
    await controller._handle_event(EventType.RESOURCE_DELETED, {"id": BUZZER})
    assert old_timer.cancelled()
    assert BUZZER not in controller
    await controller._handle_event(EventType.RESOURCE_ADDED, data)
    await controller.beep(BUZZER, seconds=2)
    old_timer = controller._timers[BUZZER]
    controller.close()
    assert old_timer.cancelled()
    assert not controller._timers


async def test_unknown_resource_and_unsupported_runtime_owner_send_nothing(
    panel,
) -> None:
    with pytest.raises(ValueError, match="Unknown panel buzzer"):
        await panel.panel_buzzers.beep("missing")
    panel.panel_buzzers[BUZZER].owner = "missing"
    with pytest.raises(ValueError, match="supported M-DOT"):
        await panel.panel_buzzers.stop(BUZZER)
    panel.send.assert_not_awaited()


@pytest.mark.parametrize("change", [{"id": " "}, {"states": []}, {"field": 2}])
def test_invalid_buzzer_configuration(change) -> None:
    cfg = buzzer_configuration()
    cfg["devices"][0]["panel_buzzers"][0].update(change)
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)


def test_one_buzzer_per_supported_panel_and_no_resource_id_collisions() -> None:
    cfg = buzzer_configuration()
    cfg["devices"][0]["panel_buzzers"].append({"id": "other", "name": "Other"})
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)
    for duplicate in ("button2", "status2", "00001f3e_backlight1"):
        cfg = buzzer_configuration()
        cfg["devices"][0]["panel_buzzers"][0]["id"] = duplicate
        with pytest.raises(ValidationError, match="Duplicate resource ID"):
            Config.model_validate(cfg)
    cfg = deepcopy(buzzer_configuration())
    cfg["devices"][0].pop("touch_buttons")
    cfg["devices"][0].pop("panel_lights")
    cfg["devices"][0]["model"] = 17
    with pytest.raises(ValidationError, match="supported M-DOT"):
        Config.model_validate(cfg)
