from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager

import can
import pytest

from aioampio.discovery.protocol import CONTROLLER_ID
from aioampio.discovery.scanner import Scanner, ScanOptions, valid_frame


def frame(sender, data, **kwargs):
    return can.Message(arbitration_id=sender, data=data, is_extended_id=True, **kwargs)


def fragments(payload):
    return [
        bytes([0x0F, index // 6]) + payload[index : index + 6]
        for index in range(0, len(payload), 6)
    ]


@contextmanager
def simulated_bus(responder):
    """Use actual python-can queue transport and a separate module emulator."""
    channel = f"ampio-test-{uuid.uuid4()}"
    stop = threading.Event()
    errors = []
    with (
        can.Bus(interface="virtual", channel=channel, ignore_config=True) as client,
        can.Bus(interface="virtual", channel=channel, ignore_config=True) as peer,
    ):

        def serve():
            try:
                while not stop.is_set():
                    message = peer.recv(timeout=0.01)
                    if message is not None:
                        for reply in responder(message):
                            peer.send(reply)
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        try:
            yield client
        finally:
            stop.set()
            worker.join(timeout=2)
            assert not worker.is_alive()
            if errors:
                raise errors[0]


def fast_options(**kwargs):
    return ScanOptions(
        **{
            "rounds": 1,
            "quiet_timeout": 0.03,
            "scan_timeout": 0.15,
            "query_timeout": 0.05,
            "query_attempts": 1,
            **kwargs,
        }
    )


def test_virtual_bus_mixed_generations_and_correlated_metadata():
    requests = []
    name = "Łazienka".encode("cp1250").ljust(36, b"\0")
    info = bytearray(48)
    info[30:34] = (0x21E1).to_bytes(4, "little")
    info[36:43] = bytes([15, 2, 3, 4, 5, 0, 6])

    def respond(message):
        assert message.arbitration_id == CONTROLLER_ID
        assert message.is_extended_id and not message.is_fd
        assert message.dlc == len(message.data)
        data = bytes(message.data)
        requests.append(data)
        if data == b"\xef":
            return [frame(0xA1B2C3, bytes.fromhex("ee1b020b3027abcd"))]
        if data == b"\xff":
            return [
                # Changed legacy duplicate must not replace the newer identity.
                frame(0xA1B2C3, bytes.fromhex("0f08000101090000")),
                frame(0xB1, bytes.fromhex("0ffe000101090000")),
                frame(0xC1, b"\xfe" * 8),
                can.Message(arbitration_id=1, is_extended_id=False, data=b"\x0f" * 8),
            ]
        assert len(data) == 5 and data[4] in (1, 3)
        if int.from_bytes(data[:4], "big") != 0xA1B2C3:
            return []
        raw = name if data[4] == 1 else info
        return [frame(0xDEAD, b"\x0f\x00wrong!")] + [
            frame(0xA1B2C3, part) for part in fragments(raw)
        ]

    with simulated_bus(respond) as bus:
        result = Scanner(bus, fast_options()).run()
    assert len(result.modules) == 2
    old, modern = result.modules
    assert old.identity.model == 254
    assert old.to_dict()["model_name"] is None
    assert old.effective_address == old.identity.factory_id
    assert old.effective_address_source == "legacy-protocol-fallback"
    assert modern.identity.software == 10032
    assert modern.name == "Łazienka"
    assert modern.name_raw_hex == name.hex()
    assert modern.info3_raw_hex == info.hex()
    assert modern.effective_address == 0x21E1
    assert modern.counts["temperature_count"] == 6
    assert modern.counts["binary_inputs"] == 15
    assert len(modern.observations) == 2
    assert any("Conflicting" in warning for warning in modern.warnings)
    assert requests[:2] == [b"\xef", b"\xff"]
    assert len(requests) == 6


@pytest.mark.parametrize("protocol,fallback", [(9, True), (10, False), (23, False)])
def test_timeout_keeps_module_and_protocol_sensitive_fallback(protocol, fallback):
    def respond(message):
        if bytes(message.data) == b"\xff":
            return [frame(0x1234, bytes([15, 27, 0x27, 0x30, 2, protocol]))]
        return []

    with simulated_bus(respond) as bus:
        module = Scanner(bus, fast_options()).run().modules[0]
    assert module.effective_address == (0x1234 if fallback else None)
    assert module.name is None and module.counts is None
    assert any("Name query failed" in warning for warning in module.warnings)
    assert any("Info3 query failed" in warning for warning in module.warnings)


def test_bad_fragment_order_retries_whole_query():
    attempts = 0
    name = b"module".ljust(36, b"\0")

    def respond(message):
        nonlocal attempts
        data = bytes(message.data)
        if data == b"\xef":
            return [frame(0x1234, bytes.fromhex("ee1b020b30270000"))]
        if len(data) == 5 and data[-1] == 1:
            attempts += 1
            if attempts == 1:
                return [frame(0x1234, b"\x0f\x01broken")]
            return [frame(0x1234, chunk) for chunk in fragments(name)]
        return []

    with simulated_bus(respond) as bus:
        module = Scanner(bus, fast_options(query_attempts=2)).run().modules[0]
    assert attempts == 2 and module.name == "module"
    assert not any("Name query failed" in warning for warning in module.warnings)
    assert module.effective_address is None


def test_newer_identity_in_second_round_replaces_legacy():
    requests = 0

    def respond(message):
        nonlocal requests
        requests += 1
        if requests == 2:
            return [frame(42, bytes.fromhex("0f08000101090000"))]
        if requests == 3:
            return [frame(42, bytes.fromhex("ee1b020b3027abcd"))]
        return []

    with simulated_bus(respond) as bus:
        result = Scanner(bus, fast_options(rounds=2, enrich=False)).run()
    assert result.modules[0].identity.generation == "new"
    assert result.modules[0].identity.model == 27
    assert len(result.windows) == 4
    assert result.modules[0].name_raw_hex is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"is_error_frame": True},
        {"is_remote_frame": True},
        {"is_fd": True},
        {"dlc": 7},
    ],
)
def test_bad_frame_types_are_ignored(kwargs):
    assert not valid_frame(frame(1, b"\x0f" * 8, **kwargs))


