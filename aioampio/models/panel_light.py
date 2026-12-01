"""Commanded RGB state of one touch-panel symbol or status indicator."""

from dataclasses import dataclass, field as dataclass_field
from typing import Any, Literal

from .resource import ResourceTypes


@dataclass
class PanelLight:
    """Keep requested RGB and level separate from received status on/off."""

    id: str
    name: str = ""
    field: int = 1
    surface: Literal["backlight", "status"] = "backlight"
    owner: str | None = None
    area: str | None = None
    states: list[str] = dataclass_field(default_factory=list)
    is_on: bool | None = None
    brightness: int | None = None
    rgb_color: tuple[int, int, int] | None = None
    type: ResourceTypes = ResourceTypes.PANEL_LIGHT

    def update(self, topic: str, data: dict[str, Any]) -> bool:  # noqa: ARG002
        """Accept binary status feedback without inventing RGB or brightness."""
        state = data.get("state")
        if self.surface != "status" or not isinstance(state, bool):
            return False
        if self.is_on is state:
            return False
        self.is_on = state
        return True
