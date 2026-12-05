import pytest

from aioampio.discovery.protocol import (
    Module,
    decode_identity,
    decode_info3,
    decode_name,
)


@pytest.mark.parametrize(
    "wire,generation",
    [
        ("0f1b2730020b0000", "legacy"),
        ("ee1b020b3027abcd", "new"),
    ],
)
def test_kb_identity_vectors(wire, generation):
    identity = decode_identity(0xA1B2C3, bytes.fromhex(wire))
    assert (identity.model, identity.software, identity.pcb, identity.protocol) == (
        27,
        10032,
        2,
        11,
    )
    assert identity.generation == generation
    result = Module(identity).to_dict()
    assert result["factory_id_hex"] == "00A1B2C3"
    assert result["effective_address_hex"] is None
    assert identity.unclassified_tail_hex == ("abcd" if generation == "new" else None)


@pytest.mark.parametrize(
    "sender,payload",
    [
        (-1, b"\x0f" * 8),
        (0x20000000, b"\x0f" * 8),
        (1, b""),
        (1, b"\x0f" * 5),
        (1, b"\xee" * 7),
        (1, b"\x0f" * 9),
        (1, b"\xfe" * 8),
    ],
)
def test_reject_invalid_identity(sender, payload):
    with pytest.raises(ValueError):
        decode_identity(sender, payload)


def test_name_decoding_preserves_legacy_polish():
    for encoding in ("utf-8", "cp1250"):
        name, detected = decode_name("Łazienka źółć".encode(encoding).ljust(36, b"\0"))
        assert name == "Łazienka źółć"
        assert detected == encoding
    assert decode_name(b"Sala\0junk".ljust(36, b"\xff"))[0] == "Sala"


def test_undecodable_name_is_explicit():
    assert decode_name(b"\x81".ljust(36, b"\0"))[1] == "cp1250-replacement"


def test_legacy_utf8_marker_is_not_part_of_the_name():
    payload = (b"\x01" + "Żaluzje 3".encode()).ljust(36, b"\0")
    assert decode_name(payload) == ("Żaluzje 3", "utf-8")
    assert decode_name((b"\x01\xff").ljust(36, b"\0"))[0] == ""
    assert decode_name((b"\x01\x81").ljust(36, b"\0"))[1] == "utf-8-replacement"


def test_info3_offsets_endianness_and_raw_preservation():
    raw = bytearray(48)
    raw[30:34] = (0x123456).to_bytes(4, "little")
    raw[36:43] = bytes([4, 8, 2, 3, 16, 99, 5])
    address, counts = decode_info3(raw)
    assert address == 0x123456
    assert list(counts.values()) == [4, 8, 2, 3, 16, 5]
    assert decode_info3(bytes(48))[0] is None
    raw[30:34] = bytes.fromhex("ffffffff")
    with pytest.raises(ValueError, match="29 bits"):
        decode_info3(raw)


@pytest.mark.parametrize(
    "decoder,payload",
    [
        (decode_name, bytes(35)),
        (decode_info3, bytes(47)),
    ],
)
def test_metadata_requires_exact_length(decoder, payload):
    with pytest.raises(ValueError):
        decoder(payload)
