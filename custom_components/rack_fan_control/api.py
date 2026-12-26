"""The part of Fan Control's API that a control token opens, and whom to trust with that token.

Fan Control makes its own certificate authority. Nothing secret is sent before its certificate was verified: by a
public authority, by the authority the user accepted, or against the one certificate the user accepted."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import socket
import ssl
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import uuid4

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .const import CONF_CA, CONF_PIN


class CannotConnect(Exception):
    """No answer, or not one of a Fan Control."""


class InvalidAuth(Exception):
    """The token is not accepted."""


class CertificateChanged(Exception):
    """Another certificate than the one that was accepted."""


class Refused(Exception):
    """Fan Control understood and said no; the text says why."""


def clean_url(text: str) -> str:
    """https://host:port from what a person types. Raises ValueError."""
    text = text.strip().rstrip("/")
    if "://" not in text:
        text = "https://" + text
    u = urlsplit(text)
    if u.scheme not in ("http", "https") or not u.hostname or u.path or u.query or u.fragment or u.username or u.port == 0:
        raise ValueError("address")
    return f"{u.scheme}://{u.netloc.lower()}"


def _authority(pem: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # verifies the certificate and the host name
    context.load_verify_locations(cadata=pem)
    return context


def look(url: str) -> dict[str, str]:
    """What there is to accept at this address: {"fingerprint", and "ca" or "pin"}. Sends nothing secret. Blocking."""
    u = urlsplit(url)
    address = (u.hostname, u.port or 443)
    anyone = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    anyone.check_hostname, anyone.verify_mode = False, ssl.CERT_NONE
    c = http.client.HTTPSConnection(*address, timeout=10, context=anyone)
    try:
        c.connect()
        leaf = c.sock.getpeercert(binary_form=True)
        c.request("GET", "/ca.crt")
        r = c.getresponse()
        pem = r.read(20_000).decode("ascii", "replace") if r.status == 200 else ""
    except (OSError, http.client.HTTPException) as e:
        raise CannotConnect(str(e)) from e
    finally:
        c.close()
    digest = hashlib.sha256(leaf).hexdigest()
    if "BEGIN CERTIFICATE" in pem:
        # the authority is only worth accepting if it signed the very certificate whose fingerprint is shown
        with (contextlib.suppress(OSError, ValueError), socket.create_connection(address, timeout=10) as s,
              _authority(pem).wrap_socket(s, server_hostname=u.hostname) as t):
            if t.getpeercert(binary_form=True) == leaf:
                return {"fingerprint": digest, CONF_CA: pem}
    return {"fingerprint": digest, CONF_PIN: digest}


class FanControl:
    """One Fan Control page, and through it every machine it shows."""

    def __init__(self, hass: HomeAssistant, url: str, token: str, check: Any) -> None:
        self.url, self._token, self._check = url, token, check
        self._session = async_create_clientsession(hass)

    @classmethod
    async def create(cls, hass: HomeAssistant, url: str, token: str, trust: dict[str, Any]) -> FanControl:
        check: Any = True
        if trust.get(CONF_CA):
            check = await hass.async_add_executor_job(_authority, trust[CONF_CA])
        elif trust.get(CONF_PIN):
            check = aiohttp.Fingerprint(bytes.fromhex(trust[CONF_PIN]))
        return cls(hass, url, token, check)

    async def _call(self, method: str, path: str, body: dict | None = None, server: str | None = None) -> dict[str, Any]:
        query = f"?server={quote(server, safe='')}" if server else ""
        try:
            async with self._session.request(
                method, f"{self.url}{path}{query}", json=body, ssl=self._check, allow_redirects=False,
                headers={"Authorization": f"Bearer {self._token}"} if self._token else {},
                timeout=aiohttp.ClientTimeout(total=60 if method == "POST" else 20),
            ) as r:
                if r.status == 401:
                    raise InvalidAuth
                try:
                    out = await r.json()
                except ValueError:
                    out = None
                if r.status in (400, 403, 404, 409) and isinstance(out, dict):
                    raise Refused(str(out.get("error", r.status)))
                if r.status != 200 or not isinstance(out, dict):
                    raise CannotConnect(str(out["error"]) if isinstance(out, dict) and "error" in out else f"HTTP {r.status}")
                return out
        except (aiohttp.ClientConnectorCertificateError, aiohttp.ServerFingerprintMismatch) as e:
            raise CertificateChanged(str(e)) from e
        except (aiohttp.ClientError, TimeoutError) as e:
            raise CannotConnect(str(e) or type(e).__name__) from e

    async def overview(self) -> dict[str, Any]:
        out = await self._call("GET", "/api/overview")
        if not isinstance(out.get("servers"), list) or "version" not in out:
            raise CannotConnect("not a Fan Control")
        return out

    # servers whose minimum speeds are set

    async def ask(self, server: str, key: str, **what: Any) -> dict[str, Any]:
        return await self._call("POST", "/api/floor/ask", {"key": key, "id": uuid4().hex, **what}, server)

    async def cancel(self, server: str, key: str) -> dict[str, Any]:
        return await self._call("POST", "/api/floor/cancel", {"keys": [key], "id": uuid4().hex}, server)

    # servers whose speed is set

    async def settings(self, server: str, **changes: Any) -> dict[str, Any]:
        return await self._call("POST", "/api/settings", changes, server)

    async def hand_over(self, server: str, minutes: int) -> dict[str, Any]:
        return await self._call("POST", "/api/handover", {"minutes": minutes}, server)
