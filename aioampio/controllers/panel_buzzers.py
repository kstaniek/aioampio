"""Finite buzzer actions carried in the panel's multiframe CAN envelope."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import math
from typing import Any, TYPE_CHECKING

from aioampio.controllers.base import AmpioResourceController
from aioampio.controllers.events import EventType
from aioampio.models.config import TOUCH_PANEL_INPUT_COUNTS, DeviceType
from aioampio.models.panel_buzzer import PanelBuzzer
from aioampio.models.resource import ResourceTypes

if TYPE_CHECKING:
    from aioampio.bridge import AmpioBridge


def _integer(name: str, value: int, minimum: int, maximum: int) -> int:
    """Reject booleans and fractional protocol fields before transmitting."""
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not minimum <= value <= maximum
    ):
        raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
    return value


def _ticks(seconds: float) -> int:
    """Validate API seconds and quantize them to integer centiseconds."""
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or not 0.01 <= seconds <= 655.35
        or not math.isfinite(seconds)
    ):
        raise ValueError("seconds must be finite and in 0.01..655.35")
    return round(seconds * 100)


@dataclass(frozen=True)
class _BuzzerFormat:
    """Keep the command bytes and timing of one device-selected wire format."""

    tick_centiseconds: int
    refresh_seconds: float
    transfer_lead: float
    legacy: bool = False

    @property
    def native_seconds(self) -> float:
        """Return the finite duration capacity for this command format."""
        return 255 * self.tick_centiseconds / 100

    def play(self, tone: int, ticks: int) -> bytes:
        """Encode a tone with its already validated finite tick count."""
        if self.legacy:
            return bytes((0x09, 0x00, tone, ticks))
        return bytes((0x0C, 0x07, 0x03, 0x70, 0x01, tone, ticks))

    def stop(self) -> bytes:
        """Encode OFF or a bounded silent-tone replacement."""
        if self.legacy:
            # A finite silent-tone replacement; never request a zero-time latch.
            return bytes((0x09, 0x00, 0x00, 0x01))
        return bytes.fromhex("0c070370000600")


_ACTION_TEST = _BuzzerFormat(1, 2.5, 0.08)
_LEGACY = _BuzzerFormat(10, 25.0, 0.04, legacy=True)


class PanelBuzzersController(AmpioResourceController[PanelBuzzer]):
    """Control one buzzer per module without modifying stored press settings."""

    item_type = ResourceTypes.PANEL_BUZZER
    item_cls = PanelBuzzer

    def __init__(self, bridge: AmpioBridge) -> None:
        """Keep expiry handles for expected playback, never for CAN stop writes."""
        super().__init__(bridge)
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._playbacks: dict[str, asyncio.Task[None]] = {}

    def _evt_resource_added(
        self, data: dict
    ) -> tuple[EventType, str | None, Any | None]:
        """Cancel an old estimate if a resource is replaced with the same ID."""
        if id := self._id_of(data):
            self._cancel_timer(id)
            self._cancel_playback(id)
        return super()._evt_resource_added(data)

    def _evt_resource_deleted(
        self, data: dict
    ) -> tuple[EventType, str | None, Any | None]:
        """Cancel expiry before notifying consumers about deletion."""
        if id := self._id_of(data):
            self._cancel_timer(id)
            self._cancel_playback(id)
        return super()._evt_resource_deleted(data)

    async def beep(self, id: str, *, tone: int = 6, seconds: float = 0.2) -> None:
        """Play a finite tone using the owning module model and protocol.

        The default action-test format uses 10 ms ticks and a 2.55 s native
        limit. Legacy commands use the vendor's 100 ms convention, rounding
        upward to a nonzero tick, with a 25.5 s native limit. Longer playback
        renews finite commands. Disconnect ends renewal without replay.
        """
        _integer("tone", tone, 1, 32)
        await self._execute(id, tone=tone, ticks=_ticks(seconds))

    async def stop(self, id: str) -> None:
        """Submit the selected format's stop/silent replacement command."""
        await self._execute(id, tone=None)

    async def _execute(self, id: str, *, tone: int | None, ticks: int = 0) -> None:
        """Serialize complete commands with LED actions on the same panel."""
        buzzer = self._items.get(id)
        if buzzer is None:
            raise ValueError(f"Unknown panel buzzer: {id}")
        device = self.get_device(id)
        if device is None or device.model not in TOUCH_PANEL_INPUT_COUNTS:
            raise ValueError("Buzzer requires a supported M-DOT panel model")
        wire_format = (
            _LEGACY
            if device.model == DeviceType.MDOT15
            and device.protocol is not None
            and device.protocol < 22
            else _ACTION_TEST
        )
        native_ticks = (
            ticks + wire_format.tick_centiseconds - 1
        ) // wire_format.tick_centiseconds
        duration = native_ticks * wire_format.tick_centiseconds / 100
        payload = (
            wire_format.stop()
            if tone is None
            else wire_format.play(tone, min(native_ticks, 255))
        )
        async with self._bridge.panel_command_lock(device.id):
            self._cancel_timer(id)
            if old := self._cancel_playback(id):
                with suppress(asyncio.CancelledError):
                    await old
            try:
                await self._send_multiframe_command(id, payload, inter_frame_delay=0.02)
            except BaseException:
                self._set_state(buzzer, None)
                raise
            self._set_state(buzzer, duration > 0)
            if duration > wire_format.native_seconds:
                assert tone is not None
                self._playbacks[id] = asyncio.create_task(
                    self._renew(buzzer, device.id, tone, duration, wire_format)
                )
            elif duration > 0:
                self._timers[id] = asyncio.get_running_loop().call_later(
                    duration, self._expired, buzzer
                )

    async def _renew(
        self,
        buzzer: PanelBuzzer,
        owner: str,
        tone: int,
        duration: float,
        wire_format: _BuzzerFormat,
    ) -> None:
        """Renew native finite playback and stop near the requested deadline."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        # Start early enough for the final fragment to apply near the deadline.
        transfer_lead = wire_format.transfer_lead
        stop_at = started + duration - transfer_lead
        next_refresh = started + wire_format.refresh_seconds - transfer_lead
        task = asyncio.current_task()
        try:
            while True:
                await asyncio.sleep(max(0, min(stop_at, next_refresh) - loop.time()))
                async with self._bridge.panel_command_lock(owner):
                    if self._playbacks.get(buzzer.id) is not task:
                        return
                    stopping = loop.time() >= stop_at
                    payload = (
                        wire_format.stop() if stopping else wire_format.play(tone, 255)
                    )
                    await self._send_multiframe_command(
                        buzzer.id, payload, inter_frame_delay=0.02
                    )
                    if stopping:
                        self._set_state(buzzer, False)
                        return
                # Do not burst missed refreshes after contention or loop stalls.
                next_refresh = loop.time() + wire_format.refresh_seconds - transfer_lead
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("Buzzer renewal failed for %s", buzzer.id)
            if self._playbacks.get(buzzer.id) is task:
                self._set_state(buzzer, None)
        finally:
            if self._playbacks.get(buzzer.id) is task:
                self._playbacks.pop(buzzer.id)

    def _cancel_playback(self, id: str) -> asyncio.Task[None] | None:
        if task := self._playbacks.pop(id, None):
            task.cancel()
            return task
        return None

    def _cancel_timer(self, id: str) -> None:
        if timer := self._timers.pop(id, None):
            timer.cancel()

    def _set_state(self, buzzer: PanelBuzzer, state: bool | None) -> None:
        buzzer.is_on = state
        self._notify_subscribers(EventType.RESOURCE_UPDATED, buzzer.id, buzzer)

    def _expired(self, buzzer: PanelBuzzer) -> None:
        """Predict finite playback ending; do not claim a received confirmation."""
        self._timers.pop(buzzer.id, None)
        self._set_state(buzzer, False)

    async def reset(self) -> None:
        """Cancel local predictions on disconnect without sending extra frames."""
        tasks = [self._cancel_playback(id) for id in list(self._playbacks)]
        if tasks:
            await asyncio.gather(
                *(task for task in tasks if task), return_exceptions=True
            )
        for buzzer in self:
            self._cancel_timer(buzzer.id)
            if buzzer.is_on is not None:
                self._set_state(buzzer, None)

    def close(self) -> None:
        """Cancel remaining expiry callbacks when disposing the controller."""
        for id in list(self._timers):
            self._cancel_timer(id)
        for id in list(self._playbacks):
            self._cancel_playback(id)
        super().close()