def test_controller_echo_ignored():
    assert not valid_frame(frame(CONTROLLER_ID, b"\x0f" * 8))


def test_live_short_info3_fragments_preserve_slots_and_wire_bytes():
    # Captured read-only from an MSENS, protocol 22, via go-ampio-server.
    info_frames = [
        "0f00ab6200000080",
        "0f01000000000000",
        "0f02000000000000",
        "0f0300000004",
        "0f040000000000",
        "0f053d6f0000",
        "0f06000000002000",
        "0f07000000000000",
    ]

    def respond(message):
        data = bytes(message.data)
        if data == b"\xef":
            return [frame(0x6F3D, bytes.fromhex("ee2c03163f000000"))]
        if len(data) == 5:
            if data[4] == 1:
                # Empty/short name chunks also occupy fixed six-byte slots.
                return [frame(0x6F3D, b"\x0f\0Room")] + [
                    frame(0x6F3D, bytes([15, index])) for index in range(1, 6)
                ]
            return [frame(0x6F3D, bytes.fromhex(raw)) for raw in info_frames]
        return []

    with simulated_bus(respond) as bus:
        module = Scanner(bus, fast_options()).run().modules[0]
    assert module.name == "Room"
    assert module.effective_address == 0x6F3D
    assert module.counts == {
        "binary_inputs": 0,
        "binary_outputs": 0,
        "analog_inputs": 0,
        "analog_outputs": 0,
        "flags": 32,
        "temperature_count": 0,
    }
    assert module.info3_frames_hex == info_frames
    assert len(bytes.fromhex(module.info3_raw_hex)) == 48
    assert module.warnings == []


def test_live_traffic_without_discovery_is_distinguished_from_silence():
    def respond(message):
        return [frame(0x1F3E, b"\xfe\x80\0\0\0\0")]

    with simulated_bus(respond) as bus:
        result = Scanner(bus, fast_options(enrich=False)).run()
    assert result.modules == []
    assert all(window["frame_count"] == 1 for window in result.windows)
    assert result.windows[0]["observed_sender_ids_hex"] == ["00001F3E"]
    assert any("gateway receive path is working" in item for item in result.warnings)


def test_closed_gateway_is_not_an_idle_bus():
    class ClosedBus:
        is_open = False

        def recv(self, timeout):
            return None

    with pytest.raises(can.CanOperationError, match="connection closed"):
        Scanner(ClosedBus()).run()


def test_deadlines_ignore_noise_and_extend_on_valid_replies(monkeypatch):
    # Deterministic fake time proves timing semantics without timing-sensitive sleeps.
    now = [0.0]
    monkeypatch.setattr("aioampio.discovery.scanner.time.monotonic", lambda: now[0])

    class TimedBus:
        def __init__(self):
            self.events = []

        def send(self, message, timeout):
            self.events = [
                (now[0] + offset, frame(1, data))
                for offset, data in [
                    (0.08, bytes.fromhex("ee1b020b30270000")),
                    (0.16, bytes.fromhex("ee1b020b30270000")),
                    (0.24, b"\xfe" * 8),
                ]
            ]

        def recv(self, timeout):
            if self.events and self.events[0][0] <= now[0] + timeout:
                timestamp, message = self.events.pop(0)
                now[0] = timestamp
                return message
            now[0] += timeout
            return None

    bus = TimedBus()
    scanner = Scanner(bus, ScanOptions(quiet_timeout=0.1, scan_timeout=1))
    scanner._send(b"\xef")
    inventory = {}
    window = scanner._collect(inventory, "new", 0xEE)
    assert now[0] == pytest.approx(0.26)
    assert len(inventory) == 1
    assert window["reply_count"] == 2 and not window["limit_reached"]


def test_continuous_replies_hit_hard_limit(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("aioampio.discovery.scanner.time.monotonic", lambda: now[0])

    class BusyBus:
        def recv(self, timeout):
            now[0] += min(timeout, 0.01)
            return frame(1, bytes.fromhex("ee1b020b30270000"))

    scanner = Scanner(BusyBus(), ScanOptions(quiet_timeout=0.1, scan_timeout=0.2))
    result = scanner._collect({}, "new", 0xEE)
    assert now[0] == pytest.approx(0.2)
    assert result["limit_reached"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rounds": 0},
        {"query_attempts": 0},
        {"quiet_timeout": float("nan")},
        {"query_timeout": float("inf")},
        {"scan_timeout": -1},
        {"quiet_timeout": 2, "scan_timeout": 1},
    ],
)
def test_invalid_options(kwargs):
    with pytest.raises(ValueError):
        ScanOptions(**kwargs)
