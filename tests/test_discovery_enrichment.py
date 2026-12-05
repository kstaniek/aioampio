import json
from pathlib import Path

import pytest
from test_discovery_scanner import fast_options, frame, simulated_bus

from aioampio.discovery.protocol import (
    Module,
    PackedReply,
    decode_detail_info,
    decode_f22_name,
    decode_functions,
    decode_identity,
    f22_request,
)
from aioampio.discovery.scanner import Scanner

VECTORS = json.loads((Path(__file__).parent / "fixtures/f22-live.json").read_text())[
    "vectors"
]


def packed_frames(payload, pad=False):
    checksum = (0x2DD4 + sum(payload)) & 65535
    frames = [
        bytes([0x22, 0, (len(payload) + 5) // 6, len(payload)])
        + checksum.to_bytes(2, "little")
    ]
    for offset in range(0, len(payload), 6):
        chunk = payload[offset : offset + 6]
        if pad:
            chunk = chunk.ljust(6, b"\0")
        frames.append(bytes([0x22, offset // 6 + 1]) + chunk)
    return frames


@pytest.mark.parametrize("vector", VECTORS)
def test_captured_packed_vectors(vector):
    assembly = PackedReply()
    payload = None
    for wire in vector["frames_hex"]:
        payload = assembly.feed(bytes.fromhex(wire))
    assert payload.hex() == vector["payload_hex"]


@pytest.mark.parametrize("pad", [False, True])
def test_packed_padding_is_outside_checksum(pad):
    payload = b"\x03\x03\x01Room"
    assembly = PackedReply()
    for data in packed_frames(payload, pad):
        result = assembly.feed(data)
    assert result == payload
    assert PackedReply().feed(b"\x22\xff\x03\x03A") == b"\x03\x03A"


@pytest.mark.parametrize("fault", ["checksum", "sequence", "truncated", "count"])
def test_reject_corrupt_packed_reply(fault):
    frames = packed_frames(b"\x03\x03\x01A longer room name")
    if fault == "checksum":
        frames[0] = frames[0][:-1] + bytes([frames[0][-1] ^ 1])
    elif fault == "sequence":
        frames[1] = b"\x22\x02" + frames[1][2:]
    elif fault == "truncated":
        frames[1] = frames[1][:-1]
    else:
        frames[0] = frames[0][:2] + b"\x01" + frames[0][3:]
    assembly = PackedReply()
    with pytest.raises(ValueError):
        for data in frames:
            assembly.feed(data)


def test_modern_decoders_use_captured_offsets_and_encoding():
    detail = next(row for row in VECTORS if row["query_hex"] == "0302")
    result = decode_detail_info(bytes.fromhex(detail["payload_hex"]))
    assert result["effective_address"] == 0x1E5F
    assert (result["model"], result["software"], result["protocol"]) == (17, 11701, 23)
    assert result["counts"]["binary_outputs"] == 16
    assert result["counts"]["analog_outputs"] == 16
    assert decode_f22_name(b"\x03\x03\x01" + "Łazienka".encode())[0:2] == (
        "Łazienka",
        "utf-8",
    )
    assert decode_f22_name(b"\x03\x03" + "Łazienka".encode("cp1250"))[0:2] == (
        "Łazienka",
        "cp1250",
    )


def test_function_counts_are_unsigned_and_unknown_ids_survive():
    decoded = decode_functions(bytes([5, 0, 0, 2, 4, 0, 1, 200, 250, 255]))
    assert decoded == [
        {"id": 1, "name": "OUT_BIN", "count": 200},
        {"id": 250, "name": None, "count": 255},
    ]
    assert decode_functions(bytes([5, 0, 0, 2, 0, 0])) == []


@pytest.mark.parametrize(
    "payload",
    [
        bytes([5, 0, 1, 2, 0, 0]),
        bytes([5, 0, 0, 3, 0, 0]),
        bytes([5, 0, 0, 2, 1, 0, 1]),
        bytes([5, 0, 0, 2, 2, 0]),
        bytes([5, 0, 0, 2, 4, 0, 1, 2, 1, 3]),
    ],
)
def test_reject_invalid_function_lists(payload):
    with pytest.raises(ValueError):
        decode_functions(payload)


def test_modern_module_enrichment_is_correlated_and_preserves_wire_evidence():
    sender = 0x1E7E5
    module = Module(decode_identity(sender, bytes.fromhex("ee110817b52d0200")))
    module.warnings = [
        "Name query failed: old timeout",
        "Info3 query failed: old timeout",
    ]
    requests = []
    vectors = {
        bytes.fromhex(row["query_hex"]): row
        for row in VECTORS
        if row["factory_id_hex"] == f"{sender:08X}"
    }

    def respond(message):
        data = bytes(message.data)
        requests.append(data)
        assert data[:6] == sender.to_bytes(4, "big") + b"\x16\xff"
        query = data[6:]
        payload = bytes.fromhex(vectors[query]["payload_hex"])
        # A foreign sender and an unrelated response from the correct sender
        # must not be assigned to this read.
        return [frame(0x1234, b"\x22\xffBAD"), frame(sender, b"\x22\xff\x09\x10\0")] + [
            frame(sender, wire) for wire in packed_frames(payload)
        ]

    with simulated_bus(respond) as bus:
        result = Scanner(bus, fast_options()).enrich([module])
    assert result.modules == [module]
    assert module.name == "Kitchen 10 + Sofa 6"
    assert module.effective_address == 0x1E5F
    assert module.name_source == "f22-0303" and module.counts_source == "f22-0302"
    assert len(module.supported_functions) == 7
    assert module.warnings == []
    assert len(requests) == 3  # No EF/FF broadcasts, no legacy queries.
    assert len(module.metadata_queries) == 3
    assert (
        module.metadata_queries[0]["payload_hex"] == vectors[b"\x03\x03"]["payload_hex"]
    )


def test_checksum_failure_retries_without_accepting_bad_metadata():
    sender = 0x1234
    module = Module(decode_identity(sender, bytes.fromhex("ee1b020b30270000")))
    attempts = 0

    def respond(message):
        nonlocal attempts
        attempts += 1
        chunks = packed_frames(b"\x03\x03\x01Room")
        if attempts == 1:
            chunks[0] = chunks[0][:-1] + bytes([chunks[0][-1] ^ 1])
        return [frame(sender, part) for part in chunks]

    with simulated_bus(respond) as bus:
        payload, _ = Scanner(bus, fast_options(query_attempts=2))._query_packed(
            module, b"\x03\x03"
        )
    assert attempts == 2 and decode_f22_name(payload)[0] == "Room"
    assert "checksum" in module.metadata_queries[0]["error"]


@pytest.mark.parametrize("selector", [b"\xf0\0", b"\x05\x01", b"\x03", b"\x03\x03\0"])
def test_only_documented_metadata_read_selectors_can_be_built(selector):
    with pytest.raises(ValueError):
        f22_request(1, selector)


def test_failed_refresh_retains_snapshot_values_with_warning():
    module = Module(decode_identity(0x1234, bytes.fromhex("ee1b020b30270000")))
    module.name = "Previous name"
    module.counts = {"binary_inputs": 4}
    module.effective_address = 0x1234
    with simulated_bus(lambda message: []) as bus:
        Scanner(bus, fast_options()).enrich([module])
    assert module.name == "Previous name"
    assert module.counts == {"binary_inputs": 4}
    assert module.effective_address == 0x1234
    assert any("previous name retained" in item for item in module.warnings)
    assert any("previous metadata retained" in item for item in module.warnings)
