"""Commanded state of a module's write-only piezo buzzer."""

from dataclasses import dataclass, field
from typing import Any

from .resource import ResourceTypes


@dataclass
class PanelBuzzer:
    """Track expected playback; the panel does not acknowledge buzzer commands."""

    id: str
    name: str = ""
    owner: str | None = None
    area: str | None = None
    states: list[str] = field(default_factory=list)
    is_on: bool | None = None
    type: ResourceTypes = ResourceTypes.PANEL_BUZZER

    def update(self, topic: str, data: dict[str, Any]) -> bool:  # noqa: ARG002
        """Ignore unrelated broadcasts: no buzzer feedback has been identified."""
        return False
