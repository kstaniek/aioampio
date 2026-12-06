"""Configuration loading and validation."""

from __future__ import annotations

from enum import Enum, unique
import math
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
    field_validator,
)

from aioampio.controllers.utils import get_entity_index


def resource_id(value: str, can_id: int) -> str:
    """Normalize a local or already qualified resource identifier."""
    prefix = f"{can_id:08x}_"
    normalized = value.strip().lower().replace(" ", "_")
    return normalized if normalized.startswith(prefix) else prefix + normalized


state_value_types = {
    "bin",
    "bout",
    "aint",
    "aout",
    "rgb",
    "s16b",
    "s16b10000",
    "temperature",
    "binout",
    "meteo",
    "response",
    "arming",
    "arming_10s",
    "armed",
    "breached",
    "alarm",
    "flag",
    "datetime",
    "heating",
    "zone",
}


def has_state_prefix(states: str | list[str], prefixes: str | list[str]) -> bool:
    """Check if any state starts with any of the given prefixes."""
    if isinstance(prefixes, str):
        prefixes = [prefixes]
    if isinstance(states, str):
        return any(states.startswith(prefix) for prefix in prefixes)
    return any(any(state.startswith(prefix) for prefix in prefixes) for state in states)


class OutputCfg(BaseModel):
    """Configuration model for outputs."""

    type: str
    format: str | None = None


class CodecCfg(BaseModel):
    """Configuration model for codecs."""

    module: str  # python module path to import for codec registration


@unique
class DeviceType(Enum):
    """Enumeration of device types."""

    MRGBW = 12
    MSENS = 44
    MMETEO = 34
    MRDN5 = 38
    MLED = 17
    MDIM = 5
    MCOM = 25
    MRT16S = 22
    MREL8S = 4
    MSERVS = 10
    MROL4S = 3
    MINOC4P = 26
    MDOT2 = 33
    MDOT4 = 8
    MDOT6 = 32
    MDOT9 = 11
    MDOT15 = 27


# CAN type IDs from Ampio's node-red-contrib-ampio device catalog.
TOUCH_PANEL_INPUT_COUNTS = {
    DeviceType.MDOT2: 2,
    DeviceType.MDOT4: 4,
    DeviceType.MDOT6: 6,
    DeviceType.MDOT9: 9,
    DeviceType.MDOT15: 15,
}


# Decoded input banks; this is not a claim about a module hardware count.
INPUT_BUTTON_STATE_LIMITS = {"binout": 24, "bin": 144}


MASKED_LIGHT_OUTPUT_COUNTS = {DeviceType.MLED: 16, DeviceType.MREL8S: 8}


def masked_light_member_supported(
    model: DeviceType, *, on: bool, dimming: bool, color: bool
) -> bool:
    """Limit masked commands to supported output types on verified modules."""
    if color:
        return False
    if model == DeviceType.MLED:
        return dimming
    return model == DeviceType.MREL8S and on and not dimming


class PlatformCfg(BaseModel):
    """Configuration model for platforms."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: str
    name: str
    states: str | list[str]
    area: str | None = None

    @field_validator("states", mode="before")
    @classmethod
    def ensure_state_lowercase(cls, v: list[str] | str) -> list[str]:
        """Normalize state(s) to lowercase; keep original shape (str vs list[str])."""

        def validate_state(state: str) -> str:
            """Validate individual state string."""
            state = state.strip().lower()
            parts = state.split(".")
            if len(parts) != 2:
                raise ValueError(
                    f"state must have exactly 2 parts separated by '.', got: {state}"
                )
            if parts[0] not in state_value_types:
                raise ValueError(
                    f"state prefix must be one of {state_value_types}, got: {parts[0]}"
                )
            try:
                int(parts[1])
            except ValueError as e:
                raise ValueError(
                    f"state second part must be an integer, got: {parts[1]}"
                ) from e
            return state

        if isinstance(v, str):
            return [validate_state(v)]
        if isinstance(v, list):
            out = []
            for i, item in enumerate(v):
                if not isinstance(item, str):
                    raise TypeError(
                        f"state[{i}] must be a string, got {type(item).__name__}"
                    )
                out.append(validate_state(item))
            return out
        raise TypeError(f"state must be str or list[str], got {type(v).__name__}")


class LightGroupCfg(BaseModel):
    """A masked light whose members are ordinary lights on one module."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str
    members: list[str] = Field(min_length=1)
    members_enabled: bool = Field(default=True, strict=True)
    members_visible: bool = Field(default=True, strict=True)
    area: str | None = None


