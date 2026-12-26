"""Extra cooling, a fixed speed, and how long what is asked for lasts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberEntityDescription, NumberMode, RestoreNumber
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanControlEntry
from .entity import ServerEntity, add_as_seen, exact, floors
from .switch import when

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class Description(NumberEntityDescription):
    exists: Callable[[dict[str, Any]], bool]


EXTRA = Description(key="extra_cooling", exists=floors, native_min_value=0, native_max_value=80, native_step=5, native_unit_of_measurement=PERCENTAGE,
                    mode=NumberMode.SLIDER)
FIXED = Description(key="fixed_speed", exists=exact, native_min_value=0, native_max_value=100, native_step=1, native_unit_of_measurement=PERCENTAGE,
                    mode=NumberMode.SLIDER)
DURATION = Description(key="duration", exists=lambda s: floors(s) or exact(s), native_min_value=5, native_max_value=720, native_step=5,
                       native_unit_of_measurement=UnitOfTime.MINUTES, device_class=NumberDeviceClass.DURATION, mode=NumberMode.BOX,
                       entity_category=EntityCategory.CONFIG)


async def async_setup_entry(hass: HomeAssistant, entry: FanControlEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    kinds = {EXTRA.key: ExtraCooling, FIXED.key: FixedSpeed, DURATION.key: Duration}
    add_as_seen(entry, async_add_entities, (EXTRA, FIXED, DURATION), lambda c, sid, d: kinds[d.key](c, sid, d))


class ExtraCooling(ServerEntity, NumberEntity):
    """Points on top of what the profile asks for, for the set duration; 0 ends it."""

    @property
    def _now(self) -> dict[str, Any]:
        return (self.server.get("runtime") or {}).get("boost") or {}

    @property
    def native_value(self) -> float:
        return self._now.get("points", 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"until": when(self._now.get("until"))}

    async def async_set_native_value(self, value: float) -> None:
        c = self.coordinator
        call = c.api.ask(self.sid, "boost", points=value, scope="all", minutes=c.minutes_of(self.sid)) if value else c.api.cancel(self.sid, "boost")
        await c.change(self.sid, call, "runtime", "requested", "confirmed", "reason")


class FixedSpeed(ServerEntity, NumberEntity):
    """The speed of the mode "fixed"; setting it does not change the mode."""

    @property
    def native_value(self) -> float | None:
        return self.server.get("fixed_speed")

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.change(self.sid, self.coordinator.api.settings(self.sid, fixed_speed=int(value)), "mode", "fixed_speed")


class Duration(ServerEntity, RestoreNumber):
    """Kept here, not in Fan Control: how long the next full cooling, extra cooling or hand-over lasts."""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last and last.native_value:
            self.coordinator.minutes[self.sid] = int(last.native_value)

    @property
    def native_value(self) -> float:
        return self.coordinator.minutes_of(self.sid)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.minutes[self.sid] = int(value)
        self.async_write_ha_state()
