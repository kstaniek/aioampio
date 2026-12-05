"""Native CAN event pulses and valued events, independent of stored states."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import inspect
from typing import TYPE_CHECKING, Awaitable, Callable

if TYPE_CHECKING:
    from .bridge import AmpioBridge
    from .codec.base import AmpioMessage


@dataclass(frozen=True, slots=True)
class NativeEvent:
    """One actual received occurrence; identical payloads remain separate."""

    number: int
    value: int | None
    source_can_id: int
    sequence: int
    received_at: datetime
    frame_type: int

    @property
    def protocol(self) -> str:
        """Distinguish a classic pulse from a value-carrying event."""
        return "classic" if self.value is None else "valued"


NativeEventCallback = Callable[[NativeEvent], Awaitable[None] | None]


def _unsigned(value: int, maximum: int, name: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= maximum
    ):
        raise ValueError(f"{name} must be an integer between 0 and {maximum}")
    return value


def encode_native_event(number: int, value: int | None = None) -> bytes:
    """Encode a classic pulse or a current FE2B event with its U8 value."""
    number = _unsigned(number, 65535, "Event number")
    payload = b"\xfe\x2b" + number.to_bytes(2, "little")
    if value is not None:
        payload += bytes((_unsigned(value, 255, "Event value"),))
    return payload


class NativeEvents:
    """Receive occurrences from every CAN sender and explicitly transmit events."""

    def __init__(self, bridge: AmpioBridge, update_filters: Callable[[], None]) -> None:
        """Use the existing transport and reopen its filters only while listening."""
        self._bridge = bridge
        self._update_filters = update_filters
        self._listeners: dict[object, NativeEventCallback] = {}
        self._sequence = 0

    @property
    def listening(self) -> bool:
        """Whether events from unconfigured modules must pass the CAN filters."""
        return bool(self._listeners)

    def subscribe(self, callback: NativeEventCallback) -> Callable[[], None]:
        """Subscribe without replaying a cached state; return idempotent removal."""
        if not callable(callback):
            raise TypeError("Native event callback must be callable")
        was_listening = self.listening
        token = object()
        self._listeners[token] = callback
        if not was_listening:
            self._update_filters()

        def unsubscribe() -> None:
            if token not in self._listeners:
                return
            self._listeners.pop(token)
            if not self.listening:
                self._update_filters()

        return unsubscribe

    async def receive(self, message: AmpioMessage) -> bool:
        """Deliver every live frame once, bypassing state caching/deduplication."""
        if not self.listening:
            return False
        self._sequence += 1
        event = NativeEvent(
            number=message.payload["number"],
            value=message.payload["value"],
            source_can_id=message.raw.can_id,
            sequence=self._sequence,
            received_at=datetime.now(UTC),
            frame_type=message.payload["frame_type"],
        )
        for callback in list(self._listeners.values()):
            try:
                result = callback(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:  # pylint: disable=broad-exception-caught
                self._bridge.logger.exception("Native event subscriber failed")
        return True

    async def send(
        self,
        number: int,
        value: int | None = None,
        *,
        source_can_id: int = 0x0F000000,
    ) -> None:
        """Transmit once; do not synthesize reception or retry after reconnect."""
        payload = encode_native_event(number, value)
        source_can_id = _unsigned(source_can_id, 0x1FFFFFFF, "Source CAN ID")
        await self._bridge.send(source_can_id, payload)