class DeviceCfg(BaseModel):
    """Configuration model for devices."""

    model_config = ConfigDict(extra="forbid")

    can_id: int = Field(0, ge=0, le=0x1FFFFFFF)
    name: str
    model: DeviceType
    id: str | None = None
    pcb: int = 0
    sw_version: int = 0
    protocol: int | None = Field(default=None, strict=True, ge=0, le=255)
    area: str | None = None
    binary_sensors: list[BinarySensorCfg] = Field(default_factory=list)
    sensors: list[SensorCfg] = Field(default_factory=list)
    lights: list[LightCfg] = Field(default_factory=list)
    light_groups: list[LightGroupCfg] = Field(default_factory=list)
    covers: list[CoverCfg] = Field(default_factory=list)
    alarm_control_panels: list[AlarmControlPanelCfg] = Field(default_factory=list)
    texts: list[TextCfg] = Field(default_factory=list)
    switches: list[SwitchCfg] = Field(default_factory=list)
    valves: list[ValveCfg] = Field(default_factory=list)
    climates: list[ClimateCfg] = Field(default_factory=list)
    touch_buttons: list[TouchButtonCfg] = Field(default_factory=list)
    panel_lights: list[PanelLightCfg] = Field(default_factory=list)
    panel_buzzers: list[PanelBuzzerCfg] = Field(default_factory=list, max_length=1)

    @model_validator(mode="after")
    def validate_panel_lights(self) -> DeviceCfg:
        """Require supported panels, distinct surfaces, and collision-free IDs."""
        if not self.panel_lights and not self.panel_buzzers:
            return self
        count = TOUCH_PANEL_INPUT_COUNTS.get(self.model)
        if count is None:
            raise ValueError(
                "Panel lights and buzzers require a supported M-DOT panel model"
            )
        identifiers: set[str] = set()
        for attribute in (
            "lights",
            "panel_lights",
            "panel_buzzers",
            "touch_buttons",
            "binary_sensors",
            "sensors",
            "covers",
            "alarm_control_panels",
            "texts",
            "switches",
            "valves",
            "climates",
        ):
            for item in getattr(self, attribute):  # pylint: disable=not-an-iterable
                identifier = resource_id(item.id, self.can_id)
                if identifier in identifiers:
                    raise ValueError(f"Duplicate resource ID: {identifier}")
                identifiers.add(identifier)
        for group in self.light_groups:  # pylint: disable=not-an-iterable
            identifier = resource_id(f"light_group_{group.id}", self.can_id)
            if identifier in identifiers:
                raise ValueError(f"Duplicate resource ID: {identifier}")
            identifiers.add(identifier)
        channels: set[tuple[str, int]] = set()
        for light in self.panel_lights:  # pylint: disable=not-an-iterable
            if not 1 <= light.field <= count:
                raise ValueError(f"Panel light field must be in 1..{count}")
            channel = (light.surface, light.field)
            if channel in channels:
                raise ValueError(f"Duplicate panel light: {channel}")
            channels.add(channel)
        return self

    @model_validator(mode="after")
    def validate_touch_buttons(self) -> DeviceCfg:
        """Require distinct binary inputs, retaining panel-specific field limits."""
        # pylint: disable=not-an-iterable
        if not self.touch_buttons:
            return self
        panel_count = TOUCH_PANEL_INPUT_COUNTS.get(self.model)
        identifiers: set[str] = set()
        for field in (
            "touch_buttons",
            "binary_sensors",
            "sensors",
            "lights",
            "covers",
            "alarm_control_panels",
            "texts",
            "switches",
            "valves",
            "climates",
        ):
            for item in getattr(self, field):
                identifier = resource_id(item.id, self.can_id)
                if identifier in identifiers:
                    raise ValueError(f"Duplicate resource ID: {identifier}")
                identifiers.add(identifier)
        inputs: set[tuple[str, int]] = set()
        for button in self.touch_buttons:  # pylint: disable=not-an-iterable
            prefix, raw_channel = button.states[0].split(".")
            channel = int(raw_channel)
            if panel_count is not None and prefix != "binout":
                raise ValueError("M-DOT touch buttons require binout input states")
            count = panel_count or INPUT_BUTTON_STATE_LIMITS[prefix]
            if not 1 <= channel <= count:
                raise ValueError(f"Button input must be in 1..{count} for {prefix}")
            binding = (prefix, channel)
            if binding in inputs:
                raise ValueError(f"Duplicate touch button input: {prefix}.{channel}")
            inputs.add(binding)
        return self

    @model_validator(mode="after")
    def validate_light_groups(self) -> DeviceCfg:
        """Resolve membership and reject unsafe masks before connecting."""
        # Pydantic Field defaults are lists after model validation.
        # pylint: disable=not-an-iterable
        if not self.light_groups:
            return self
        if self.model not in MASKED_LIGHT_OUTPUT_COUNTS:
            raise ValueError(
                "Masked light groups require MLED (model 17) or MREL8S (model 4)"
            )

        lights = {resource_id(light.id, self.can_id): light for light in self.lights}
        identifiers: set[str] = set()
        for field in (
            "lights",
            "binary_sensors",
            "sensors",
            "covers",
            "alarm_control_panels",
            "texts",
            "switches",
            "valves",
            "climates",
            "touch_buttons",
        ):
            for item in getattr(self, field):
                identifier = resource_id(item.id, self.can_id)
                if identifier in identifiers:
                    raise ValueError(f"Duplicate resource ID: {identifier}")
                identifiers.add(identifier)

        for group in self.light_groups:
            normalized = group.id.strip().lower().replace(" ", "_")
            if not normalized:
                raise ValueError("Light group ID must not be blank")
            identifier = resource_id(f"light_group_{normalized}", self.can_id)
            if identifier in identifiers:
                raise ValueError(f"Duplicate resource ID: {identifier}")
            identifiers.add(identifier)
            self._validate_light_group_members(group, lights)
        return self

    def _validate_light_group_members(
        self, group: LightGroupCfg, lights: dict[str, LightCfg]
    ) -> None:
        """Check referenced members and their untruncated physical output indices."""
        member_ids = [resource_id(member, self.can_id) for member in group.members]
        if len(set(member_ids)) != len(member_ids):
            raise ValueError(f"Duplicate members in light group {group.id}")
        indices: set[int] = set()
        for member_id in member_ids:
            member = lights.get(member_id)
            if member is None:
                raise ValueError(f"Unknown ordinary light member: {member_id}")
            if not masked_light_member_supported(
                self.model, on=member.on, dimming=member.dimming, color=member.color
            ):
                raise ValueError(
                    "Masked light members must be non-RGBW: dimmable on MLED, "
                    "binary on MREL8S"
                )
            index = get_entity_index(member_id)
            outputs = MASKED_LIGHT_OUTPUT_COUNTS[self.model]
            if index is None or not 0 <= index < outputs:
                raise ValueError(
                    f"Masked light output must be in 1..{outputs}: {member_id}"
                )
            if index in indices:
                raise ValueError(f"Duplicate output in light group {group.id}")
            indices.add(index)


