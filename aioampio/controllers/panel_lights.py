"""Control separately addressed RGB lights on supported touch-panel models."""

from __future__ import annotations

import asyncio

from aioampio.controllers.base import AmpioResourceController
from aioampio.controllers.events import EventType
from aioampio.models.config import TOUCH_PANEL_INPUT_COUNTS
from aioampio.models.panel_light import PanelLight
from aioampio.models.resource import ResourceTypes


def _integer(value: int, maximum: int) -> int:
    """Validate complete channel values before sending any fragments."""
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 0 <= value <= maximum
    ):
        raise ValueError(f"Expected integer in 0..{maximum}")
    return value


class PanelLightsController(AmpioResourceController[PanelLight]):
    """Expose per-field RGB and relative brightness without changing panel gains."""

    item_type = ResourceTypes.PANEL_LIGHT
    item_cls = PanelLight

    async def set_state(
        self,
        id: str,
        on: bool | None = None,
        brightness: int | None = None,
        rgb_color: tuple[int, int, int] | None = None,
    ) -> None:
        """Scale RGB for one field and publish assumed state after successful TX."""
        light = self._items.get(id)
        if light is None:
            raise ValueError(f"Unknown panel light: {id}")
        device = self.get_device(id)
        count = TOUCH_PANEL_INPUT_COUNTS.get(device.model) if device else None
        if device is None or count is None or not 1 <= light.field <= count:
            raise ValueError(
                "Panel light requires a supported model and physical field"
            )
        if light.surface not in ("backlight", "status"):
            raise ValueError("Unknown panel light surface")
        if on is not None and not isinstance(on, bool):
            raise ValueError("on must be boolean")
        if brightness is not None:
            brightness = _integer(brightness, 255)
        if rgb_color is not None:
            if not isinstance(rgb_color, (tuple, list)) or len(rgb_color) != 3:
                raise ValueError("rgb_color must contain exactly three channel values")
            rgb_color = (
                _integer(rgb_color[0], 255),
                _integer(rgb_color[1], 255),
                _integer(rgb_color[2], 255),
            )
        # A destination has one multiframe assembly buffer. Keep its header,
        # fragments, and optional output-enable transaction together.
        async with self._bridge.panel_command_lock(device.id):
            color = rgb_color if rgb_color is not None else light.rgb_color
            color = color if color is not None else (255, 255, 255)
            level = brightness if brightness is not None else light.brightness
            level = level if level is not None else 255
            enabled = on is not False and level > 0 and any(color)
            levels = (
                tuple(round(v * level / 255) for v in color) if enabled else (0, 0, 0)
            )
            enabled = any(levels)
            try:
                if light.surface == "status":
                    # Preserve a binary status off, and never enable another output.
                    await self._send_multiframe_command(
                        id,
                        bytes((0x30, 0xF9, 255 if enabled else 0, light.field - 1)),
                        inter_frame_delay=0.02,
                    )
                    if enabled:
                        # Match the spacing used in the physical acceptance script.
                        await asyncio.sleep(0.1)
                if enabled or light.surface == "backlight":
                    action = 0x50 if light.surface == "backlight" else 0x60
                    payload = bytes((0x0C, 0x07, 0x03, action, 0x01, *levels)) + (
                        1 << (light.field - 1)
                    ).to_bytes(3, "little")
                    await self._send_multiframe_command(
                        id, payload, inter_frame_delay=0.02
                    )
            except BaseException:
                # Some fragments may have reached the module. Do not retain a
                # confident on/off state after failure or cancellation.
                light.is_on = None
                self._notify_subscribers(EventType.RESOURCE_UPDATED, id, light)
                raise
            if enabled:
                light.brightness = level
                light.rgb_color = color
            # Off keeps the last nonzero requested color and level for turn_on.
            light.is_on = enabled
            self._notify_subscribers(EventType.RESOURCE_UPDATED, id, light)

    async def set_panel_brightness(
        self, owner_id: str, backlight_percent: int, status_percent: int
    ) -> None:
        """Explicitly set the two global gains; field commands never call this."""
        _integer(backlight_percent, 100)
        _integer(status_percent, 100)
        lights = self.by_owner(owner_id)
        if not lights:
            raise ValueError(f"No configured panel lights for {owner_id}")
        async with self._bridge.panel_command_lock(owner_id):
            await self._send_multiframe_command(
                lights[0].id,
                bytes((0x0C, 0x07, 0x03, 0xB0, backlight_percent, status_percent)),
                inter_frame_delay=0.02,
            )

    async def reset(self) -> None:
        """Mark power unknown at session boundaries, retaining requested color."""
        for light in self:
            if light.is_on is not None:
                light.is_on = None
                self._notify_subscribers(EventType.RESOURCE_UPDATED, light.id, light)
