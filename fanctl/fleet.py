"""One dashboard for many: other Fan Control installations ("agents"), each looking after its own machine,
shown and controlled from this one.

An agent decides and drives its fans by itself. This side only reads its overview every few seconds and
passes on what a person does here, so losing it, or the network, changes nothing for any fan. An agent
lets a dashboard in with a token of its own kind ("hub") that reaches fans and profiles but not the
agent's accounts, addresses, tokens or backups, and that the agent can revoke.

A server of an agent has the id "<agent>~<its id there>"."""

import contextlib
import http.client
import json
import logging
import re
import socket
import ssl
import threading
import time
from hashlib import sha256
from urllib.parse import urlencode, urlsplit

from .config import DATA_DIR, read_json, write_json

log = logging.getLogger("fanctl.fleet")
FILE = DATA_DIR / "agents.json"
EVERY = 5
STALE = 30
AGENTS = {}
lock = threading.Lock()
# what may be passed on: everything about one server's fans, nothing about the agent itself
PASS = re.compile(r"/api/(state|history|history\.csv|settings|settings/history|sel|sel/clear|calibrate|handover|bmc-profile|smart/forget|floor(/[a-z-]+)?)")


class Unreachable(Exception):
    pass


CHANGED = "its certificate is not the one that was accepted; remove the system and add it again if that is right"