class PanelBuzzerCfg(BaseModel):
    """A single module-wide buzzer, independent of physical touch fields."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str
    area: str | None = None

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        """Reject whitespace-only identifiers before resource creation."""
        if not value.strip():
            raise ValueError("Panel buzzer ID must not be blank")
        return value


class PanelLightCfg(BaseModel):
    """One physical symbol backlight or status indicator; RGB has no readback."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str
    field: int = Field(strict=True, ge=1)
    surface: Literal["backlight", "status"]
    area: str | None = None

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        """Reject whitespace-only identifiers before resource creation."""
        if not value.strip():
            raise ValueError("Panel light ID must not be blank")
        return value


class TouchButtonCfg(PlatformCfg):
    """One physical binary input with locally recognized button gestures."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    platform: str = "touch_button"
    long_press_ms: int = Field(default=800, strict=True, ge=1, le=60000)
    double_press_ms: int = Field(default=400, strict=True, ge=1, le=5000)

    @model_validator(mode="after")
    def validate_input(self) -> TouchButtonCfg:
        """A gesture recognizer must follow exactly one physical input."""
        if not str(self.id).strip():
            raise ValueError("Touch button ID must not be blank")
        if len(self.states) != 1:
            raise ValueError("Buttons require exactly one binary input state")
        prefix, channel = self.states[0].split(".")
        if prefix not in INPUT_BUTTON_STATE_LIMITS:
            raise ValueError("Buttons require binout or bin input states")
        self.states = [f"{prefix}.{int(channel)}"]
        return self


class SensorCfg(PlatformCfg):
    """Configuration model for sensors."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "sensor"
    device_class: str | None = None
    multiplier: float = Field(default=1.0, strict=True, gt=0, allow_inf_nan=False)

    @field_validator("device_class", mode="after")
    @classmethod
    def validate_device_class(cls, value: str | None) -> str | None:
        """Validate device class."""
        allowed_device_classes = {
            "aqi",
            "atmospheric_pressure",
            "battery",
            "carbon_dioxide",
            "carbon_monoxide",
            "current",
            "data_rate",
            "data_size",
            "date",
            "distance",
            "duration",
            "energy",
            "energy_storage",
            "frequency",
            "gas",
            "humidity",
            "illuminance",
            "irradiance",
            "moisture",
            "monetary",
            "nitrogen_dioxide",
            "nitrogen_monoxide",
            "nitrous_oxide",
            "ozone",
            "ph",
            "pm1",
            "pm10",
            "pm25",
            "power",
            "power_factor",
            "precipitation",
            "precipitation_intensity",
            "pressure",
            "reactive_power",
            "signal_strength",
            "sound_pressure",
            "speed",
            "sulphur_dioxide",
            "temperature",
            "timestamp",
            "volatile_organic_compounds",
            "voltage",
            "volume",
            "water",
            "weight",
            "wind_speed",
        }
        if value is not None and value not in allowed_device_classes:
            raise ValueError(
                f"Invalid device_class: {value}. Must be one of: {', '.join(sorted(allowed_device_classes))}"
            )
        return value


