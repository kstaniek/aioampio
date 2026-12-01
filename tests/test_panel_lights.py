"""Validate individually addressed panel LEDs against the accepted wire format."""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import can
from pydantic import ValidationError
import pytest

from aioampio import AmpioBridge
from aioampio.models.config import Config


def configuration() -> dict:
    """Keep every field and both surfaces beside an existing touch input."""
    return {
        "devices": [
            {
                "can_id": 0x1F3E,
                "model": 8,
                "name": "Panel",
                "touch_buttons": [
                    {"id": "button2", "name": "Button 2", "states": ["binout.2"]}
                ],
                "panel_lights": [
                    {
                        "id": f"{surface}{field}",
                        "name": f"{surface} {field}",
                        "field": field,
                        "surface": surface,
                    }
                    for field in range(1, 5)
                    for surface in ("backlight", "status")
                ],
            }
        ]
    }


@pytest.fixture
async def panel():
    """Run actual resources and encoders with only physical transmission replaced."""
    api = AmpioBridge(configuration(), interface="virtual", channel="panel-test")
    api.send = AsyncMock()
    await api.initialize()
    api.send.assert_not_awaited()
    try:
        yield api
    finally:
        await api.stop()


def payloads(api: AmpioBridge) -> list[str]:
    """Reassemble captured sends and check addressing, sequence, and checksum."""
    groups: list[list[bytes]] = []
    for call in api.send.await_args_list:
        assert call.args == (0x0F000000,)
        frame = call.kwargs["data"]
        assert frame[:5] == bytes.fromhex("00001f3e16")
        assert len(frame) <= 8
        if frame[5] == 0:
            groups.append([])
        groups[-1].append(frame)
    result = []
    for group in groups:
        assert [f[5] for f in group] == list(range(len(group)))
        command = b"".join(f[6:] for f in group[1:])
        assert group[0][6] == (len(command) + 1) // 2
        assert group[0][7] == sum(command) & 255
        result.append(command.hex())
    return result


async def test_initial_resources_unknown_without_commands(panel) -> None:
    """Eight controls coexist with the read-only input without startup writes."""
    assert len(panel.panel_lights) == 8
    assert len(panel.touch_buttons) == 1
    assert all(light.is_on is None for light in panel.panel_lights)
    assert all(light.rgb_color is None for light in panel.panel_lights)
    panel.send.assert_not_awaited()


@pytest.mark.parametrize("field", [1, 2, 3, 4])
async def test_white_brightness_addresses_one_field(panel, field) -> None:
    """Scale only the selected RGB field, never the global B0 gains."""
    await panel.panel_lights.set_state(
        f"00001f3e_backlight{field}", rgb_color=(255, 255, 255), brightness=64
    )
    assert payloads(panel) == ["0c07035001404040" + f"{1 << (field - 1):02x}0000"]
    assert sum(light.is_on is True for light in panel.panel_lights) == 1


async def test_status_uses_rgb_and_native_output_power(panel) -> None:
    """Enable one status output and set RGB, with no symbol or global writes."""
    await panel.panel_lights.set_state(
        "00001f3e_status2", rgb_color=(0, 0, 255), brightness=64
    )
    assert payloads(panel) == ["30f9ff01", "0c07036001000040020000"]
    assert panel.panel_lights["00001f3e_status2"].brightness == 64
    panel.send.reset_mock()
    await panel.panel_lights.set_state("00001f3e_status2", on=False)
    assert payloads(panel) == ["30f90001"]
    panel.send.reset_mock()
    await panel.panel_lights.set_state("00001f3e_status2", on=True)
    assert payloads(panel) == ["30f9ff01", "0c07036001000040020000"]


async def test_symbol_off_preserves_color_and_relative_brightness(panel) -> None:
    """Restore the requested color after off without affecting another field."""
    await panel.panel_lights.set_state(
        "00001f3e_backlight2", rgb_color=(255, 128, 0), brightness=128
    )
    await panel.panel_lights.set_state("00001f3e_backlight2", on=False)
    assert payloads(panel) == ["0c07035001804000020000", "0c07035001000000020000"]
    light = panel.panel_lights["00001f3e_backlight2"]
    assert light.is_on is False
    assert light.rgb_color == (255, 128, 0)
    panel.send.reset_mock()
    await panel.panel_lights.set_state(light.id, on=True)
    assert payloads(panel) == ["0c07035001804000020000"]


async def test_binary_status_feedback_does_not_invent_rgb(panel) -> None:
    """Decode the status bit independently of input 2 and of requested color."""
    await panel._frame_processor.process(
        can.Message(
            arbitration_id=0x1F3E,
            is_extended_id=True,
            data=b"\xfe\x0f" + ((1 << 25) | (1 << 1)).to_bytes(6, "little"),
        )
    )
    status = panel.panel_lights["00001f3e_status2"]
    assert status.is_on is True
    assert status.rgb_color is None and status.brightness is None
    assert panel.touch_buttons["00001f3e_button2"].pressed is True
    assert panel.panel_lights["00001f3e_backlight2"].is_on is None
    panel.send.assert_not_awaited()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"brightness": -1},
        {"brightness": 256},
        {"brightness": True},
        {"rgb_color": (1, 2)},
        {"rgb_color": (1, 2, 256)},
        {"rgb_color": (1, 2, 2.5)},
        {"on": 1},
    ],
)
async def test_invalid_commands_send_nothing(panel, kwargs) -> None:
    """Reject all invalid channels before any status enable or fragment."""
    with pytest.raises(ValueError):
        await panel.panel_lights.set_state("00001f3e_status2", **kwargs)
    panel.send.assert_not_awaited()


