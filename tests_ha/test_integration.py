"""The Home Assistant integration in a real Home Assistant core, against two real Fan Control programs: a central page and,
behind it, an agent with a simulated floor server and a simulated server whose speed is set. No hardware.

    pip install pytest-homeassistant-custom-component && pytest tests_ha"""

import hashlib
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import custom_components.rack_fan_control  # noqa: F401  first, or Home Assistant finds the test package's own folder
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_socket import enable_socket, socket_allow_hosts

ROOT = Path(__file__).resolve().parent.parent
DOMAIN, FLOOR, EXACT = "rack_fan_control", "agent~rack-1u", "agent~tower"
PROGRAM = os.environ.get("FANCTL_PYTHON", sys.executable)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Program:
    """app.py with HTTPS, and an admin's session on it."""
    def __init__(self, folder, name, **env):
        self.port, self.dir, self.cookie = free_port(), Path(folder) / name, None
        self.dir.mkdir()
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("SERVER_", "IDRAC_", "WEB_", "VIEW_"))}
        self.env = {**clean, "BIND": "127.0.0.1", "PORT": str(self.port), "TLS": "auto", "CHECK_INTERVAL": "5", "WEB_PASSWORD": "pw", "UPDATE_CHECK": "false",
                    "DATA_DIR": str(self.dir), "CONTROL_SOCKET": str(self.dir / "c.sock"), **env}
        self.start()

    def start(self):
        self.p = subprocess.Popen([PROGRAM, "app.py"], cwd=ROOT, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait(lambda: self.call("GET", "/livez")[0] == 200)
        self.cookie = self.call("POST", "/api/login", {"password": "pw"})[2]["Set-Cookie"].split(";")[0]

    def stop(self):
        self.p.terminate()
        self.p.wait(60)

    @property
    def url(self):
        return f"https://127.0.0.1:{self.port}"

    @property
    def pin(self):
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(ssl.get_server_certificate(("127.0.0.1", self.port)))).hexdigest()

    def call(self, method, path, body=None):
        c = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=30, context=ssl._create_unverified_context())
        try:
            c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json", **({"Cookie": self.cookie} if self.cookie else {})})
            r = c.getresponse()
            raw = r.read()
            return r.status, json.loads(raw) if raw[:1] in b"{[" and raw else raw, dict(r.getheaders())
        finally:
            c.close()

    def token(self, kind):
        return self.call("POST", "/api/tokens", {"name": "test", "kind": kind})[1]


def wait(what, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if what():
                return
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            pass
        time.sleep(0.2)
    raise AssertionError("it did not happen in time")


@pytest.fixture(scope="module")
def programs():
    enable_socket()
    folder = tempfile.mkdtemp(prefix="fc")
    agent = Program(folder, "agent", SERVER_1_HOST="demo", SERVER_1_DRIVER="demo-floor", SERVER_1_NAME="Rack 1U", SERVER_2_HOST="demo", SERVER_2_NAME="Tower")
    hub = Program(folder, "hub")
    assert hub.call("POST", "/api/systems", {"name": "Agent", "url": agent.url, "token": agent.token("hub")["token"], "pin": agent.pin})[0] == 201
    wait(lambda: {s["id"] for s in hub.call("GET", "/api/overview")[1]["servers"] if s["cpu_temp"] and s["inlet"] and s["watts"]} == {FLOOR, EXACT})
    yield hub, agent
    for p in (hub, agent):
        p.stop()
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(autouse=True)
def network(socket_enabled, enable_custom_integrations):
    socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
async def ha(hass, programs):
    """Set up through the dialog, as a person does it."""
    hub, _ = programs
    token = await hass.async_add_executor_job(hub.token, "control")
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"}, data={"url": hub.url[8:] + "/", "token": token["token"]})
    assert (flow["type"], flow["step_id"]) == ("form", "trust")
    pin = await hass.async_add_executor_job(lambda: hub.pin)
    assert flow["description_placeholders"]["fingerprint"].replace(":", "").lower() == pin
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert done["type"] == "create_entry", done
    assert "BEGIN CERTIFICATE" in done["data"]["ca"]
    await hass.async_block_till_done()
    entry = done["result"]
    assert entry.state is ConfigEntryState.LOADED
    yield hass, entry, token
    await hass.config_entries.async_unload(entry.entry_id)


def entity(hass, entry, sid, key):
    row = next(e for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id) if e.unique_id == f"{entry.entry_id}_{sid}_{key}")
    return row.entity_id


