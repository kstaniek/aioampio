"""Experimental virtual CAN devices: snapshots out, addressed requests in.

These devices do not run native rules. Register their capabilities in Designer
and let the consumer implement received requests, then publish actual feedback.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import math
from time import monotonic
from typing import TYPE_CHECKING, Callable, Sequence

if TYPE_CHECKING:
    import can
    from .bridge import AmpioBridge

VIRTUAL_CAN_ID_MIN = 0x11001000
VIRTUAL_CAN_ID_MAX = 0x11001FFF
MAX_BINARY_CHANNELS = 24
MAX_TEMPERATURE_CHANNELS = 6
FRAGMENT_TIMEOUT = 2.0
MAX_TRANSFERS = 64


def _integer(value: int, minimum: int, maximum: int, name: str) -> int:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not minimum <= value <= maximum
    ):
        raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
    return value


@dataclass(frozen=True, slots=True)
class VirtualDevice:
    """One independent virtual address and its declared channel counts."""

    can_id: int
    inputs: int = 0
    outputs: int = 0
    temperatures: int = 0
    writable_outputs: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        """Use the Designer virtual-address range and bounded one-based slots."""
        _integer(self.can_id, VIRTUAL_CAN_ID_MIN, VIRTUAL_CAN_ID_MAX, "Virtual CAN ID")
        _integer(self.inputs, 0, MAX_BINARY_CHANNELS, "Input count")
        _integer(self.outputs, 0, MAX_BINARY_CHANNELS, "Output count")
        _integer(self.temperatures, 0, MAX_TEMPERATURE_CHANNELS, "Temperature count")
        if not (self.inputs or self.outputs or self.temperatures):
            raise ValueError("A virtual device needs at least one channel")
        if not isinstance(self.writable_outputs, tuple):
            raise ValueError("Writable output numbers must be a tuple")
        for channel in self.writable_outputs:
            _integer(channel, 1, self.outputs, "Writable output")
        if len(set(self.writable_outputs)) != len(self.writable_outputs):
            raise ValueError("Duplicate writable output")


@dataclass(frozen=True, slots=True)
class VirtualCommand:
    """A request, never evidence that an external device has changed state."""

    can_id: int
    channel: int
    action: str
    source_can_id: int


def encode_virtual_binary(inputs: Sequence[bool], outputs: Sequence[bool]) -> bytes:
    """Encode FE0F: 24 input bits followed by 24 output bits, both little-endian."""
    if len(inputs) > MAX_BINARY_CHANNELS or len(outputs) > MAX_BINARY_CHANNELS:
        raise ValueError("At most 24 binary inputs and outputs are supported")
    if any(not isinstance(value, bool) for value in (*inputs, *outputs)):
        raise ValueError("Binary channel values must be booleans")

    def bits(values: Sequence[bool]) -> int:
        return sum(1 << index for index, value in enumerate(values) if value)

    return (
        b"\xfe\x0f"
        + bits(inputs).to_bytes(3, "little")
        + bits(outputs).to_bytes(3, "little")
    )


def encode_virtual_temperatures(values: Sequence[float]) -> tuple[bytes, ...]:
    """Encode native temperature channels 1..6, not generic FE21 numeric values."""
    if not 1 <= len(values) <= MAX_TEMPERATURE_CHANNELS:
        raise ValueError("Supply between one and six temperatures")
    encoded = []
    for value in values:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("Temperature must be a finite number")
        if not -99.9 <= value <= 6453.5:
            raise ValueError("Temperature is outside the native CAN range")
        raw = int(
            (Decimal(str(value)) * 10 + 1000).quantize(
                Decimal(1), rounding=ROUND_HALF_UP
            )
        )
        encoded.append(raw.to_bytes(2, "little"))
    return tuple(
        bytes((0xFE, 0x06 + offset // 3)) + b"".join(encoded[offset : offset + 3])
        for offset in range(0, len(encoded), 3)
    )


@dataclass(slots=True)
class _Transfer:
    deadline: float
    count: int
    checksum: int
    next_sequence: int
    data: bytearray


class VirtualDevices:
    """Use the bridge transport without introducing a second CAN connection."""

    def __init__(self, bridge: AmpioBridge, update_filters: Callable[[], None]) -> None:
        self._bridge = bridge
        self._update_filters = update_filters
        self._devices: dict[int, VirtualDevice] = {}
        self._listeners: dict[object, Callable[[VirtualCommand], None]] = {}
        self._transfers: dict[tuple[int, int], _Transfer] = {}

    def validate_addresses(self) -> None:
        """Recheck addresses after physical configuration has been initialized."""
        if set(self._devices) & self._bridge._whitelist:  # pylint: disable=protected-access
            raise ValueError("A virtual CAN ID belongs to a configured physical module")

    @property
    def listening(self) -> bool:
        """Addressed commands use the controller's CAN ID, not their destination."""
        return bool(self._listeners) and any(
            d.writable_outputs for d in self._devices.values()
        )

    def configure(self, devices: Sequence[VirtualDevice]) -> None:
        """Validate the entire replacement atomically; configuration sends nothing."""
        if len(devices) > 64 or any(not isinstance(d, VirtualDevice) for d in devices):
            raise ValueError("Supply at most 64 VirtualDevice definitions")
        replacement = {d.can_id: d for d in devices}
        if len(replacement) != len(devices):
            raise ValueError("Duplicate virtual CAN ID")
        if set(replacement) & self._bridge._whitelist:  # pylint: disable=protected-access
            raise ValueError("A virtual CAN ID belongs to a configured physical module")
        self._devices = replacement
        self.reset()
        self._update_filters()

    def subscribe(
        self, callback: Callable[[VirtualCommand], None]
    ) -> Callable[[], None]:
        """Receive explicit requests once, with no replay or optimistic feedback."""
        if not callable(callback):
            raise TypeError("Virtual command callback must be callable")
        token = object()
        self._listeners[token] = callback
        self._update_filters()

        def unsubscribe() -> None:
            self._listeners.pop(token, None)
            self.reset()
            self._update_filters()

        return unsubscribe

    def reset(self) -> None:
        """Discard partial commands at every connection boundary."""
        self._transfers.clear()

    async def publish_binary(
        self, can_id: int, inputs: Sequence[bool], outputs: Sequence[bool]
    ) -> None:
        """Publish a complete valid snapshot; never invent missing channel values."""
        device = self._devices[can_id]
        if (
            len(inputs) != device.inputs
            or len(outputs) != device.outputs
            or not (inputs or outputs)
        ):
            raise ValueError("Binary values do not match the declared channel counts")
        await self._bridge.send(can_id, encode_virtual_binary(inputs, outputs))

    async def publish_temperatures(self, can_id: int, values: Sequence[float]) -> None:
        """Validate all temperatures before sending any frame."""
        if len(values) != self._devices[can_id].temperatures:
            raise ValueError("Temperature values do not match the declared count")
        frames = encode_virtual_temperatures(values)
        for frame in frames:
            await self._bridge.send(can_id, frame)

    def _payload(self, source: int, destination: int, payload: bytes) -> bytes | None:
        """Reassemble one sender/destination stream with bounded memory and time."""
        now = monotonic()
        self._transfers = {
            key: item for key, item in self._transfers.items() if item.deadline > now
        }
        key = (source, destination)
        if payload[0] != 0x16:
            self._transfers.pop(key, None)
            return payload
        if len(payload) < 3:
            self._transfers.pop(key, None)
            return None
        sequence = payload[1]
        if sequence == 0:
            self._transfers.pop(key, None)
            if (
                len(payload) == 4
                and 1 <= payload[2] <= 32
                and len(self._transfers) < MAX_TRANSFERS
            ):
                self._transfers[key] = _Transfer(
                    now + FRAGMENT_TIMEOUT, payload[2], payload[3], 1, bytearray()
                )
            return None
        if sequence == 255:
            self._transfers.pop(key, None)
            return payload[2:]
        return self._continue_transfer(key, payload)

    def _continue_transfer(self, key: tuple[int, int], payload: bytes) -> bytes | None:
        """Only complete, ordered fragments with the correct checksum can execute."""
        transfer = self._transfers.get(key)
        if transfer is None:
            return None
        sequence = payload[1]
        if sequence != transfer.next_sequence or (
            sequence < transfer.count and len(payload) != 4
        ):
            self._transfers.pop(key, None)
            return None
        transfer.data.extend(payload[2:])
        transfer.next_sequence += 1
        if sequence < transfer.count:
            return None
        self._transfers.pop(key, None)
        if sum(transfer.data) & 255 != transfer.checksum:
            return None
        return bytes(transfer.data)

    @staticmethod
    def _requests(payload: bytes) -> list[tuple[int, str]]:
        """Decode only researched ON/OFF/toggle commands, not arbitrary actions."""
        if len(payload) == 4 and payload[:2] == b"\x30\xf9" and payload[2] in (0, 1, 2):
            return [(payload[3] + 1, ("off", "on", "toggle")[payload[2]])]
        if (
            len(payload) in (3, 4)
            and payload[0] == 0x15
            and payload[1] in (0, 255)
            and (len(payload) == 3 or payload[3] == 0)
        ):
            return [(payload[2] + 1, "on" if payload[1] else "off")]
        if len(payload) == 4 and payload[0] == 0x14 and payload[1] in (0, 255):
            mask = int.from_bytes(payload[2:], "little")
            return [
                (n + 1, "on" if payload[1] else "off")
                for n in range(16)
                if mask & (1 << n)
            ]
        return []

    def receive(self, message: can.Message) -> bool:
        """Dispatch addressed requests only for explicitly writable virtual slots."""
        if not self.listening or not message.is_extended_id or message.is_fd:
            return False
        if (
            message.is_remote_frame
            or message.is_error_frame
            or message.dlc != len(message.data)
            or not 0 <= message.arbitration_id <= 0x1FFFFFFF
        ):
            return False
        data = bytes(message.data)
        if not 5 <= len(data) <= 8:
            return False
        destination = int.from_bytes(data[:4], "big")
        device = self._devices.get(destination)
        if (
            device is None
            or not device.writable_outputs
            or message.arbitration_id in self._devices
        ):
            return False
        payload = self._payload(message.arbitration_id, destination, data[4:])
        requests = self._requests(payload) if payload else []
        # Reject a mask touching any undeclared/read-only output atomically.
        if not requests or any(
            channel not in device.writable_outputs for channel, _ in requests
        ):
            return True
        self._dispatch(destination, message.arbitration_id, requests)
        return True

    def _dispatch(
        self, destination: int, source: int, requests: list[tuple[int, str]]
    ) -> None:
        """Isolate consumer failures without creating confirmation broadcasts."""
        for channel, action in requests:
            request = VirtualCommand(destination, channel, action, source)
            for callback in list(self._listeners.values()):
                try:
                    callback(request)
                except Exception:  # pylint: disable=broad-exception-caught
                    self._bridge.logger.exception("Virtual command subscriber failed")
