"""Recognize physical panel interactions without application dependencies."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import Any, TYPE_CHECKING

from aioampio.controllers.base import AmpioResourceController, _NOOP
from aioampio.controllers.events import EventType
from aioampio.models.resource import ResourceTypes
from aioampio.models.touch_button import TouchButton, TouchButtonEvent

if TYPE_CHECKING:
    from aioampio.bridge import AmpioBridge


@dataclass
class _Gesture:
    pressed_at: float | None = None
    released_at: float | None = None
    double_candidate: bool = False
    long_sent: bool = False
    timer: asyncio.TimerHandle | None = None

    def cancel(self) -> None:
        """Cancel a pending hold notification."""
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None


class TouchButtonsController(AmpioResourceController[TouchButton]):
    """Expose input states and independent gesture events for each button."""

    item_type = ResourceTypes.TOUCH_BUTTON
    item_cls = TouchButton

    def __init__(self, bridge: AmpioBridge) -> None:
        """Create independent gesture state for each configured input."""
        super().__init__(bridge)
        self._gestures: dict[str, _Gesture] = {}
        self._accept_updates = True

    def _evt_resource_added(
        self, data: dict
    ) -> tuple[EventType, str | None, Any | None]:
        result = super()._evt_resource_added(data)
        if result[1] is not None:
            old = self._gestures.pop(result[1], None)
            if old is not None:
                old.cancel()
            self._gestures[result[1]] = _Gesture()
        return result

    def _evt_resource_deleted(
        self, data: dict
    ) -> tuple[EventType, str | None, Any | None]:
        gesture = self._gestures.pop(data.get("id", ""), None)
        if gesture is not None:
            gesture.cancel()
        return super()._evt_resource_deleted(data)

    def _evt_entity_updated(
        self, data: dict
    ) -> tuple[EventType, str | None, Any | None]:
        if not self._accept_updates:
            return _NOOP
        item_id = self._topics.get(data.get("topic", ""))
        button = self._items.get(item_id) if item_id is not None else None
        if button is None:
            return _NOOP
        previous = button.pressed
        if not button.update(data["topic"], data.get("data", {})):
            return _NOOP
        gesture = self._gestures[button.id]
        # A first report is a baseline, including an already held button.
        if previous is not None:
            self._transition(button, gesture)
        return EventType.RESOURCE_UPDATED, button.id, button

    def _transition(self, button: TouchButton, gesture: _Gesture) -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        if button.pressed:
            gesture.double_candidate = (
                gesture.released_at is not None
                and now - gesture.released_at <= button.double_press_ms / 1000
            )
            gesture.released_at = None
            gesture.pressed_at = now
            gesture.long_sent = False
            gesture.timer = loop.call_later(
                button.long_press_ms / 1000, self._long_press, button.id
            )
            self._emit(button, TouchButtonEvent.PRESS)
            return
        gesture.cancel()
        if gesture.pressed_at is None:
            return  # Release of a button held when the baseline arrived.
        # Also recognize a hold if a busy loop delivers release before its timer.
        if now - gesture.pressed_at >= button.long_press_ms / 1000:
            self._long_press(button.id)
        self._emit(button, TouchButtonEvent.RELEASE)
        if gesture.long_sent:
            gesture.released_at = None
        elif gesture.double_candidate:
            self._emit(button, TouchButtonEvent.DOUBLE_PRESS)
            gesture.released_at = None
        else:
            gesture.released_at = now
        gesture.pressed_at = None
        gesture.double_candidate = False

    def _long_press(self, item_id: str) -> None:
        button = self._items.get(item_id)
        gesture = self._gestures.get(item_id)
        if button is None or gesture is None or gesture.pressed_at is None:
            return
        if not gesture.long_sent:
            gesture.long_sent = True
            gesture.released_at = None
            self._emit(button, TouchButtonEvent.LONG_PRESS)

    def _emit(self, button: TouchButton, event: TouchButtonEvent) -> None:
        button.event_type = event
        button.event_sequence += 1
        self._metrics_inc_event_dispatched()
        # Each callback owns a snapshot, including deferred async subscribers.
        snapshot = replace(button, states=list(button.states))
        self._notify_subscribers(EventType.BUTTON_EVENT, button.id, snapshot)

    async def reset(self) -> None:
        """Discard partial gestures and require fresh baselines after a gap."""
        self._accept_updates = False
        for item_id, gesture in getattr(self, "_gestures", {}).items():
            gesture.cancel()
            self._gestures[item_id] = _Gesture()
            button = self._items[item_id]
            button.pressed = None
            button.event_type = None
        await self._bridge.state_store.invalidate(list(self._topics))

    async def resume(self) -> None:
        """Accept a new session after forgetting its old cached input reports."""
        await self.reset()
        self._accept_updates = True

    def close(self) -> None:
        """Cancel pending holds and remove state subscriptions."""
        self._accept_updates = False
        for gesture in getattr(self, "_gestures", {}).values():
            gesture.cancel()
        super().close()
