"""Address and token; then, for a certificate nobody else vouches for, its fingerprint to accept."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import CannotConnect, CertificateChanged, FanControl, InvalidAuth, Refused, clean_url, look
from .const import CONF_CA, CONF_PIN, DOMAIN

SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def colons(digest: str) -> str:
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2)).upper()


class FanControlFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._url = self._token = ""
        self._trust: dict[str, str] = {}

    async def _try(self, trust: Mapping[str, Any]) -> str | None:
        """Sign in with what was given: None when it works, or what is wrong."""
        try:
            await (await FanControl.create(self.hass, self._url, self._token, dict(trust))).overview()
        except InvalidAuth:
            return "invalid_auth"
        except CertificateChanged:
            return "certificate"
        except (CannotConnect, Refused):
            return "cannot_connect"
        return None

    async def _start(self, known: Mapping[str, Any] | None = None) -> ConfigFlowResult | str:
        """The next step, or what is wrong. known: what was accepted for this same address before."""
        trust = {k: known[k] for k in (CONF_CA, CONF_PIN) if known and known.get(k)}
        wrong = await self._try(trust)
        if wrong == "certificate":
            try:
                self._trust = await self.hass.async_add_executor_job(look, self._url)
            except CannotConnect:
                return "cannot_connect"
            return await self.async_step_trust()
        return wrong or await self._done(trust)

    async def _done(self, trust: Mapping[str, str]) -> ConfigFlowResult:
        data = {CONF_URL: self._url, CONF_TOKEN: self._token, **{k: trust[k] for k in (CONF_CA, CONF_PIN) if k in trust}}
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(self._get_reconfigure_entry(), data=data)
        return self.async_create_entry(title="Fan Control", data=data)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            try:
                self._url, self._token = clean_url(user_input[CONF_URL]), user_input[CONF_TOKEN].strip()
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            else:
                own = self._get_reconfigure_entry() if self.source == SOURCE_RECONFIGURE else None
                if own is None or own.data[CONF_URL] != self._url:
                    self._async_abort_entries_match({CONF_URL: self._url})
                result = await self._start(own.data if own and own.data[CONF_URL] == self._url else None)
                if not isinstance(result, str):
                    return result
                errors["base"] = result
        shown = user_input or ({CONF_URL: self._get_reconfigure_entry().data[CONF_URL]} if self.source == SOURCE_RECONFIGURE else {})
        return self.async_show_form(
            step_id="reconfigure" if self.source == SOURCE_RECONFIGURE else "user", errors=errors,
            data_schema=vol.Schema({vol.Required(CONF_URL, default=shown.get(CONF_URL, vol.UNDEFINED)): TextSelector(),
                                    vol.Required(CONF_TOKEN): SECRET}))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self.async_step_user(user_input)

    async def async_step_trust(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The token has not been sent yet. It goes out only once this certificate was accepted."""
        errors = {}
        if user_input is not None:
            wrong = await self._try(self._trust)
            if wrong is None:
                return await self._done(self._trust)
            if wrong == "certificate":  # it changed since the fingerprint was shown
                return self.async_abort(reason="certificate")
            if wrong == "invalid_auth":
                return self.async_abort(reason="invalid_auth")
            errors["base"] = wrong
        return self.async_show_form(step_id="trust", data_schema=vol.Schema({}), errors=errors,
                                    description_placeholders={"url": self._url, "fingerprint": colons(self._trust["fingerprint"])})

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors, entry = {}, self._get_reauth_entry()
        if user_input is not None:
            self._url, self._token = entry.data[CONF_URL], user_input.get(CONF_TOKEN, "").strip() or entry.data[CONF_TOKEN]
            result = await self._start(entry.data)
            if not isinstance(result, str):
                return result
            errors["base"] = result
        return self.async_show_form(step_id="reauth_confirm", data_schema=vol.Schema({vol.Optional(CONF_TOKEN): SECRET}), errors=errors,
                                    description_placeholders={"url": entry.data[CONF_URL]})
