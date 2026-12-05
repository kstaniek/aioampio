"""Recovered wire layouts; see ampio-kb/docs/module-discovery.md (2026-12-02)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

CONTROLLER_ID = 0x0F000000
MAX_CAN_ID = 0x1FFFFFFF

# Catalogue labels only, not claims about supported actions or physical outputs.
MODEL_NAMES = {
    3: "MROL4S",
    4: "MREL8S",
    5: "MDIM",
    8: "M-DOT-4",
    10: "MSERVS",
    11: "M-DOT-9",
    12: "MRGBW",
    17: "MLED",
    22: "MRT16S",
    25: "MCOM",
    26: "MINOC4P",
    27: "M-DOT-15",
    32: "M-DOT-6",
    33: "M-DOT-2",
    34: "M-METEO",
    38: "M-RDN-5",
    44: "MSENS",
    49: "MWRC",
}

# Module function IDs, not outgoing F22 command selectors. Labels follow the
# reference project's Designer capability enum; unknown IDs remain numeric.
FUNCTION_NAMES = {
    1: "OUT_BIN",
    2: "OUT_ANALOG_U8",
    3: "FLAG_BIN",
    4: "FLAG_ANALOG_U8",
    5: "ROLLER",
    7: "BACKLIGHT_RGBW",
    8: "STATUSLIGHT_RGB",
    9: "BUZZER",
    13: "MRT",
    18: "FLAG_ANALOG_I16",
    19: "IN_BIN",
    20: "IN_ANALOG_U8",
    24: "OW",
    30: "RGBW",
    37: "FLAG_BIN_SIMPLE",
    46: "PIN",
    47: "KEY_LOCK",
    50: "LIC_CONFIG",
    52: "RTC_SUPPORT",
    55: "SEND_TIME",
    59: "MLED",
    61: "BR_ACTION_TAB",
    66: "CURVE_CNT",
    67: "OC_U8_CNT",
    70: "MODBUS1",
    71: "RS232_INT_SYS",
    78: "TYPE_CHANGE",
    79: "SATEL",
    81: "LED_WW_CNT",
    99: "GROUP",
    100: "LOGS",
}


def address_hex(address: int | None) -> str | None:
    """Format an optional CAN address as an eight-digit identifier."""
    return None if address is None else f"{address:08X}"


@dataclass(frozen=True)
class Identity:
    """Retain the basic discovery identity and original response bytes."""

    factory_id: int
    generation: str
    model: int
    software: int
    pcb: int
    protocol: int
    raw_hex: str
    unclassified_tail_hex: str | None = None


def decode_identity(sender: int, payload: bytes) -> Identity:
    """Decode only during a correlated basic discovery stage."""
    if not 0 <= sender <= MAX_CAN_ID:
        raise ValueError("Expected a 29-bit CAN factory identity")
    if 6 <= len(payload) <= 8 and payload[0] == 0x0F:
        return Identity(
            sender,
            "legacy",
            payload[1],
            int.from_bytes(payload[2:4], "big"),
            payload[4],
            payload[5],
            payload.hex(),
        )
    if len(payload) == 8 and payload[0] == 0xEE:
        return Identity(
            sender,
            "new",
            payload[1],
            int.from_bytes(payload[4:6], "little"),
            payload[2],
            payload[3],
            payload.hex(),
            payload[6:8].hex(),
        )
    raise ValueError("Invalid discovery marker or length")


def decode_name(payload: bytes) -> tuple[str, str]:
    """Preserve raw bytes at the caller; prefer UTF-8, then legacy CP1250."""
    if len(payload) != 36:
        raise ValueError("Expected a 36-byte module name")
    marked_utf8 = payload[0] < 10
    name_bytes = payload[1:] if marked_utf8 else payload
    text = name_bytes.split(b"\0", 1)[0].split(b"\xff", 1)[0].rstrip(b" ")
    try:
        return text.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        if marked_utf8:
            return text.decode("utf-8", errors="replace"), "utf-8-replacement"
        try:
            return text.decode("cp1250"), "cp1250"
        except UnicodeDecodeError:
            return text.decode("cp1250", errors="replace"), "cp1250-replacement"


def decode_info3(payload: bytes) -> tuple[int | None, dict[str, int]]:
    """Read the effective address and resource counts from legacy Info3."""
    if len(payload) != 48:
        raise ValueError("Expected a 48-byte Info3 block")
    address = int.from_bytes(payload[30:34], "little")
    if address > MAX_CAN_ID:
        raise ValueError(f"Info3 effective address {address:08X} exceeds 29 bits")
    counts = {
        name: payload[offset]
        for name, offset in {
            "binary_inputs": 36,
            "binary_outputs": 37,
            "analog_inputs": 38,
            "analog_outputs": 39,
            "flags": 40,
            "temperature_count": 42,
        }.items()
    }
    return address or None, counts


def f22_request(destination: int, query: bytes) -> bytes:
    """Use the vendor compact envelope for two-byte metadata selectors."""
    if not 0 <= destination <= MAX_CAN_ID or len(query) != 2:
        raise ValueError("Expected a 29-bit destination and two-byte query")
    if query not in (b"\x03\x02", b"\x03\x03", b"\x05\x00"):
        raise ValueError("Unsupported metadata read selector")
    return destination.to_bytes(4, "big") + b"\x16\xff" + query


def f22_read_requests(destination: int, query: bytes) -> list[bytes]:
    """Build only the three supported identification/metadata selectors."""
    return [f22_request(destination, query)]


class UnsupportedFlashRead(ValueError):
    """The module answered a flash request with only its region selector."""


class PackedReply:
    """Assemble an ordered 22-hex response from one correlated sender."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.length = 0
        self.chunks = 0
        self.checksum = 0

    def feed(self, frame: bytes) -> bytes | None:
        """Validate the next fragment and return a complete checked payload."""
        if not 2 <= len(frame) <= 8 or frame[0] != 0x22:
            raise ValueError("Invalid packed response frame")
        if not self.frames:
            if frame[1] == 0xFF and len(frame) >= 3:
                self.frames.append(frame)
                return frame[2:]
            if len(frame) != 6 or frame[1] != 0:
                raise ValueError("Expected a six-byte packed header")
            self.chunks, self.length = frame[2:4]
            if not self.length or self.chunks != (self.length + 5) // 6:
                raise ValueError("Invalid packed response length/count")
            self.checksum = int.from_bytes(frame[4:6], "little")
            self.frames.append(frame)
            return None
        sequence = len(self.frames)
        if frame[1] != sequence or sequence > self.chunks:
            raise ValueError("Invalid packed response sequence")
        needed = min(6, self.length - (sequence - 1) * 6)
        if len(frame) < needed + 2:
            raise ValueError("Truncated packed response fragment")
        self.frames.append(frame)
        if sequence < self.chunks:
            return None
        payload = b"".join(part[2:] for part in self.frames[1:])[: self.length]
        if (0x2DD4 + sum(payload)) & 0xFFFF != self.checksum:
            raise ValueError("Packed response checksum mismatch")
        return payload


