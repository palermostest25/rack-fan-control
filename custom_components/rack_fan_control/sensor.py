"""Temperatures, fan speeds, and why the fans turn as fast as they do."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import PERCENTAGE, REVOLUTIONS_PER_MINUTE, UnitOfPower, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanControlEntry
from .entity import ServerEntity, add_as_seen, exact

PARALLEL_UPDATES = 0
PHASES = ["starting", "active", "monitoring", "dry_run", "testing", "handover", "reconnecting", "degraded", "security", "failsafe", "emergency"]


def is_floor(s: dict[str, Any]) -> bool:
    return s.get("semantics") == "minimum_floor"


@dataclass(frozen=True, kw_only=True)
class Description(SensorEntityDescription):
    value: Callable[[dict[str, Any]], Any]
    exists: Callable[[dict[str, Any]], bool] = None  # by default from the first value on

    def __post_init__(self) -> None:
        if self.exists is None:
            object.__setattr__(self, "exists", lambda s: self.value(s) is not None)


def one_of(options: list[str], value: Any) -> str | None:
    value = str(value or "").replace(" ", "_")
    return value if value in options else None


def temperature(key: str, field: str, **more: Any) -> Description:
    return Description(key=key, value=lambda s: s.get(field), device_class=SensorDeviceClass.TEMPERATURE, state_class=SensorStateClass.MEASUREMENT,
                       native_unit_of_measurement=UnitOfTemperature.CELSIUS, suggested_display_precision=0, **more)


def percent(key: str, field: str, **more: Any) -> Description:
    return Description(key=key, value=lambda s: s.get(field), state_class=SensorStateClass.MEASUREMENT, native_unit_of_measurement=PERCENTAGE,
                       suggested_display_precision=0, **more)


SENSORS = (
    temperature("cpu", "cpu_temp", exists=lambda s: True),
    temperature("inlet", "inlet"),
    temperature("drive", "drive"),
    percent("fan_speed", "fan_pct"),
    Description(key="fan_rpm", value=lambda s: s.get("fan_rpm"), state_class=SensorStateClass.MEASUREMENT, native_unit_of_measurement=REVOLUTIONS_PER_MINUTE),
    Description(key="power", value=lambda s: s.get("watts"), device_class=SensorDeviceClass.POWER, state_class=SensorStateClass.MEASUREMENT,
                native_unit_of_measurement=UnitOfPower.WATT, suggested_display_precision=0),
    percent("requested", "requested", exists=is_floor),
    percent("confirmed", "confirmed", exists=is_floor),
    percent("set_speed", "applied_speed", exists=exact),
    Description(key="reason", value=lambda s: str(s.get("reason") or "")[:255] or None, exists=lambda s: True),
    Description(key="phase", value=lambda s: one_of(PHASES, s.get("phase")), exists=is_floor, device_class=SensorDeviceClass.ENUM, options=PHASES),
)


async def async_setup_entry(hass: HomeAssistant, entry: FanControlEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_as_seen(entry, async_add_entities, SENSORS, Sensor)


class Sensor(ServerEntity, SensorEntity):
    entity_description: Description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.server)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return {"detail": self.server.get("phase_why")} if self.entity_description.key == "phase" else None
