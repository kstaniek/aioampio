"""Check every supported M-DOT model against independent channel expectations."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import ValidationError
import pytest

from aioampio import AmpioBridge
from aioampio.controllers.events import EventType
from aioampio.models.config import Config

from test_mdot15 import PREFIX, configuration, payloads, report
from test_touch_buttons import Clock

# CAN ID catalog and physical field counts from Ampio documentation. The
# expected terminal RGB masks and zero-based power indices are explicit.
MODELS = [
    (33, 2, "MDOT2", "020000", 1),
    (8, 4, "MDOT4", "080000", 3),
    (32, 6, "MDOT6", "200000", 5),
    (11, 9, "MDOT9", "000100", 8),
    (27, 15, "MDOT15", "004000", 14),
]


def model_configuration(model: int, count: int) -> dict:
    """Keep every physical input and both light surfaces for this model."""
    cfg = configuration()
    device = cfg["devices"][0]
    device["model"] = model
    device["touch_buttons"] = device["touch_buttons"][:count]
    device["panel_lights"] = device["panel_lights"][: 2 * count]
    return cfg


@pytest.mark.parametrize(("model", "count", "name", "mask", "index"), MODELS)
async def test_all_inputs_feedback_and_terminal_commands(
    model, count, name, mask, index, monkeypatch
) -> None:
    """Cover fields, gestures, byte boundaries, isolation, LEDs and buzzer."""
    api = AmpioBridge(
        model_configuration(model, count), interface="virtual", channel="model-test"
    )
    api.send = AsyncMock()
    clock = Clock()
    monkeypatch.setattr(
        "aioampio.controllers.touch_buttons.asyncio",
        SimpleNamespace(get_running_loop=lambda: clock),
    )
    received = []
    api.touch_buttons.subscribe(
        lambda _, resource: received.append((resource.id, resource.event_type)),
        event_filter=EventType.BUTTON_EVENT,
    )
    try:
        await api.initialize()
        assert api.devices["000021e1"].model.name == name
        assert len(api.touch_buttons) == count
        assert len(api.panel_lights) == 2 * count
        assert len(api.panel_buzzers) == 1
        api.send.assert_not_awaited()
        await report(api, 0)
        for field in range(1, count + 1):
            await report(api, 1 << (field + 23))
            assert received == []
            assert api.panel_lights[PREFIX + f"status{field}"].is_on is True
            await report(api, 0)
            assert api.panel_lights[PREFIX + f"status{field}"].is_on is False
        for field in range(1, count + 1):
            await report(api, 1 << (field - 1))
            await report(api, 0)
        assert received == [
            (PREFIX + f"button{field}", event)
            for field in range(1, count + 1)
            for event in ("press", "release")
        ]
        # Expire the last short tap before testing long/double gestures.
        clock.advance(0.5)
        received.clear()
        await report(api, 1 << (count - 1))
        clock.advance(0.81)
        await report(api, 0)
        for _ in range(2):
            await report(api, 1 << (count - 1))
            clock.advance(0.05)
            await report(api, 0)
        assert [event for _, event in received] == [
            "press",
            "long_press",
            "release",
            "press",
            "release",
            "press",
            "release",
            "double_press",
        ]
        api.send.assert_not_awaited()
        await api.panel_lights.set_state(
            PREFIX + f"backlight{count}", rgb_color=(255, 0, 0)
        )
        await api.panel_lights.set_state(
            PREFIX + f"status{count}", rgb_color=(0, 0, 255), brightness=64
        )
        await api.panel_lights.set_state(PREFIX + f"status{count}", on=False)
        await api.panel_buzzers.beep(PREFIX + "buzzer", seconds=0.2)
        await api.panel_buzzers.stop(PREFIX + "buzzer")
        assert payloads(api) == [
            "0c07035001ff0000" + mask,
            f"30f9ff{index:02x}",
            "0c07036001000040" + mask,
            f"30f900{index:02x}",
            "0c070370010614",
            "0c070370000600",
        ]
    finally:
        await api.stop()


@pytest.mark.parametrize(("model", "count", "_name", "_mask", "_index"), MODELS)
@pytest.mark.parametrize("resource", ["touch_buttons", "panel_lights"])
@pytest.mark.parametrize("boundary", ["zero", "overflow"])
def test_each_model_rejects_out_of_range_fields(
    model, count, _name, _mask, _index, resource, boundary
) -> None:
    """Do not let a larger panel's fields leak into a smaller model."""
    cfg = model_configuration(model, count)
    field = 0 if boundary == "zero" else count + 1
    item = cfg["devices"][0][resource][0]
    item.update(
        {"states": f"binout.{field}"}
        if resource == "touch_buttons"
        else {"field": field}
    )
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)


@pytest.mark.parametrize(("model", "count", "_name", "_mask", "_index"), MODELS)
def test_each_model_rejects_duplicate_ids(model, count, _name, _mask, _index) -> None:
    """Preserve cross-platform uniqueness on every panel type."""
    cfg = model_configuration(model, count)
    cfg["devices"][0]["panel_buzzers"][0]["id"] = "button1"
    with pytest.raises(ValidationError, match="Duplicate resource ID"):
        Config.model_validate(cfg)