def state(hass, entry, sid, key):
    return hass.states.get(entity(hass, entry, sid, key))


async def act(hass, entry, sid, key, service, **data):
    eid = entity(hass, entry, sid, key)
    await hass.services.async_call(eid.split(".")[0], service, {"entity_id": eid, **data}, blocking=True)


async def test_devices_and_readings(ha):
    hass, entry, _ = ha
    devices = {d.name: d for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)}
    assert set(devices) == {"Fan Control", "Rack 1U", "Tower"}
    assert devices["Rack 1U"].via_device_id == devices["Fan Control"].id
    for sid, keys in {FLOOR: ("cpu", "inlet", "fan_speed", "power", "requested"), EXACT: ("cpu", "inlet", "fan_rpm", "fixed_speed")}.items():
        for key in keys:
            assert float(state(hass, entry, sid, key).state) > 0, key
    assert state(hass, entry, FLOOR, "phase").state == "monitoring"
    assert state(hass, entry, FLOOR, "confirmed").state == "unknown"  # nothing is sent while it monitors
    assert state(hass, entry, FLOOR, "reason").state == "nothing is sent to the fans"
    assert state(hass, entry, FLOOR, "problem").state == "off"
    assert entity(hass, entry, FLOOR, "cpu") == "sensor.rack_1u_hottest_cpu"
    keys = {e.unique_id.removeprefix(f"{entry.entry_id}_") for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert not {f"{FLOOR}_{k}" for k in ("mode", "handover", "fixed_speed", "set_speed")} & keys
    assert not {f"{EXACT}_{k}" for k in ("profile", "full_cooling", "extra_cooling", "requested")} & keys


async def test_a_server_driven_by_minimums(ha, programs):
    hass, entry, _ = ha
    asked = lambda: programs[1].call("GET", "/api/floor?server=rack-1u")[1]["runtime"]  # noqa: E731
    profile = state(hass, entry, FLOOR, "profile")
    assert profile.state == "schedule" and "Night" in profile.attributes["options"] and profile.attributes["in_use"] == "Balanced"
    await act(hass, entry, FLOOR, "profile", "select_option", option="Night")
    assert state(hass, entry, FLOOR, "profile").state == "Night"
    assert (await hass.async_add_executor_job(asked))["override"]["profile"] == "night"
    await act(hass, entry, FLOOR, "duration", "set_value", value=10)
    await act(hass, entry, FLOOR, "full_cooling", "turn_on")
    assert state(hass, entry, FLOOR, "full_cooling").state == "on"
    assert float(state(hass, entry, FLOOR, "requested").state) == 100
    full = (await hass.async_add_executor_job(asked))["full"]
    assert full["minutes"] == 10 and 'token "test"' in full["by"]
    await act(hass, entry, FLOOR, "full_cooling", "turn_off")
    await act(hass, entry, FLOOR, "extra_cooling", "set_value", value=20)
    assert float(state(hass, entry, FLOOR, "extra_cooling").state) == 20
    await entry.runtime_data.async_refresh()  # and it stays so with what the central page knows
    await act(hass, entry, FLOOR, "extra_cooling", "set_value", value=0)
    await act(hass, entry, FLOOR, "profile", "select_option", option="schedule")
    assert state(hass, entry, FLOOR, "profile").state == "schedule"
    assert await hass.async_add_executor_job(asked) == {}


async def test_a_server_whose_speed_is_set(ha, programs):
    hass, entry, _ = ha
    there = lambda: programs[1].call("GET", "/api/state?server=tower")[1]  # noqa: E731
    await act(hass, entry, EXACT, "fixed_speed", "set_value", value=44)
    await act(hass, entry, EXACT, "mode", "select_option", option="fixed")
    assert state(hass, entry, EXACT, "mode").state == "fixed"
    s = (await hass.async_add_executor_job(there))["settings"]
    assert (s["mode"], s["fixed_speed"]) == ("fixed", 44)
    await act(hass, entry, EXACT, "handover", "turn_on")
    assert state(hass, entry, EXACT, "handover").attributes["until"]
    assert (await hass.async_add_executor_job(there))["handed_until"]
    await act(hass, entry, EXACT, "handover", "turn_off")
    assert state(hass, entry, EXACT, "handover").state == "off"


async def test_a_sensor_that_turns_up_later(ha):
    hass, entry, _ = ha
    c = entry.runtime_data
    c.async_set_updated_data({**c.data, FLOOR: {**c.data[FLOOR], "drive": 41.0}})
    await hass.async_block_till_done()
    assert float(state(hass, entry, FLOOR, "drive").state) == 41


async def test_a_machine_that_is_gone(ha):
    hass, entry, _ = ha
    c = entry.runtime_data
    c.async_set_updated_data({**c.data, FLOOR: {**c.data[FLOOR], "stale": True, "error": "no recent answer"}})
    await hass.async_block_till_done()
    assert state(hass, entry, FLOOR, "cpu").state == "unavailable"
    assert state(hass, entry, FLOOR, "problem").state == "on"
    assert state(hass, entry, EXACT, "cpu").state != "unavailable"


async def test_a_revoked_token(ha, programs):
    hass, entry, token = ha
    hub = programs[0]
    await hass.async_add_executor_job(hub.call, "POST", "/api/tokens/revoke", {"id": token["id"]})
    with pytest.raises(HomeAssistantError):
        await act(hass, entry, FLOOR, "full_cooling", "turn_on")
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    flow = next(f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth")
    new = await hass.async_add_executor_job(hub.token, "control")
    wrong = await hass.config_entries.flow.async_configure(flow["flow_id"], {"token": "fc_wrong"})
    assert wrong["errors"] == {"base": "invalid_auth"}
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {"token": new["token"]})
    assert (done["type"], done["reason"]) == ("abort", "reauth_successful")
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED and entry.data["token"] == new["token"]


async def test_another_certificate(hass, programs):
    """Whoever takes over the address gets no token, and the user is asked."""
    hub, agent = programs
    token, ca = await hass.async_add_executor_job(hub.token, "control"), (await hass.async_add_executor_job(agent.call, "GET", "/ca.crt"))[1].decode()
    entry = MockConfigEntry(domain=DOMAIN, data={"url": hub.url, "token": token["token"], "ca": ca})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    used = [t for t in (await hass.async_add_executor_job(hub.call, "GET", "/api/integrations"))[1]["tokens"] if t["id"] == token["id"]]
    assert used[0]["used"] == 0
    flow = next(f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth")
    shown = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert shown["step_id"] == "trust"
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert done["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    await hass.config_entries.async_unload(entry.entry_id)


async def test_what_is_refused(hass, programs):
    hub, agent = programs
    widget = (await hass.async_add_executor_job(hub.token, "widget"))["token"]
    start = lambda **d: hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"}, data=d)  # noqa: E731
    assert (await start(url="https://x/with/path", token="t"))["errors"] == {"url": "invalid_url"}
    assert (await start(url="https://127.0.0.1:1", token="t"))["errors"] == {"base": "cannot_connect"}
    flow = await start(url=hub.url, token=widget)
    assert (await hass.config_entries.flow.async_configure(flow["flow_id"], {}))["reason"] == "invalid_auth"


async def test_reconfigure(ha, programs):
    hass, entry, _ = ha
    new = await hass.async_add_executor_job(programs[0].token, "control")
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id})
    assert flow["step_id"] == "reconfigure"
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {"url": entry.data["url"], "token": new["token"]})
    assert done["reason"] == "reconfigure_successful", done  # the same address: its certificate is known
    await hass.async_block_till_done()
    assert "ca" in entry.data and entry.state is ConfigEntryState.LOADED


async def test_diagnostics_hold_no_secret(ha):
    hass, entry, token = ha
    from custom_components.rack_fan_control.diagnostics import async_get_config_entry_diagnostics
    assert await async_setup_component(hass, "diagnostics", {})
    text = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert token["token"] not in text and "127.0.0.1" not in text and "Rack 1U" in text
