"""Ampio communication library."""

from .bridge import AmpioBridge
from .discovery import ScanOptions as DiscoveryOptions
from .discovery import Scanner as DiscoveryScanner
from .exceptions import AmpioTransmissionError
from .native_events import NativeEvent, NativeEvents, encode_native_event
from .mqtt import MqttBus, validate_mqtt_topic

from .virtual_devices import (
    VirtualDevice,
    VirtualCommand,
    encode_virtual_binary,
    encode_virtual_temperatures,
)


__all__ = [
    "NativeEvent",
    "VirtualDevice",
    "VirtualCommand",
    "encode_virtual_binary",
    "encode_virtual_temperatures",
    "NativeEvents",
    "encode_native_event",
    "DiscoveryOptions",
    "DiscoveryScanner",
    "AmpioBridge",
    "AmpioTransmissionError",
    "MqttBus",
    "validate_mqtt_topic",
]