def authority(pem):
    """Trusts what this one authority signed, whatever address it answers at (it may have several)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.load_verify_locations(cadata=pem)
    return ctx


class Agent:
    def __init__(self, row):
        self.row = row
        self.id, self.name = row["id"], row["name"]
        self.overview, self.thermal, self.at, self.error = None, [], 0, None
        self.stop, self.wake = threading.Event(), threading.Event()
        self.told = False

    # ---- talking to it

    def connection(self, timeout):
        u = urlsplit(self.row["url"])
        port = u.port or (443 if u.scheme == "https" else 80)
        if u.scheme == "http":
            return http.client.HTTPConnection(u.hostname, port, timeout=timeout)
        # its certificate is its own: it must be the one accepted when the agent was added, or a renewal
        # signed by the same installation's authority
        if self.row.get("ca"):
            c = http.client.HTTPSConnection(u.hostname, port, timeout=timeout, context=authority(self.row["ca"]))
            try:
                c.connect()
            except ssl.SSLCertVerificationError as e:
                raise Unreachable(CHANGED) from e
            return c
        c = http.client.HTTPSConnection(u.hostname, port, timeout=timeout, context=ssl._create_unverified_context())  # noqa: S323
        c.connect()
        if sha256(c.sock.getpeercert(binary_form=True)).hexdigest() != self.row.get("pin"):
            c.close()
            raise Unreachable(CHANGED)
        return c

    def learn_authority(self):
        """Over the connection whose certificate was just accepted: the authority that signed it, if it did."""
        with contextlib.suppress(OSError, http.client.HTTPException, Unreachable, ValueError):
            c = self.connection(8)
            try:
                c.request("GET", "/ca.crt")
                r = c.getresponse()
                pem = r.read(20_000).decode("ascii")
            finally:
                c.close()
            if r.status != 200 or "BEGIN CERTIFICATE" not in pem:
                return
            u = urlsplit(self.row["url"])
            with socket.create_connection((u.hostname, u.port or 443), timeout=8) as s, authority(pem).wrap_socket(s) as t:
                if sha256(t.getpeercert(binary_form=True)).hexdigest() == self.row["pin"]:
                    self.row["ca"] = pem

    def call(self, method, path, body=None, who="", timeout=10):
        """(status, headers, body bytes). The token goes out only after the certificate was checked."""
        data = None if body is None else json.dumps(body).encode()
        c = None
        try:
            c = self.connection(timeout)
            c.request(method, path, data, {"Authorization": f"Bearer {self.row['token']}", "Accept": "application/json", "X-Fan-Control-User": who[:80],
                                           **({"Content-Type": "application/json"} if data is not None else {})})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read(8_000_000)
        except (OSError, http.client.HTTPException, UnicodeError) as e:
            why = "timed out" if isinstance(e, (socket.timeout, TimeoutError)) else getattr(e, "strerror", None) or str(e) or type(e).__name__
            raise Unreachable(f"{self.name} does not answer ({why})") from e
        finally:
            if c:
                c.close()

    def json(self, path):
        status, _, raw = self.call("GET", path)
        if status in (401, 403):
            raise Unreachable("it does not accept this dashboard's token any more")
        if status != 200:
            raise Unreachable(f"it answered HTTP {status}")
        try:
            out = json.loads(raw)
            if not isinstance(out, dict):
                raise ValueError
            return out
        except ValueError as e:
            raise Unreachable("it is not a Fan Control") from e

    # ---- keeping up with it

    def poll(self):
        try:
            seen = self.json("/api/overview")
            thermal = self.json("/api/v1/thermal").get("servers", [])
            if not isinstance(seen.get("servers"), list):
                raise Unreachable("it is not a Fan Control")
        except Unreachable as e:
            if self.error is None and self.overview is not None:
                log.warning("%s: %s", self.name, e)
            self.error = str(e)
            return False
        if self.error and self.overview is not None:
            log.info("%s answers again", self.name)
        self.overview, self.thermal, self.at, self.error = seen, thermal, time.time(), None
        return True

    def run(self):
        misses = 0
        while not self.stop.is_set():
            misses = 0 if self.poll() else misses + 1
            self.tell()
            self.wake.wait(min(30, EVERY * 2 ** min(misses, 3)))
            self.wake.clear()

    def tell(self):
        """An alert when an agent has been gone for two minutes, and when it is back."""
        gone = bool(self.error) and bool(self.at) and time.time() - self.at > 120
        if gone != self.told:
            self.told = gone
            from .alerts import notify
            notify(Shim(self), "unreachable" if gone else "recovered", error=f"{self.error}. It goes on looking after its own fans." if gone else "")

    # ---- what the dashboard shows

    def servers(self):
        out = []
        old = time.time() - self.at > STALE
        for s in (self.overview or {}).get("servers", []):
            if "~" not in str(s.get("id")):
                out.append({**s, "id": f"{self.id}~{s['id']}", "agent": self.id, "agent_name": self.name, "agent_url": self.row["url"],
                            "error": f"{self.error or 'no recent answer'}. Its fans are still looked after there." if old else s.get("error"), "stale": old})
        return out

    def snapshot(self):
        old = time.time() - self.at > STALE
        return [{**s, "id": f"{self.id}~{s.get('id')}", "path": f"/#/server/{self.id}~{s.get('id')}",
                 **({"health": "stale", "health_reason": "the system does not answer"} if old else {})} for s in self.thermal if isinstance(s, dict)]

    def public(self):
        return {"id": self.id, "name": self.name, "url": self.row["url"], "added": self.row.get("added"), "ok": not self.error and bool(self.at), "error": self.error,
                "last": self.at or None, "version": (self.overview or {}).get("version"), "servers": len(self.servers()), "secure": self.row["url"].startswith("https")}


class Shim:
    """As much of a server as an alert needs."""
    def __init__(self, a):
        self.id, self.name, self.host = a.id, a.name, urlsplit(a.row["url"]).hostname or ""
        self.driver = type("D", (), {"label": "Fan Control agent"})
        self.state = {"model": None, "cpu_temp": None, "effective": None, "applied_speed": None, "reason": "", "error": a.error, "sensors": None}

    def settings(self):
        return {"mode": "agent", "failsafe_temp": 0}


def load():
    rows = read_json(FILE, [], "agents.json")
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and {"id", "name", "url", "token"} <= set(row):
            begin(row)


def begin(row):
    a = Agent(row)
    AGENTS[a.id] = a
    threading.Thread(target=a.run, daemon=True, name=f"agent-{a.id}").start()
    return a


def save():
    write_json(FILE, [a.row for a in AGENTS.values()], private=True)


def clean_url(url):
    url = str(url or "").strip().rstrip("/")
    if "://" not in url:
        url = "https://" + url
    u = urlsplit(url)
    try:
        ok = u.scheme in ("http", "https") and u.hostname and not u.path and not u.query and not u.username and (u.port is None or 0 < u.port < 65536)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("the address looks like https://192.168.1.20:8443")
    return url


def look(url, timeout=8):
    """The certificate an address shows, for a person to compare before a token is sent there."""
    u = urlsplit(clean_url(url))
    if u.scheme == "http":
        return {"url": clean_url(url), "secure": False, "pin": None}
    try:
        with socket.create_connection((u.hostname, u.port or 443), timeout=timeout) as s, \
                ssl._create_unverified_context().wrap_socket(s, server_hostname=u.hostname) as t:  # noqa: S323
            return {"url": clean_url(url), "secure": True, "pin": sha256(t.getpeercert(binary_form=True)).hexdigest()}
    except OSError as e:
        raise ValueError(f"nothing answers over HTTPS at {u.hostname}:{u.port or 443} ({e.strerror or e})") from e


def add(name, url, token, pin):
    """Accept an agent: its address, the token made there, and the certificate the person saw."""
    url, token = clean_url(url), str(token or "").strip()
    if not re.fullmatch(r"fc_[\w-]{20,60}", token):
        raise ValueError("paste the token made on that system (it starts with fc_)")
    if url.startswith("https") and not re.fullmatch(r"[0-9a-f]{64}", str(pin or "")):
        raise ValueError("check the certificate first")
    with lock:
        if any(a.row["url"] == url for a in AGENTS.values()):
            raise ValueError("this system is here already")
        row = {"url": url, "token": token, "pin": pin if url.startswith("https") else None, "added": int(time.time()), "id": "new", "name": "It"}
        probe = Agent(row)
        try:
            seen = probe.json("/api/overview")
        except Unreachable as e:
            raise ValueError(str(e)) from e
        first = next(iter(seen.get("servers") or []), {})
        if row["pin"]:
            probe.learn_authority()
        name = str(name or first.get("name") or urlsplit(url).hostname).strip()
        if not 1 <= len(name) <= 60 or not name.isprintable():
            raise ValueError("give the system a name of 1 to 60 characters")
        from .server import SERVERS, unique_id
        row.update(name=name, id=unique_id(name, {*AGENTS, *SERVERS}))
        a = begin(row)
        save()
    return a


def remove(aid):
    with lock:
        a = AGENTS.pop(aid, None)
        if not a:
            raise ValueError("unknown system")
        a.stop.set()
        a.wake.set()
        save()


def find(server_id):
    """(agent, id there) for the id of an agent's server, else (None, None)."""
    aid, _, sid = str(server_id or "").partition("~")
    a = AGENTS.get(aid)
    return (a, sid) if a and sid else (None, None)


def forward(h, method):
    """Pass a request about an agent's server on to it, and its answer back."""
    a, sid = find(h.query.get("server", [""])[0])
    if a is None:
        return h.send(404, {"error": "unknown server"})
    if not PASS.fullmatch(h.route):
        return h.send(409, {"error": f"this is set on the system itself: {a.row['url']}"})
    query = urlencode([(k, v) for k, vs in h.query.items() if k != "server" for v in vs] + [("server", sid)])
    try:
        status, headers, raw = a.call(method, f"{h.route}?{query}", h.body if method == "POST" else None, h.who(), timeout=60 if method == "POST" else 15)
    except Unreachable as e:
        return h.send(504, {"error": f"{e}. Its fans are still looked after there."})
    if status in (401, 303):
        return h.send(502, {"error": f"{a.name} does not accept this dashboard's token any more"})
    if method == "POST":
        a.wake.set()
    keep = [(k, v) for k, v in headers.items() if k.lower() == "content-disposition" and v.isprintable()]
    ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
    return h.send(status, raw, ctype if ctype.split(";")[0] in ("application/json", "text/csv") else "application/json", headers=keep)


