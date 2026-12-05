"""Decode the observed legacy weather and redundant-supply broadcasts."""

from unittest.mock import AsyncMock

import can
import pytest
from pydantic import ValidationError

from aioampio import AmpioBridge
from aioampio.codec.ampio import AmpioCodec
from aioampio.codec.base import CANFrame
from aioampio.models.config import Config
from aioampio.models.sensor import Sensor


@pytest.mark.parametrize("value", [True, 0, -1, float("nan"), float("inf"), "0.1"])
def test_multiplier_validation(value: object) -> None:
    """Reject ambiguous or unusable scaling before starting a bridge."""
    with pytest.raises(ValidationError):
        Config.model_validate(
            {
                "devices": [
                    {
                        "can_id": 6881,
                        "model": 38,
                        "name": "RDN",
                        "sensors": [
                            {
                                "id": "voltage1",
                                "name": "V",
                                "states": ["s16b.1"],
                                "multiplier": value,
                            }
                        ],
                    }
                ]
            }
        )


def test_scaled_sensor_does_not_change_raw_payload() -> None:
    """Scale only the explicitly configured consumer and deduplicate results."""
    raw = {"value": 114}
    voltage = Sensor(id="v", device_class="voltage", multiplier=0.1)
    unchanged = Sensor(id="raw")
    assert voltage.update("s16b.1", raw)
    assert unchanged.update("s16b.1", raw)
    assert voltage.state == 11.4
    assert unchanged.state == 114
    assert raw == {"value": 114}
    assert voltage.unit_of_measurement == "V"
    assert not voltage.update("s16b.1", raw)
    assert not voltage.update("s16b.1", {"value": float("inf")})
    assert voltage.state == 11.4


async def test_real_broadcasts_through_resource_controllers() -> None:
    """Replay passive frames while mocking only physical transmission."""
    api = AmpioBridge(
        {
            "devices": [
                {
                    "can_id": 0x1AE1,
                    "model": 38,
                    "pcb": 2,
                    "name": "RDN",
                    "sensors": [
                        {
                            "id": f"voltage{n}",
                            "name": f"V{n}",
                            "states": [f"s16b.{n}"],
                            "device_class": "voltage",
                            "multiplier": 0.1,
                        }
                        for n in range(1, 8)
                    ],
                    "binary_sensors": [
                        {
                            "id": f"status{n}",
                            "name": f"S{n}",
                            "states": [f"binout.{n}"],
                            "device_class": "problem",
                        }
                        for n in range(1, 10)
                    ],
                },
                {
                    "can_id": 0x22E1,
                    "model": 34,
                    "pcb": 1,
                    "name": "METEO",
                    "binary_sensors": [
                        {
                            "id": "rain1",
                            "name": "Rain",
                            "states": ["meteo.1"],
                            "device_class": "moisture",
                        }
                    ],
                    "sensors": [
                        {
                            "id": f"measurement{n}",
                            "name": f"M{n}",
                            "states": [f"s16b10000.{n}"],
                            "device_class": cls,
                        }
                        for n, cls in enumerate(
                            ("temperature", "illuminance", "wind_speed"), 1
                        )
                    ],
                },
            ]
        },
        interface="virtual",
        channel="environment-test",
    )
    api.send = AsyncMock()
    await api.initialize()
    try:
        for address, payload in [
            (0x1AE1, "fe44720070007200"),
            (0x1AE1, "fe45710072007500"),
            (0x1AE1, "fe46750000000000"),
            (0x1AE1, "fe0f000000000000"),
            (0x22E1, "fe210b2810271027"),
            (0x22E1, "fe2600000000"),
        ]:
            await api._frame_processor.process(
                can.Message(
                    arbitration_id=address,
                    is_extended_id=True,
                    data=bytes.fromhex(payload),
                )
            )
        assert [s.state for s in api.sensors if s.owner == "00001ae1"] == [
            11.4,
            11.2,
            11.4,
            11.3,
            11.4,
            11.7,
            11.7,
        ]
        assert all(s.state is False for s in api.binary_sensors)
        weather = [s for s in api.sensors if s.owner == "000022e1"]
        assert [s.state for s in weather] == [25.1, 0, 0]
        assert [s.unit_of_measurement for s in weather] == ["°C", "lx", "km/h"]
        await api._frame_processor.process(
            can.Message(
                arbitration_id=0x1AE1,
                is_extended_id=True,
                data=b"\xfe\x0f" + (1 << 8).to_bytes(6, "little"),
            )
        )
        assert api.binary_sensors["00001ae1_status9"].state is True
        for payload, expected in [("fe2600010000", True), ("fe2600000000", False)]:
            await api._frame_processor.process(
                can.Message(
                    arbitration_id=0x22E1,
                    is_extended_id=True,
                    data=bytes.fromhex(payload),
                )
            )
            assert api.binary_sensors["000022e1_rain1"].state is expected
        api.send.assert_not_awaited()
    finally:
        await api.stop()


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("fe2600000000", False),
        ("fe2600010000", True),
        ("fe26ff000000", False),
        ("fe2600fe0000", False),
        ("fe2600ff0000", True),
        ("fe26", None),
        ("fe260001", None),
        ("fe26000100000000", None),
    ],
)
def test_legacy_rain_bit_from_vendor_dll(payload: str, expected: bool | None) -> None:
    """Bit 24 is rain; neighboring bits, truncation and radio RDS are not."""
    frame = CANFrame(can_id=0x22E1, data=memoryview(bytes.fromhex(payload)))
    messages = AmpioCodec().decode(frame)
    if expected is None:
        assert messages == []
    else:
        assert len(messages) == 1
        assert messages[0].topic == "000022e1.meteo.1"
        assert messages[0].payload == {"state": expected}
