"""Serialized CAN discovery and correlated legacy metadata reads."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import can

from .protocol import (
    CONTROLLER_ID,
    MAX_CAN_ID,
    Module,
    PackedReply,
    UnsupportedFlashRead,
    decode_detail_info,
    decode_f22_name,
    decode_functions,
    decode_identity,
    decode_info3,
    decode_name,
    f22_read_requests,
)


@dataclass(frozen=True)
class ScanOptions:
    """Bound scan duration, retries, and read-only metadata enrichment."""

    rounds: int = 2
    quiet_timeout: float = 1.0
    scan_timeout: float = 5.0
    query_timeout: float = 1.0
    query_attempts: int = 2
    enrich: bool = True
    conditions: bool = False

    def __post_init__(self) -> None:
        if self.rounds < 1 or self.query_attempts < 1:
            raise ValueError("Round and attempt counts must be positive")
        if self.conditions:
            raise ValueError("Only identification and metadata discovery is supported")
        for value in (self.quiet_timeout, self.scan_timeout, self.query_timeout):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("Timeouts must be finite and positive")
        if self.scan_timeout < self.quiet_timeout:
            raise ValueError("Scan timeout must be at least the quiet timeout")


@dataclass
class ScanResult:
    """Collect module metadata, observation windows, and scan warnings."""

    started_at: str
    modules: list[Module] = field(default_factory=list)
    windows: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict:
        """Return the versioned discovery document."""
        document = {
            "schema_version": 1,
            "source": "direct-can-scan",
            "started_at": self.started_at,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "module_count": len(self.modules),
            "modules": [module.to_dict() for module in self.modules],
            "windows": self.windows,
            "warnings": self.warnings,
        }
        return document


def valid_frame(message: can.Message) -> bool:
    """Accept complete classic extended CAN frames from module senders."""
    return (
        message.is_extended_id
        and not message.is_error_frame
        and not message.is_remote_frame
        and not message.is_fd
        and message.dlc == len(message.data)
        and len(message.data) <= 8
        and 0 <= message.arbitration_id <= MAX_CAN_ID
        and message.arbitration_id != CONTROLLER_ID
    )


class Scanner:
    """Own the bus reader exclusively while running a scan.

    There are no transaction IDs in legacy replies. Do not share discovery
    stages with another scanner or metadata requester on the installation.
    """

    def __init__(
        self,
        bus: can.BusABC,
        options: ScanOptions | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.bus = bus
        self.options = options or ScanOptions()
        self.progress = progress or (lambda _: None)

    def run(self) -> ScanResult:
        """Identify modules and optionally read their metadata sequentially."""
        started = time.monotonic()
        result = ScanResult(datetime.now(UTC).isoformat())
        inventory: dict[int, Module] = {}
        for round_number in range(1, self.options.rounds + 1):
            for generation, request, marker in (
                ("new", 0xEF, 0xEE),
                ("legacy", 0xFF, 0x0F),
            ):
                self.progress(
                    f"Scan {round_number}/{self.options.rounds}: {generation}"
                )
                self._drain()
                self._send(bytes([request]))
                window = self._collect(inventory, generation, marker)
                result.windows.append({"round": round_number, **window})
                self.progress(
                    f"  {window['reply_count']} discovery replies, "
                    f"{len(inventory)} modules, {window['frame_count']} CAN frames"
                )
                if window["limit_reached"]:
                    result.warnings.append(
                        f"{generation} scan round {round_number} "
                        "reached its time limit; "
                        "more replies may have been pending"
                    )

        result.modules = [inventory[key] for key in sorted(inventory)]
        observed = {
            sender
            for window in result.windows
            for sender in window["observed_sender_ids_hex"]
        }
        if observed and not result.modules:
            result.warnings.append(
                f"CAN traffic received from {len(observed)} sender IDs, but no "
                "valid discovery replies; the gateway receive path is working"
            )
        if self.options.enrich:
            for module in result.modules:
                self._enrich(module)
        result.elapsed_seconds = time.monotonic() - started
        return result

    def enrich(self, modules: list[Module]) -> ScanResult:
        """Refresh metadata for an existing inventory without broadcasting a scan."""
        started = time.monotonic()
        result = ScanResult(datetime.now(UTC).isoformat(), modules=modules)
        for module in modules:
            if self.options.enrich:
                self._enrich(module)
        result.elapsed_seconds = time.monotonic() - started
        return result

    def _send(self, payload: bytes) -> None:
        self.bus.send(
            can.Message(
                arbitration_id=CONTROLLER_ID,
                is_extended_id=True,
                is_fd=False,
                data=payload,
                check=True,
            ),
            timeout=self.options.query_timeout,
        )

    def _drain(self) -> None:
        """Discard queued traffic for a bounded settling interval before a stage."""
        deadline = time.monotonic() + 0.05
        while (remaining := deadline - time.monotonic()) > 0:
            self._recv(remaining)

    def _recv(self, timeout: float) -> can.Message | None:
        message = self.bus.recv(timeout=timeout)
        if message is None:
            # Some backends return None on peer EOF as well as on idle timeout.
            if getattr(self.bus, "is_open", None) is False:
                raise can.CanOperationError("CAN gateway connection closed")
            try:
                descriptor = self.bus.fileno()
            except (AttributeError, NotImplementedError):
                pass  # Virtual and several hardware backends have no descriptor.
            else:
                if descriptor is None or descriptor < 0:
                    raise can.CanOperationError("CAN transport closed")
        return message

    def _collect(self, inventory: dict[int, Module], generation: str, marker: int):
        # Track the bounded observation window and correlated module identities.
        # pylint: disable=too-many-locals
        started = time.monotonic()
        hard_deadline = started + self.options.scan_timeout
        idle_deadline = started + self.options.quiet_timeout
        replies = 0
        frame_count = 0
        observed = set()
        while (remaining := min(hard_deadline, idle_deadline) - time.monotonic()) > 0:
            message = self._recv(remaining)
            if message is None or not valid_frame(message):
                continue
            frame_count += 1
            observed.add(f"{message.arbitration_id:08X}")
            data = bytes(message.data)
            if not data or data[0] != marker:
                continue
            try:
                identity = decode_identity(message.arbitration_id, data)
            except ValueError:
                continue
            replies += 1
            idle_deadline = time.monotonic() + self.options.quiet_timeout
            module = inventory.get(identity.factory_id)
            if module is None:
                module = inventory[identity.factory_id] = Module(identity)
            elif (
                identity.model,
                identity.software,
                identity.pcb,
                identity.protocol,
            ) != (
                module.identity.model,
                module.identity.software,
                module.identity.pcb,
                module.identity.protocol,
            ):
                warning = (
                    "Conflicting basic identity replies; newer generation preferred"
                )
                if warning not in module.warnings:
                    module.warnings.append(warning)
            if identity.generation == "new" and module.identity.generation != "new":
                module.identity = identity
            if identity not in module.observations:
                module.observations.append(identity)
        return {
            "generation": generation,
            "reply_count": replies,
            "frame_count": frame_count,
            "observed_sender_ids_hex": sorted(observed),
            "limit_reached": time.monotonic() >= hard_deadline,
        }

    def _query(self, sender: int, command: int, count: int) -> tuple[bytes, list[str]]:
        last_error = "no response"
        for _ in range(self.options.query_attempts):
            self._drain()
            self._send(sender.to_bytes(4, "big") + bytes([command]))
            deadline = time.monotonic() + self.options.query_timeout
            chunks: list[bytes] = []
            wire_frames: list[str] = []
            while (remaining := deadline - time.monotonic()) > 0:
                message = self._recv(remaining)
                if (
                    message is None
                    or not valid_frame(message)
                    or message.arbitration_id != sender
                ):
                    continue
                data = bytes(message.data)
                if not data or data[0] != 0x0F:
                    continue
                if len(data) < 2 or data[1] != len(chunks):
                    last_error = "invalid fragment length or sequence"
                    break
                # Live modules can omit trailing zero bytes within a fixed
                # six-byte slot. Preserve the actual frame before zero-filling.
                wire_frames.append(data.hex())
                chunks.append(data[2:].ljust(6, b"\0"))
                if len(chunks) == count:
                    return b"".join(chunks), wire_frames
            else:
                last_error = f"timeout after {len(chunks)}/{count} fragments"
        raise ValueError(last_error)

    def _enrich(self, module: Module) -> None:
        sender = module.identity.factory_id
        self.progress(f"Read metadata: {sender:08X}")
        errors = []
        modern_name = False
        modern_detail = False
        if module.identity.protocol >= 21:
            try:
                payload, frames = self._query_packed(module, b"\x03\x03")
                module.name, module.name_encoding, raw = decode_f22_name(payload)
                module.name_raw_hex = raw.hex()
                module.name_frames_hex = frames
                module.name_source = "f22-0303"
                modern_name = True
            except ValueError as exc:
                errors.append(f"F22 name: {exc}")
            try:
                payload, _ = self._query_packed(module, b"\x03\x02")
                detail = decode_detail_info(payload)
                if any(
                    detail[key] != getattr(module.identity, key)
                    for key in ("model", "pcb", "software", "protocol")
                ):
                    raise ValueError(
                        "Detail identity conflicts with discovery identity"
                    )
                module.detail_info = detail
                module.effective_address = detail["effective_address"]
                module.effective_address_source = (
                    "f22-0302" if module.effective_address is not None else None
                )
                module.counts = detail["counts"]
                module.counts_source = "f22-0302"
                modern_detail = True
            except ValueError as exc:
                errors.append(f"F22 detail: {exc}")
            if module.identity.protocol >= 23:
                try:
                    payload, _ = self._query_packed(module, b"\x05\0")
                    module.supported_functions = decode_functions(payload)
                except ValueError as exc:
                    errors.append(f"Function-count query failed: {exc}")
        # Older modules and newer modules without the F22 read API retain the
        # recovered legacy path. A complete existing value survives a failed read.
        if not modern_name:
            self._legacy_name(module, errors)
        if not modern_detail:
            self._legacy_info(module, errors)
        module.warnings = [
            item
            for item in module.warnings
            if not (
                (module.name is not None and item.startswith("Name query failed:"))
                or (
                    module.effective_address is not None
                    and module.counts is not None
                    and item.startswith("Info3 query failed:")
                )
                or (
                    module.supported_functions is not None
                    and item.startswith("Function-count query failed:")
                )
            )
        ]
        for error in errors:
            if error.startswith("F22"):
                # Fallback success is routine compatibility behavior; failed
                # F22 transactions remain inspectable in metadata_queries.
                continue
            if error not in module.warnings:
                module.warnings.append(error)

    def _legacy_name(self, module: Module, errors: list[str]) -> None:
        try:
            raw, frames = self._query(module.identity.factory_id, 0x01, 6)
            name, encoding = decode_name(raw)
            module.name, module.name_encoding = name, encoding
            module.name_frames_hex = frames
            module.name_raw_hex = raw.hex()
            module.name_source = "legacy-01"
            if module.name_encoding.endswith("-replacement"):
                module.warnings.append(
                    "Name contains undecodable bytes; raw bytes retained"
                )
        except ValueError as exc:
            suffix = "; previous name retained" if module.name is not None else ""
            errors.append(f"Name query failed: {exc}{suffix}")

    def _legacy_info(self, module: Module, errors: list[str]) -> None:
        sender = module.identity.factory_id
        try:
            raw, frames = self._query(sender, 0x03, 8)
            address, counts = decode_info3(raw)
            module.info3_frames_hex = frames
            module.info3_raw_hex = raw.hex()
            module.effective_address, module.counts = address, counts
            module.counts_source = "legacy-info3"
            if module.effective_address is not None:
                module.effective_address_source = "info3"
            else:
                module.warnings.append("Info3 reports an unresolved effective address")
        except ValueError as exc:
            suffix = "; previous metadata retained" if module.counts is not None else ""
            errors.append(f"Info3 query failed: {exc}{suffix}")
            if module.identity.protocol <= 9:
                module.effective_address = sender
                module.effective_address_source = "legacy-protocol-fallback"
                module.warnings.append("Effective address assumed equal to factory ID")

    def _query_packed(
        self,
        module: Module,
        query: bytes,
        matches: Callable[[bytes], bool] | None = None,
    ) -> tuple[bytes, list[str]]:
        # Keep retry, frame correlation, and fragment assembly in one transaction.
        # pylint: disable=too-many-locals,too-many-branches
        last_error = "no response"
        for _ in range(self.options.query_attempts):
            self._drain()
            record = {"query_hex": query.hex(), "frames_hex": []}
            module.metadata_queries.append(record)
            requests = f22_read_requests(module.identity.factory_id, query)
            record["request_frames_hex"] = [frame.hex() for frame in requests]
            for index, request in enumerate(requests):
                if index:
                    time.sleep(0.02)
                self._send(request)
            deadline = time.monotonic() + self.options.query_timeout
            assembly = PackedReply()
            while (remaining := deadline - time.monotonic()) > 0:
                message = self._recv(remaining)
                if (
                    message is None
                    or not valid_frame(message)
                    or message.arbitration_id != module.identity.factory_id
                ):
                    continue
                data = bytes(message.data)
                if not data or data[0] != 0x22:
                    continue
                if len(data) < 2:
                    continue
                if not assembly.frames and data[1] not in (0, 0xFF):
                    continue  # Tail of an earlier unrelated packed response.
                record["frames_hex"].append(data.hex())
                try:
                    payload = assembly.feed(data)
                except ValueError as exc:
                    last_error = str(exc)
                    break
                if payload is None:
                    continue
                if query[0] in (12, 13) and payload == query[:1]:
                    last_error = (
                        "Module returned only the flash region "
                        "(unsupported read selector)"
                    )
                    record.update(payload_hex=payload.hex(), error=last_error)
                    raise UnsupportedFlashRead(last_error)
                if payload[:2] != query[:2] or (matches and not matches(payload)):
                    assembly = PackedReply()
                    continue
                record["payload_hex"] = payload.hex()
                return payload, [frame.hex() for frame in assembly.frames]
            else:
                last_error = "timeout waiting for packed response"
            record["error"] = last_error
        raise ValueError(last_error)