async def test_partial_failure_marks_unknown_without_remembering_new_color(
    panel,
) -> None:
    """Failed RGB does not become the next restored color."""
    controller = panel.panel_lights
    await controller.set_state("00001f3e_backlight2", rgb_color=(255, 0, 0))
    panel.send.side_effect = [None, OSError("partial transfer")]
    with pytest.raises(OSError):
        await controller.set_state("00001f3e_backlight2", rgb_color=(0, 255, 0))
    assert controller["00001f3e_backlight2"].is_on is None
    assert controller["00001f3e_backlight2"].rgb_color == (255, 0, 0)


async def test_queued_fields_keep_whole_status_and_color_transactions(panel) -> None:
    """Do not interleave the module's single multiframe receive buffer."""

    async def delayed_send(*args, **kwargs):
        await asyncio.sleep(0)

    panel.send.side_effect = delayed_send
    await asyncio.gather(
        panel.panel_lights.set_state("00001f3e_status2", rgb_color=(0, 0, 255)),
        panel.panel_lights.set_state("00001f3e_backlight1", rgb_color=(255, 0, 0)),
    )
    assert payloads(panel) == [
        "30f9ff01",
        "0c070360010000ff020000",
        "0c07035001ff0000010000",
    ]


async def test_global_brightness_requires_explicit_call(panel) -> None:
    """Expose B0 independently, retaining the relative per-field level."""
    await panel.panel_lights.set_state("00001f3e_backlight2", brightness=64)
    panel.send.reset_mock()
    await panel.panel_lights.set_panel_brightness("00001f3e", 20, 100)
    assert payloads(panel) == ["0c0703b01464"]
    assert panel.panel_lights["00001f3e_backlight2"].brightness == 64
    panel.send.reset_mock()
    with pytest.raises(ValueError):
        await panel.panel_lights.set_panel_brightness("00001f3e", 20, 101)
    panel.send.assert_not_awaited()


async def test_cancelled_transaction_releases_lock_without_claiming_color(
    panel,
) -> None:
    """A cancelled fragment leaves unknown power and permits the next command."""
    entered = asyncio.Event()
    blocked = asyncio.Event()

    async def blocked_send(*args, **kwargs):
        entered.set()
        await blocked.wait()

    panel.send.side_effect = blocked_send
    task = asyncio.create_task(
        panel.panel_lights.set_state(
            "00001f3e_status2", rgb_color=(0, 0, 255), brightness=64
        )
    )
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    light = panel.panel_lights["00001f3e_status2"]
    assert light.is_on is None and light.rgb_color is None
    panel.send.side_effect = None
    panel.send.reset_mock()
    await asyncio.wait_for(panel.panel_lights.set_state(light.id, on=False), 2)
    assert payloads(panel) == ["30f90001"]


async def test_reset_forgets_power_but_remembers_color(panel) -> None:
    """A session boundary does not claim that a previous command is still current."""
    await panel.panel_lights.set_state("00001f3e_backlight2", rgb_color=(255, 0, 0))
    updates = []
    panel.panel_lights.subscribe(lambda event, resource: updates.append(resource.is_on))
    await panel.panel_lights.reset()
    assert updates == [None]
    assert panel.panel_lights["00001f3e_backlight2"].rgb_color == (255, 0, 0)


@pytest.mark.parametrize(
    "change",
    [
        {"field": 0},
        {"field": 5},
        {"field": True},
        {"surface": "rgbw"},
        {"id": " "},
        {"states": ["binout.2"]},
    ],
)
def test_invalid_panel_light_configuration(change) -> None:
    """Reject unknown mapping and accidental routing to a physical touch input."""
    cfg = configuration()
    cfg["devices"][0]["panel_lights"][0].update(change)
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)


def test_duplicate_surface_and_resource_id_are_rejected() -> None:
    """Two names must not independently control the same surface and field."""
    cfg = configuration()
    duplicate = deepcopy(cfg["devices"][0]["panel_lights"][0])
    duplicate["id"] = "other"
    cfg["devices"][0]["panel_lights"].append(duplicate)
    with pytest.raises(ValidationError, match="Duplicate panel light"):
        Config.model_validate(cfg)
    cfg = configuration()
    cfg["devices"][0]["panel_lights"][0]["id"] = "button2"
    with pytest.raises(ValidationError, match="Duplicate resource ID"):
        Config.model_validate(cfg)
    cfg = configuration()
    cfg["devices"][0]["model"] = 17
    with pytest.raises(ValidationError, match="supported M-DOT"):
        Config.model_validate(cfg)
