"""Physical touch-button state and gesture notifications."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .resource import ResourceTypes


class TouchButtonEvent(StrEnum):
    """Interactions recognized from received input transitions."""

    PRESS = "press"
    RELEASE = "release"
    LONG_PRESS = "long_press"
    DOUBLE_PRESS = "double_press"


@dataclass
class TouchButton:
    """Read-only physical input; commands must never simulate a touch."""

    id: str
    name: str = ""
    states: list[str] = field(default_factory=list)
    owner: str | None = None
    area: str | None = None
    long_press_ms: int = 800
    double_press_ms: int = 400
    pressed: bool | None = None
    event_type: TouchButtonEvent | None = None
    event_sequence: int = 0
    type: ResourceTypes = ResourceTypes.TOUCH_BUTTON

    def update(self, topic: str, data: dict[str, Any]) -> bool:  # noqa: ARG002
        """Accept only decoded boolean input states."""
        state = data.get("state")
        if not isinstance(state, bool) or self.pressed is state:
            return False
        self.pressed = state
        return True
