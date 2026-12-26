"""The profile of a server whose minimums are set; the mode of one whose speed is set."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanControlEntry
from .entity import ServerEntity, add_as_seen, exact, floors

PARALLEL_UPDATES = 1
SCHEDULE = "schedule"


@dataclass(frozen=True, kw_only=True)
class Description(SelectEntityDescription):
    exists: Callable[[dict[str, Any]], bool]


async def async_setup_entry(hass: HomeAssistant, entry: FanControlEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_as_seen(entry, async_add_entities, (Description(key="profile", exists=floors),), Profile)
    add_as_seen(entry, async_add_entities, (Description(key="mode", exists=exact, options=["auto", "fixed", "curve", "smart"]),), Mode)


class Profile(ServerEntity, SelectEntity):
    """One of the profiles made in Fan Control until it is changed, or what Fan Control's own schedule says."""

    @property
    def names(self) -> dict[str, str]:
        """profile id -> the option it is, each different."""
        rows = self.server.get("profiles") or []
        times = Counter(p["name"] for p in rows)
        return {p["id"]: p["name"] if times[p["name"]] == 1 and p["name"] != SCHEDULE else f"{p['name']} ({p['id']})" for p in rows}

    @property
    def options(self) -> list[str]:
        return [SCHEDULE, *self.names.values()]

    @property
    def current_option(self) -> str | None:
        chosen = (self.server.get("runtime") or {}).get("override")
        return self.names.get(chosen["profile"]) if chosen else SCHEDULE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"in_use": self.names.get(self.server.get("profile_id"))}

    async def async_select_option(self, option: str) -> None:
        api = self.coordinator.api
        if option == SCHEDULE:
            call = api.cancel(self.sid, "override")
        else:
            call = api.ask(self.sid, "override", profile=next(k for k, v in self.names.items() if v == option), minutes=None)
        await self.coordinator.change(self.sid, call, "runtime", "requested", "confirmed", profile="profile_id")


class Mode(ServerEntity, SelectEntity):
    @property
    def current_option(self) -> str | None:
        mode = self.server.get("mode")
        return mode if mode in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.change(self.sid, self.coordinator.api.settings(self.sid, mode=option), "mode", "fixed_speed")