class LightCfg(PlatformCfg):
    """Configuration model for lights."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "light"
    on: bool = False
    dimming: bool = False
    color: bool = False

    @model_validator(mode="after")
    def set_features(self) -> LightCfg:
        """Set light features based on states if not explicitly set."""
        if has_state_prefix(self.states, "binout"):
            self.on = True
        if has_state_prefix(self.states, "aout"):
            self.dimming = True
        if has_state_prefix(self.states, "rgb"):
            self.color = True
        return self


class AlarmControlPanelCfg(PlatformCfg):
    """Configuration model for zones."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "alarm_control_panel"


class TextCfg(PlatformCfg):
    """Configuration model for texts."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "text"


class BinarySensorCfg(PlatformCfg):
    """Configuration model for texts."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "binary_sensor"
    device_class: str | None = None

    @field_validator("device_class", mode="after")
    @classmethod
    def validate_device_class(cls, value: str | None) -> str | None:
        """Validate device class."""
        allowed_device_classes = {
            "battery",
            "battery_charging",
            "carbon_monoxide",
            "cold",
            "connectivity",
            "door",
            "garage_door",
            "gas",
            "heat",
            "light",
            "lock",
            "moisture",
            "motion",
            "moving",
            "occupancy",
            "opening",
            "plug",
            "power",
            "presence",
            "problem",
            "running",
            "safety",
            "smoke",
            "sound",
            "tamper",
            "update",
            "vibration",
            "window",
        }
        if value is not None and value not in allowed_device_classes:
            raise ValueError(
                f"Invalid device_class: {value}. Must be one of: {', '.join(sorted(allowed_device_classes))}"
            )
        return value


