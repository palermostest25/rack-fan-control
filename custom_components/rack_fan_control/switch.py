"""Full cooling for a while, and leaving the fans to the BMC for a while. Both end by themselves."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanControlEntry
from .entity import ServerEntity, add_as_seen, exact, floors

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class Description(SwitchEntityDescription):
    exists: Callable[[dict[str, Any]], bool]


def when(t: float | None) -> str | None:
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds") if t else None


async def async_setup_entry(hass: HomeAssistant, entry: FanControlEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_as_seen(entry, async_add_entities, (Description(key="full_cooling", exists=floors),), FullCooling)
    add_as_seen(entry, async_add_entities, (Description(key="handover", exists=exact),), Handover)


class FullCooling(ServerEntity, SwitchEntity):
    @property
    def _now(self) -> dict[str, Any] | None:
        return (self.server.get("runtime") or {}).get("full")

    @property
    def is_on(self) -> bool:
        return self._now is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"until": when((self._now or {}).get("until"))}

    async def async_turn_on(self, **kwargs: Any) -> None:
        c = self.coordinator
        await c.change(self.sid, c.api.ask(self.sid, "full", minutes=c.minutes_of(self.sid)), "runtime", "requested", "confirmed", "reason")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.change(self.sid, self.coordinator.api.cancel(self.sid, "full"), "runtime", "requested", "confirmed", "reason")


class Handover(ServerEntity, SwitchEntity):
    @property
    def is_on(self) -> bool:
        return bool(self.server.get("handed_until"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"until": when(self.server.get("handed_until"))}

    async def _hand(self, minutes: int) -> None:
        await self.coordinator.change(self.sid, self.coordinator.api.hand_over(self.sid, minutes), "handed_until")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._hand(self.coordinator.minutes_of(self.sid))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hand(0)
