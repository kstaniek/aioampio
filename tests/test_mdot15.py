"""Exercise M-DOT-15 mapping using synthetic frames, without physical I/O."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import can
from pydantic import ValidationError
import pytest

from aioampio import AmpioBridge
from aioampio.controllers.events import EventType
from aioampio.models.config import Config, DeviceType

from test_touch_buttons import Clock

CAN_ID = 0x21E1
PREFIX = "000021e1_"


def configuration() -> dict:
    """Use all fifteen inputs and both independent LED surfaces."""
    return {
        "devices": [
            {
                "can_id": CAN_ID,
                "model": 27,
                "name": "Panel Salon",
                "touch_buttons": [
                    {"id": f"button{i}", "name": f"Button {i}", "states": f"binout.{i}"}
                    for i in range(1, 16)
                ],
                "panel_lights": [
                    {
                        "id": f"{surface}{i}",
                        "name": f"{surface} {i}",
                        "surface": surface,
                        "field": i,
                    }
                    for i in range(1, 16)
                    for surface in ("backlight", "status")
                ],
                "panel_buzzers": [{"id": "buzzer", "name": "Buzzer"}],
            }
        ]
    }


@pytest.fixture
async def panel():
    """Replace only physical transmission, retaining the actual codecs."""
    api = AmpioBridge(configuration(), interface="virtual", channel="mdot15-test")
    api.send = AsyncMock()
    await api.initialize()
    api.send.assert_not_awaited()
    try:
        yield api
    finally:
        await api.stop()


async def report(api: AmpioBridge, mask: int) -> None:
    """Feed the standard six-byte binary input/output broadcast."""
    await api._frame_processor.process(
        can.Message(
            arbitration_id=CAN_ID,
            is_extended_id=True,
            data=b"\xfe\x0f" + mask.to_bytes(6, "little"),
        )
    )


def payloads(api: AmpioBridge) -> list[str]:
    """Check real destination, fragment sequence, length and checksum."""
    groups = []
    for call in api.send.await_args_list:
        assert call.args == (0x0F000000,)
        frame = call.kwargs["data"]
        assert frame[:5] == bytes.fromhex("000021e116")
        assert len(frame) <= 8
        if frame[5] == 0:
            groups.append([])
        groups[-1].append(frame)
    commands = []
    for group in groups:
        assert [f[5] for f in group] == list(range(len(group)))
        command = b"".join(f[6:] for f in group[1:])
        assert group[0][6] == (len(command) + 1) // 2
        assert group[0][7] == sum(command) & 255
        commands.append(command.hex())
    return commands


@pytest.mark.parametrize("field", range(1, 16))
async def test_input_and_status_bits_are_independent(panel, field) -> None:
    """Input N and output N+24 must not trigger one another's resources."""
    received = []
    panel.touch_buttons.subscribe(
        lambda _, resource: received.append(resource),
        event_filter=EventType.BUTTON_EVENT,
    )
    assert panel.devices["000021e1"].model == DeviceType.MDOT15
    assert len(panel.touch_buttons) == 15
    assert len(panel.panel_lights) == 30
    assert len(panel.panel_buzzers) == 1
    await report(panel, 0)
    await report(panel, 1 << (field + 23))
    assert received == []
    assert panel.panel_lights[PREFIX + f"status{field}"].is_on is True
    await report(panel, (1 << (field + 23)) | (1 << (field - 1)))
    await report(panel, 0)
    assert [(r.id, r.event_type) for r in received] == [
        (PREFIX + f"button{field}", "press"),
        (PREFIX + f"button{field}", "release"),
    ]
    assert panel.panel_lights[PREFIX + f"status{field}"].is_on is False
    panel.send.assert_not_awaited()


async def test_field10_long_and_double_press(panel, monkeypatch) -> None:
    """Use a controlled gesture clock beyond the M-DOT-4 channel range."""
    clock = Clock()
    monkeypatch.setattr(
        "aioampio.controllers.touch_buttons.asyncio",
        SimpleNamespace(get_running_loop=lambda: clock),
    )
    received = []
    panel.touch_buttons.subscribe(
        lambda _, resource: received.append(resource.event_type),
        id_filter=PREFIX + "button10",
        event_filter=EventType.BUTTON_EVENT,
    )
    await report(panel, 0)
    await report(panel, 0x0200)
    clock.advance(0.81)
    await report(panel, 0)
    for _ in range(2):
        await report(panel, 0x0200)
        clock.advance(0.05)
        await report(panel, 0)
    assert received == [
        "press",
        "long_press",
        "release",
        "press",
        "release",
        "press",
        "release",
        "double_press",
    ]
    panel.send.assert_not_awaited()


@pytest.mark.parametrize(
    ("field", "mask"), [(1, "010000"), (10, "000200"), (15, "004000")]
)
async def test_field_masks_and_status_output_indices(panel, field, mask) -> None:
    """Assert explicit wire masks crossing byte boundaries and zero-based power."""
    await panel.panel_lights.set_state(
        PREFIX + f"backlight{field}", rgb_color=(255, 0, 0)
    )
    await panel.panel_lights.set_state(
        PREFIX + f"status{field}", rgb_color=(0, 0, 255), brightness=64
    )
    await panel.panel_lights.set_state(PREFIX + f"status{field}", on=False)
    assert payloads(panel) == [
        "0c07035001ff0000" + mask,
        f"30f9ff{field - 1:02x}",
        "0c07036001000040" + mask,
        f"30f900{field - 1:02x}",
    ]


async def test_buzzer_is_module_wide(panel) -> None:
    """Reuse bounded playback and stop, without a field index."""
    await panel.panel_buzzers.beep(PREFIX + "buzzer", seconds=0.2)
    await panel.panel_buzzers.stop(PREFIX + "buzzer")
    assert payloads(panel) == ["0c070370010614", "0c070370000600"]


@pytest.mark.parametrize("field", [0, 16])
@pytest.mark.parametrize("resource", ["touch_buttons", "panel_lights"])
def test_invalid_field_bounds(resource, field) -> None:
    """Reject channels outside the fifteen physical fields before connecting."""
    cfg = configuration()
    item = cfg["devices"][0][resource][0]
    item.update(
        {"states": f"binout.{field}"}
        if resource == "touch_buttons"
        else {"field": field}
    )
    with pytest.raises(ValidationError):
        Config.model_validate(cfg)


def test_duplicate_ids_and_surfaces_are_rejected() -> None:
    """Retain cross-resource identity and physical-surface collision checks."""
    cfg = configuration()
    cfg["devices"][0]["panel_lights"][0]["id"] = "button10"
    with pytest.raises(ValidationError, match="Duplicate resource ID"):
        Config.model_validate(cfg)
    cfg = configuration()
    duplicate = deepcopy(cfg["devices"][0]["panel_lights"][0])
    duplicate["id"] = "another"
    cfg["devices"][0]["panel_lights"].append(duplicate)
    with pytest.raises(ValidationError, match="Duplicate panel light"):
        Config.model_validate(cfg)