class SwitchCfg(PlatformCfg):
    """Configuration model for switches."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "switch"
    on: bool = False

    device_class: str | None = None

    @field_validator("device_class", mode="after")
    @classmethod
    def validate_device_class(cls, value: str | None) -> str | None:
        """Validate device class."""
        allowed_device_classes = {"outlet", "switch"}
        if value is not None and value not in allowed_device_classes:
            raise ValueError(
                f"Invalid device_class: {value}. Must be one of: {', '.join(sorted(allowed_device_classes))}"
            )
        return value


class CoverCfg(PlatformCfg):
    """Configuration model for covers."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "cover"
    device_class: str | None = None

    @field_validator("device_class", mode="after")
    @classmethod
    def validate_device_class(cls, value: str | None) -> str | None:
        """Validate device class."""
        allowed_device_classes = {
            "awning",
            "blind",
            "curtain",
            "damper",
            "door",
            "garage",
            "gate",
            "shade",
            "shutter",
            "window",
        }
        if value is not None and value not in allowed_device_classes:
            raise ValueError(
                f"Invalid device_class: {value}. Must be one of: {', '.join(sorted(allowed_device_classes))}"
            )
        return value


class ValveCfg(PlatformCfg):
    """Configuration model for valves."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "valve"


class ClimateCfg(PlatformCfg):
    """Configuration model for climates."""

    model_config = ConfigDict(extra="forbid")

    platform: str = "climate"
    min_temperature: float = Field(default=7.0, ge=0, le=100)
    max_temperature: float = Field(default=35.0, ge=0, le=100)

    @field_validator("min_temperature", "max_temperature")
    @classmethod
    def validate_temperature_precision(cls, value: float) -> float:
        """Limits use the same tenth-degree resolution as commands."""
        if not math.isclose(value * 10, round(value * 10), abs_tol=1e-8):
            raise ValueError("Temperature limits require tenth-degree precision")
        return value

    @model_validator(mode="after")
    def validate_temperature_limits(self) -> ClimateCfg:
        """Keep application guardrails ordered; they are not discovered limits."""
        if self.min_temperature >= self.max_temperature:
            raise ValueError("min_temperature must be less than max_temperature")
        return self


class AreaCfg(BaseModel):
    """Configuration model for areas."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    floor_name: str | None = None
    icon: str | None = None
    platform: str = "area"


class FloorCfg(BaseModel):
    """Configuration model for floors."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    level: int = 0
    platform: str = "floor"

    areas: list[AreaCfg] = Field(default_factory=list)


class Config(BaseModel):
    """Configuration model for AmpioBridge."""

    model_config = ConfigDict(extra="forbid")

    floors: list[FloorCfg] = Field(default_factory=list)
    areas: list[AreaCfg] = Field(default_factory=list)
    outputs: list[OutputCfg] = Field(default_factory=list)
    codecs: list[CodecCfg] = Field(default_factory=list)
    devices: list[DeviceCfg] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_unique_can_id(self) -> Config:
        """Ensure all device can_id values are unique."""
        can_ids = [device.can_id for device in self.devices]  # pylint: disable=not-an-iterable
        duplicates = {f"{can_id:x}" for can_id in can_ids if can_ids.count(can_id) > 1}
        if duplicates:
            raise ValueError(
                f"Duplicate can_id values found: {', '.join(map(str, duplicates))}"
            )
        return self
