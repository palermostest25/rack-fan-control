"""Whether a server needs a look, and whether a protection has the fans."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity, BinarySensorEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import FanControlEntry
from .entity import ServerEntity, add_as_seen

PARALLEL_UPDATES = 0
# "reconnecting" is not among them: an iLO that misses an answer now and then keeps its last minimums
TROUBLE = ("degraded", "security", "failsafe", "emergency")


@dataclass(frozen=True, kw_only=True)
class Description(BinarySensorEntityDescription):
    def exists(self, s: dict[str, Any]) -> bool:
        return True


SENSORS = (
    Description(key="problem", device_class=BinarySensorDeviceClass.PROBLEM),
    Description(key="failsafe", device_class=BinarySensorDeviceClass.SAFETY),
)


async def async_setup_entry(hass: HomeAssistant, entry: FanControlEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_as_seen(entry, async_add_entities, SENSORS, lambda c, sid, d: (Problem if d.key == "problem" else Failsafe)(c, sid, d))


class Failsafe(ServerEntity, BinarySensorEntity):
    @property
    def is_on(self) -> bool:
        return bool(self.server.get("failsafe"))


class Problem(ServerEntity, BinarySensorEntity):
    @property
    def available(self) -> bool:  # a machine that does not answer is a problem, not an unknown
        return CoordinatorEntity.available.fget(self) and bool(self.server)

    @property
    def is_on(self) -> bool:
        s = self.server
        return bool(s.get("error") or s.get("stale") or s.get("failsafe") or s.get("phase") in TROUBLE)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self.server
        return {"detail": (s.get("error") or s.get("phase_why") or s.get("reason")) if self.is_on else None}
