"""What the integration sees, without the token and addresses."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import FanControlEntry


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: FanControlEntry) -> dict[str, Any]:
    c = entry.runtime_data
    return {"entry": async_redact_data(dict(entry.data), {"token", "url", "ca", "pin"}), "version": c.version, "answers": c.last_update_success,
            "servers": async_redact_data(list(c.data.values()), {"host", "agent_url", "spark"})}
