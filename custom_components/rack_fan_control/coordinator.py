"""One request every 15 seconds for all servers of a Fan Control."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CannotConnect, CertificateChanged, FanControl, InvalidAuth, Refused
from .const import DOMAIN, MINUTES, POLL


class Coordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """data: server id -> what the overview says about it."""

    config_entry: FanControlEntry

    def __init__(self, hass: HomeAssistant, entry: FanControlEntry, api: FanControl) -> None:
        super().__init__(hass, logging.getLogger(__package__), config_entry=entry, name=DOMAIN, update_interval=POLL)
        self.api = api
        self.version: str | None = None
        self.device_id = ""  # of the Fan Control page itself, which every server is reached through
        self.minutes: dict[str, int] = {}
        self._later: Any = None

    def minutes_of(self, server: str) -> int:
        return self.minutes.get(server, MINUTES)

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            seen = await self.api.overview()
        except InvalidAuth as e:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="token") from e
        except CertificateChanged as e:  # signing in again shows the new one, to accept or not
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="certificate") from e
        except (CannotConnect, Refused) as e:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="no_answer", translation_placeholders={"error": str(e)}) from e
        self.version = seen["version"]
        return {s["id"]: s for s in seen["servers"] if isinstance(s, dict) and s.get("id")}

    async def change(self, server: str, call: Awaitable[dict[str, Any]], *keys: str, **renamed: str) -> None:
        """Make a change and show at once what the answer says about it; the next poll confirms it."""
        try:
            answer = await call
        except (InvalidAuth, CertificateChanged) as e:
            await self.async_request_refresh()  # starts signing in again
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="token") from e
        except (CannotConnect, Refused) as e:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="refused", translation_placeholders={"error": str(e)}) from e
        new = {**{k: answer[k] for k in keys if k in answer}, **{to: answer[k] for k, to in renamed.items() if k in answer}}
        if self.data and server in self.data:
            self.data = {**self.data, server: {**self.data[server], **new}}
            self.async_update_listeners()
        self.stop_later()
        self._later = async_call_later(self.hass, 4, self._again)

    async def _again(self, _now: Any) -> None:
        self._later = None
        await self.async_request_refresh()

    @callback
    def stop_later(self) -> None:
        if self._later:
            self._later()
            self._later = None


FanControlEntry = ConfigEntry[Coordinator]
