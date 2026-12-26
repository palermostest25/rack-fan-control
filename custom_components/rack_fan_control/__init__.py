"""Rack Fan Control: the servers of a Fan Control page, their temperatures, fans and what may be asked of them."""

from __future__ import annotations

from homeassistant.const import CONF_TOKEN, CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .api import FanControl
from .const import DOMAIN
from .coordinator import Coordinator, FanControlEntry

PLATFORMS = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SENSOR, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: FanControlEntry) -> bool:
    api = await FanControl.create(hass, entry.data[CONF_URL], entry.data[CONF_TOKEN], dict(entry.data))
    coordinator = Coordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.stop_later)
    page = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, entry.entry_id)}, name=entry.title, manufacturer="Rack Fan Control",
        entry_type=dr.DeviceEntryType.SERVICE, sw_version=coordinator.version, configuration_url=api.url)
    coordinator.device_id = page.id
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FanControlEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: FanControlEntry, device: dr.DeviceEntry) -> bool:
    """A server that Fan Control no longer has may be deleted here too."""
    here = {f"{entry.entry_id}_{sid}" for sid in entry.runtime_data.data} | {entry.entry_id}
    return not any(d == DOMAIN and i in here for d, i in device.identifiers)
