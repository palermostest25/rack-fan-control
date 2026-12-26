"""What every entity of a server shares."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Coordinator, FanControlEntry


def floors(s: dict[str, Any]) -> bool:
    """Its minimum speeds are set, and this Fan Control (3.2 or newer) lets a control token ask."""
    return s.get("semantics") == "minimum_floor" and isinstance(s.get("profiles"), list)


def exact(s: dict[str, Any]) -> bool:
    """Its speed is set."""
    return bool(s.get("control"))


class ServerEntity(CoordinatorEntity[Coordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, sid: str, description: EntityDescription) -> None:
        super().__init__(coordinator)
        self.entity_description, self.sid = description, sid
        entry, s = coordinator.config_entry.entry_id, coordinator.data[sid]
        self._attr_unique_id = f"{entry}_{sid}_{description.key}"
        self._attr_translation_key = description.translation_key or description.key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry}_{sid}")}, name=s.get("name") or sid, manufacturer=s.get("vendor"), model=s.get("model"),
            via_device_id=coordinator.device_id, configuration_url=f"{coordinator.api.url}/#/server/{sid}")

    @property
    def server(self) -> dict[str, Any]:
        return self.coordinator.data.get(self.sid) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.server) and not self.server.get("stale")


def add_as_seen(entry: FanControlEntry, add: AddConfigEntryEntitiesCallback, descriptions: Iterable[Any],
                make: Callable[[Coordinator, str, Any], ServerEntity]) -> None:
    """Entities for what each server has, now and when a server or one of its sensors turns up later."""
    coordinator, known = entry.runtime_data, set()

    @callback
    def check() -> None:
        new = []
        for sid, s in coordinator.data.items():
            for d in descriptions:
                if (sid, d.key) not in known and d.exists(s):
                    known.add((sid, d.key))
                    new.append(make(coordinator, sid, d))
        if new:
            add(new)

    check()
    entry.async_on_unload(coordinator.async_add_listener(check))