def decode_f22_name(payload: bytes) -> tuple[str, str, bytes]:
    """Decode a correlated F22 name while preserving its raw bytes."""
    if not payload.startswith(b"\x03\x03") or len(payload) < 3:
        raise ValueError("Invalid F22 name response")
    raw = payload[2:]
    utf8 = raw[0] < 10  # Encoding marker recovered from SHM's name consumer.
    text = raw[1:] if utf8 else raw
    text = text.split(b"\0", 1)[0].split(b"\xff", 1)[0].rstrip(b" ")
    encoding = "utf-8" if utf8 else "cp1250"
    try:
        return text.decode(encoding), encoding, raw
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid {encoding} name bytes") from exc


def decode_detail_info(payload: bytes) -> dict:
    """SHM 03 02 consumer offsets, excluding its four-byte sender prefix."""
    if len(payload) < 35 or payload[:3] != b"\x03\x02\0":
        raise ValueError("Invalid F22 detail response or failure status")
    address = int.from_bytes(payload[10:14], "little")
    if address > MAX_CAN_ID:
        raise ValueError("F22 effective address exceeds 29 bits")
    return {
        "model": payload[3],
        "pcb": payload[4],
        "software": int.from_bytes(payload[5:7], "little"),
        "protocol": payload[7],
        "effective_address": address or None,
        "effective_address_hex": address_hex(address or None),
        "counts": {
            name: payload[offset]
            for name, offset in {
                "binary_inputs": 14,
                "binary_outputs": 15,
                "analog_inputs": 16,
                "analog_outputs": 17,
                "flags": 18,
                "temperature_count": 20,
                "analog_flags": 34,
            }.items()
        },
    }


def decode_functions(payload: bytes) -> list[dict]:
    """Validate and decode the module function-count table."""
    if len(payload) < 6 or payload[:3] != b"\x05\0\0":
        raise ValueError("Invalid function-count response or failure status")
    if payload[3] != 2:
        raise ValueError("Unsupported function-count element size")
    length = int.from_bytes(payload[4:6], "little")
    if length != len(payload) - 6 or length % 2:
        raise ValueError("Invalid function-count data length")
    functions = []
    seen = set()
    for offset in range(6, len(payload), 2):
        function_id, count = payload[offset : offset + 2]
        if function_id in seen:
            raise ValueError("Duplicate function ID")
        seen.add(function_id)
        functions.append(
            {"id": function_id, "name": FUNCTION_NAMES.get(function_id), "count": count}
        )
    return functions


@dataclass
class Module:
    """Preserve discovered identity, metadata provenance, and read diagnostics."""

    # This record mirrors independent optional wire metadata fields.
    # pylint: disable=too-many-instance-attributes
    identity: Identity
    observations: list[Identity] = field(default_factory=list)
    effective_address: int | None = None
    effective_address_source: str | None = None
    name: str | None = None
    name_encoding: str | None = None
    name_source: str | None = None
    name_raw_hex: str | None = None
    info3_raw_hex: str | None = None
    name_frames_hex: list[str] | None = None
    info3_frames_hex: list[str] | None = None
    counts: dict[str, int] | None = None
    counts_source: str | None = None
    detail_info: dict | None = None
    supported_functions: list[dict] | None = None
    metadata_queries: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Return module metadata with consistent hexadecimal address labels."""
        result = asdict(self)
        identity = result.pop("identity")
        result.update(identity)
        result["factory_id_hex"] = address_hex(self.identity.factory_id)
        result["model_name"] = MODEL_NAMES.get(self.identity.model)
        result["effective_address_hex"] = address_hex(self.effective_address)
        return result
