"""A server whose fans are driven by minimums only (see ilo4.py and floor.py).

Four threads, so none can hold up another:
  - control: every few seconds, reads this machine's own sensors, decides every fan's minimum, records it;
  - ipmi and redfish: fetch the BMC's readings, each at its own pace;
  - writer: the only one that talks to the fan registers, always towards the newest decision.
The control thread never waits for the network. When it cannot reach the iLO, it goes on deciding and says
that what it wants is not confirmed; the iLO keeps cooling on its own meanwhile."""

import contextlib
import json
import logging
import re
import socket
import threading
import time

from . import floor, hostsensors
from .alerts import alert_config, notify
from .config import DATA_DIR, INTERVAL, read_json, write_json
from .control import DEFAULT_SETTINGS
from .drivers import CertificateChanged, DriverError, _load_pins, bare_host, parse_redfish
from .ilo4 import RAW_MAX, DirectTransport, SSHTransport, TrustError, WriteGate, host_key, pct_of, raw_of
from .server import Server, fan_avg

log = logging.getLogger("fanctl.floor")

HOST_STALE = 45       # s a reading of this machine counts
BMC_STALE = 120       # s one of the BMC's counts
SECURITY_STALE = 600  # s the iLO's word on its security override counts
FIRMWARE = re.compile(r"iLO 4 v?2\.77", re.I)

KIND_OF = ((r"^\d*-?\s*inlet( ambient| temp)?$", "inlet"), (r"\bCPU \d", "cpu_bmc"), (r"DIMM", "memory"),
           (r"\bHD (?!Cont|Cntlr)|Drive", "storage"), (r"^\d+-(PS|P/S|VR|Fuse|Batt)", "power"),
           (r"PCI|LOM|I/O", "expansion"))


def kind_of(name):
    return next((k for pattern, k in KIND_OF if re.search(pattern, name, re.I)), "chassis")


def hm(t):
    return time.strftime("%H:%M", time.localtime(t))


class FloorServer(Server):
    """See the top of this file. boardserver.py builds on it for computers without a BMC."""
    KIND = "ilo"
    WHO = "the iLO"       # what keeps cooling on its own under the minimums
    NEEDS = (("CPU packages", "cpu"), ("inlet", "inlet"))
    CYCLE = 5
    IPMI_EVERY, REDFISH_EVERY, SECURITY_EVERY, LOG_EVERY = 15, 30, 60, 300
    KEEPALIVE = 60        # s between looks at the registers when there is nothing to write
    SETTLE = 6            # s before a fan's duty says anything about a new minimum
    CONFIRM = 45          # s it has to say so
    OBSERVE = 600         # s of duty readings before their lowest can stand in for the native minimums
    BACKOFF = (5, 10, 20, 40, 80, 120)

    def __init__(self, cfg, transports=None):
        super().__init__(cfg)
        self.config_file = DATA_DIR / f"floor-{self.id}.json"
        self.runtime_file = DATA_DIR / f"floor-state-{self.id}.json"
        self.ilo_file = DATA_DIR / f"ilo-{self.id}.json"
        self.floor_changes_file = DATA_DIR / f"floor-changes-{self.id}.json"
        self.known_hosts = DATA_DIR / f"ilo-known-hosts-{self.id}"
        self.clock, self.mono = time.time, time.monotonic
        self.curves, self.smoother, self.target = floor.Curves(), floor.Smoother(), floor.Target()
        self.cfg_floor = self.load_config()
        self.runtime, self.deadline = {}, {}  # what was asked for by hand, and when it ends (monotonic)
        self.load_runtime()
        self.ilo = self.load_ilo()
        self.host_seen, self.host_error = {}, None      # key -> last good reading of this machine
        self.ipmi_seen, self.ipmi_error = None, None
        self.redfish_seen, self.redfish_error = None, None
        self.security, self.security_at, self.security_error = None, 0, None
        self.log_at, self.claims = 0, 0                 # iLO log read at; our own sign-ins not yet seen in it
        self.pins = {"ssh": None, "tls": None}          # what the iLO shows, against what was accepted
        self.pin_error = None
        self.link_lock = threading.RLock()              # one conversation with the registers at a time
        self.write_wake = threading.Event()
        self.gate = WriteGate(self.why_not)
        self.transports = transports or {
            "direct": DirectTransport(),
            "lan": SSHTransport(self.host, cfg.get("username", ""), cfg.get("password", ""), self.known_hosts, cfg.get("ssh_key"))}
        self.active, self.link = None, {"state": "idle", "error": None, "since": 0, "tried": {}, "trust": None}
        self.failures, self.retry_at = 0, 0
        self.registers, self.registers_at = {}, 0       # the PWM table as last shown; {} when it is not
        self.patched = None
        self.visible = None                             # this session shows the table
        self.want = {}                                  # channel -> raw, the newest decision
        self.sent = {}                                  # channel -> {"raw", "at", "state"}
        self.last_ok = None                             # {"t", "raw", "how", "transport"} of the last confirmed write
        self.special = None                             # a deliberate transition that may write: "commission", "release"
        self.commissioning = None
        self.left_raised = None                         # floors left behind on purpose, and why
        self.emergency, self.emergency_cool = None, None
        self.last_hot = None
        self.decision = {"fans": {}, "missing": [], "target": None}
        self.held = {}                                  # fan -> the floor being asked for, after smoothing
        self.settled, self.trail = {}, {}
        self.told = {}                                  # what an alert was already sent about
        self.requests = {}                              # ids of changes already made, so one sent twice counts once
        self.owner = None                               # the socket that marks this BMC as ours on this machine
        self.recorded = 0
        self.duty_low_at = 0
        self.threads = []

    @property
    def control(self):
        return False  # for the code of the other drivers: hand-over, calibration and set_auto are not for this one

    # ---- what is saved

    def load_config(self):
        saved = read_json(self.config_file, None, f"floor settings of {self.name}", corrupt=False)
        if saved is None:
            return floor.default_config(self.KIND)
        try:
            return floor.validate_config(saved, floor.default_config(self.KIND))
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            self.log(f"The saved floor settings are not valid ({e}): monitoring only until they are saved again", "error")
            return floor.default_config(self.KIND)

    def settings(self):
        mode = {"monitor": "monitor", "dry_run": "floor", "control": "floor"}[self.cfg_floor["mode"]]
        return {**DEFAULT_SETTINGS, "mode": mode, "dry_run": self.cfg_floor["mode"] == "dry_run",
                "failsafe_temp": self.cfg_floor["safety"]["cpu_emergency"]}

    def save_config(self, new, who="", note="Settings saved"):
        """Validate and keep a new configuration. The mode is not changed here (see set_mode)."""
        with self.lock:
            new = floor.validate_config({**new, "mode": self.cfg_floor["mode"]}, self.cfg_floor)
            before = self.cfg_floor
            if new == before:
                return new
            write_json(self.config_file, new)
            rows = self.floor_changes()
            rows.append({"t": round(self.clock()), "who": who, "note": note, "config": before})
            write_json(self.floor_changes_file, rows[-self.CHANGES_KEPT:])
            self.cfg_floor = new
        self.log(f"{note}{' by ' + who if who else ''}")
        notify(self, "settings_changed", mode=self.cfg_floor["mode"], failsafe=new["safety"]["cpu_emergency"])
        self.changed()
        return new

    def floor_changes(self):
        rows = read_json(self.floor_changes_file, [], f"floor settings history of {self.name}")
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("config"), dict)] if isinstance(rows, list) else []

    def undo(self, t, who=""):
        """Back to the settings that were in force before the change made at `t`."""
        row = next((r for r in self.floor_changes() if r["t"] == t), None)
        if row is None:
            raise ValueError("that change is not in the history any more")
        return self.save_config({k: v for k, v in row["config"].items() if k != "mode"}, who, f"Settings from before {hm(t)} restored")

    def changed(self):
        """Something a person asked for applies now, not after the slow-down delay; except while it is hot."""
        with self.lock:
            if not self.emergency and self.emergency_cool is None:
                self.smoother.forget()
                self.curves.forget()
        self.wake.set()

    def load_ilo(self):
        d = read_json(self.ilo_file, {}, f"iLO state of {self.name}")
        base = {"epoch": None, "epoch_at": None, "epoch_event": None, "log_seen": 0, "foreign": [], "baseline": None, "accepted": None,
                "wrote_epoch": None, "wrote": {}, "commissioned": None, "pins": {}, "duty_low": {}, "duty_since": None,
                "table": None, "firmware": None}
        return {**base, **(d if isinstance(d, dict) else {})}

    def save_ilo(self):
        try:
            write_json(self.ilo_file, self.ilo)
        except OSError as e:
            log.error("could not save the iLO's state: %s", e, extra={"server": self.id})

    # ---- what was asked for by hand: a target, a boost, full cooling, another profile, a minimum of one's own

    TIMED = ("boost", "target", "full", "override", "absolute")

    def load_runtime(self):
        """Take up again what had not ended. The wall clock is all that survives a restart, so it is checked: one
        that reads earlier than when the request was made proves nothing, and the request then keeps its own
        length from now, which errs towards cooling. One whose time passed is dropped, never replayed."""
        saved = read_json(self.runtime_file, {}, f"requests of {self.name}")
        now, mono = self.clock(), self.mono()
        for key in self.TIMED:
            r = saved.get(key) if isinstance(saved, dict) else None
            if not isinstance(r, dict):
                continue
            try:
                r = self.check_request(key, r)
                until, at = saved[key].get("until"), float(saved[key].get("at") or 0)
            except (ValueError, TypeError, KeyError):
                continue
            if until is not None:
                left = until - now
                if now < at - 60:
                    left = (r["minutes"] or 1) * 60
                    self.log("The clock is behind what was saved: a timed request starts its time again", "warn")
                if left <= 0:
                    self.log(f"{self.describe(key, r)} ended while Fan Control was not running")
                    continue
                self.deadline[key] = mono + min(left, floor.MAX_MINUTES * 60)
            self.runtime[key] = {**r, "at": at, "by": str(saved[key].get("by") or "")[:80],
                                 "until": None if until is None else now + (self.deadline[key] - mono)}

    def check_request(self, key, r, cfg=None):
        minutes = r.get("minutes")
        if minutes is not None:
            minutes = floor.number(minutes, 1, floor.MAX_MINUTES, "the duration in minutes", whole=True)
        cfg, out = cfg or self.cfg_floor, {"minutes": minutes}
        if key == "boost":
            out.update(points=floor.number(r.get("points"), 1, 100, "the extra cooling"), scope=floor.validate_scope(r.get("scope"), cfg["groups"]))
        elif key == "target":
            top = min(90, cfg["safety"]["cpu_emergency"] - 3)
            out.update(celsius=floor.number(r.get("celsius"), 40, top, "the target in °C"), scope=floor.validate_scope(r.get("scope"), cfg["groups"]))
        elif key == "override":
            if r.get("profile") not in cfg["profiles"]:
                raise ValueError("there is no such profile")
            out["profile"] = r["profile"]
        elif key == "absolute":
            out.update(pct=floor.number(r.get("pct"), 1, 100, "the minimum"), scope=floor.validate_scope(r.get("scope"), cfg["groups"]))
        elif key != "full":
            raise ValueError("unknown request")
        return out

    def describe(self, key, r):
        scope = r.get("scope", "all")
        fans = "" if scope == "all" else " on " + (scope[6:] if isinstance(scope, str) else "fans " + ", ".join(map(str, scope)))
        return {"boost": lambda: f"More cooling, +{r['points']:g} points{fans}", "target": lambda: f"Keep under {r['celsius']:g}°C{fans}",
                "full": lambda: "Full cooling", "absolute": lambda: f"Minimum {r['pct']:g}%{fans}",
                "override": lambda: f"Profile {self.cfg_floor['profiles'].get(r['profile'], {}).get('name', r['profile'])}"}[key]()

    def asked(self):
        """What was asked for by hand and holds now, in words and with the seconds left. Under the lock."""
        mono = self.mono()
        return {k: {**v, "left": None if k not in self.deadline else max(0, round(self.deadline[k] - mono)), "text": self.describe(k, v)}
                for k, v in self.runtime.items()}

    def seen_request(self, rid):
        """Whether a change with this id was made already (a double click, a retry after a lost answer)."""
        if not rid:
            return False
        with self.lock:
            now = self.mono()
            self.requests = {k: t for k, t in self.requests.items() if now - t < 600}
            if str(rid)[:64] in self.requests:
                return True
            self.requests[str(rid)[:64]] = now
        return False

    def ask(self, key, body, who=""):
        """Start, or replace, a request. One of each kind: asking again never adds up."""
        r = self.check_request(key, body)
        with self.lock:
            now = self.clock()
            self.deadline.pop(key, None)
            if r["minutes"]:
                self.deadline[key] = self.mono() + r["minutes"] * 60
            self.runtime[key] = {**r, "at": now, "by": who, "until": now + r["minutes"] * 60 if r["minutes"] else None}
            if key == "target":
                self.target.reset()
            self.save_runtime()
        length = f"for {duration(r['minutes'])}" if r["minutes"] else "until cancelled"
        self.log(f"{self.describe(key, r)} {length}" + (f", by {who}" if who else ""))
        self.changed()

    def extend(self, key, minutes, who=""):
        minutes = floor.number(minutes, 1, floor.MAX_MINUTES, "the duration in minutes", whole=True)
        with self.lock:
            r = self.runtime.get(key)
            if not r or not r["until"]:
                raise ValueError("there is nothing with an end to extend")
            self.deadline[key] = min(self.deadline[key] + minutes * 60, self.mono() + floor.MAX_MINUTES * 60)
            r["until"] = self.clock() + self.deadline[key] - self.mono()
            self.save_runtime()
        self.log(f"{self.describe(key, r)} extended until {hm(r['until'])}" + (f", by {who}" if who else ""))

    def cancel(self, keys, who=""):
        with self.lock:
            gone = [(k, self.runtime.pop(k)) for k in keys if k in self.runtime]
            for k in keys:
                self.deadline.pop(k, None)
            self.save_runtime()
        for k, r in gone:
            self.log(f"{self.describe(k, r)} cancelled" + (f" by {who}" if who else ""))
        if gone:
            self.changed()

    def save_runtime(self):
        try:
            write_json(self.runtime_file, self.runtime)
        except OSError as e:
            log.error("could not save the requests: %s", e, extra={"server": self.id})

    def expire(self):
        mono, now, ended = self.mono(), self.clock(), []
        with self.lock:
            for k, end in list(self.deadline.items()):
                if mono >= end:
                    ended.append((k, self.runtime.pop(k, None)))
                    del self.deadline[k]
                elif k in self.runtime and abs(now + end - mono - self.runtime[k]["until"]) > 5:  # the clock was set
                    self.runtime[k]["until"] = now + end - mono
                    ended.append((None, None))
            if ended:
                self.save_runtime()
        for k, r in ended:
            if k and r:
                self.log(f"{self.describe(k, r)} ended; back to the schedule")

    # ---- readings

    def read_host(self, now):
        """This machine's own sensors, when it is the server this iLO belongs to."""
        if not self.cfg_floor["local_host"] or self.identity()[0] is False:
            self.host_seen = {}
            return
        rows = hostsensors.hwmon()
        self.host_error = None if rows else "this machine shows no temperature sensors"
        present = {r["key"] for r in rows}
        for r in rows:
            old = self.host_seen.get(r["key"])
            if r["value"] is not None or old is None:
                self.host_seen[r["key"]] = {**r, "t": now if r["value"] is not None else 0}
        for k in [k for k, r in self.host_seen.items() if k not in present and now - r["t"] > 86400]:
            del self.host_seen[k]

    def poll_ipmi(self):
        if not self.cfg_floor["local_host"]:
            return
        try:
            data = hostsensors.ipmi()
        except hostsensors.HostError as e:
            self.ipmi_error = str(e)
            return
        self.ipmi_seen, self.ipmi_error = {**data, "t": self.clock()}, None
        self.track_duty()

    def poll_redfish(self):
        d = self.driver
        try:
            if d.paths is None:
                d.discover()
            temps, fans, watts = parse_redfish(d.get(d.paths["thermal"]), d.get(d.paths["power"]) if d.paths["power"] else None)
        except (DriverError, KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
            self.counters["bmc_errors"] += 1
            self.redfish_error = str(e) or repr(e)
            self.trust_of(e)
            return
        rows = [{**f, "n": int(m.group(1))} for f in fans if (m := re.search(r"(\d+)\s*$", f["name"]))]
        self.redfish_seen, self.redfish_error = {"temps": temps, "fans": rows, "watts": watts, "t": self.clock()}, None
        self.track_duty()

    def trust_of(self, e):
        if isinstance(e.__cause__, CertificateChanged) or "certificate changed" in str(e):
            self.link["trust"] = "the iLO's TLS certificate is not the one that was accepted"

    def poll_security(self):
        try:
            self.security = self.driver.security()
            self.security_at, self.security_error = self.clock(), None
            self.state["model"] = self.security["model"] or self.state["model"]
            self.pins["tls"] = _load_pins(str(DATA_DIR)).get(bare_host(self.host))
        except (DriverError, KeyError, IndexError, TypeError, AttributeError) as e:
            self.security_error = str(e) or repr(e)
            self.trust_of(e)

    def poll_log(self):
        """The iLO's event log: whether it restarted, which clears every minimum, and who else signed in."""
        try:
            found = self.driver.boots(self.ilo["log_seen"] if self.ilo["epoch"] else 0)
        except (DriverError, KeyError, TypeError, ValueError, AttributeError) as e:
            log.info("the iLO's event log could not be read: %s", e, extra={"server": self.id})
            return
        self.log_at = self.clock()
        reset = found["epoch"] is not None and found["epoch"] != self.ilo["epoch"]
        cleared = found["newest"] < self.ilo["log_seen"]  # someone emptied the log: what it knew is gone
        first = self.ilo["epoch"] is None
        if reset:
            self.on_reset(found, first)
        theirs = []
        for entry in found["logins"]:
            if self.claims > 0 and entry["user"] == self.cfg.get("username"):
                self.claims -= 1
            else:
                theirs.append(entry)
        with self.lock:
            self.ilo["foreign"] = (self.ilo["foreign"] + theirs)[-20:]
            self.ilo["log_seen"] = found["newest"]
        if theirs and not first and not reset:
            self.log(f"Someone else signed in to the iLO over SSH ({theirs[-1]['user']} from {theirs[-1]['from']}); "
                     "the fan minimums are sent again", "warn")
            self.forget_sent()
        if cleared:
            self.log("The iLO's event log was cleared", "warn")
        self.save_ilo()

    def on_reset(self, found, first):
        """The iLO started: every minimum, maximum and lock is back to the firmware's own. A session that still answers
        was opened after that start, since none outlives one: it is kept, because it may be the only one that is shown
        the registers."""
        with self.link_lock:
            kept = False
            if self.active:
                with contextlib.suppress(DriverError):
                    self.active.channels()
                    kept = True
            self.start_over(found, first, kept)
            if kept:
                try:
                    self.read_registers(first=True)
                except DriverError as e:
                    self.drop_link(str(e))

    def start_over(self, found, first, kept):
        with self.lock:
            self.ilo.update(epoch=found["epoch"], epoch_at=found["at"], epoch_event=found["event"], foreign=[], wrote_epoch=None,
                            wrote={}, duty_low={}, duty_since=None, table=None)
            self.sent, self.registers, self.registers_at, self.visible = {}, {}, 0, None
            self.claims = min(self.claims, int(kept))  # sign-ins from before the start are not in what comes after it
        if not first:
            self.log("The iLO restarted: its fan minimums are back to its own; checking everything before setting them again", "warn")
            notify(self, "ilo_reset", detail="Fan minimums are cleared by an iLO restart. They are sent again once the checks pass.")
            if not kept:
                self.drop_link("the iLO restarted")

    def track_duty(self):
        """The lowest speed each fan was seen at while nothing here had raised it. A native minimum cannot be above it."""
        if self.ilo["wrote_epoch"] is not None and self.ilo["wrote_epoch"] == self.ilo["epoch"] or self.ilo["epoch"] is None:
            return
        fans, _ = self.fans(self.clock())
        with self.lock:
            low = self.ilo["duty_low"]
            for f in fans:
                if f["raw"] is not None and f["ok"] and f["quality"] == "ok":
                    k = str(f["n"] - 1)
                    low[k] = min(low.get(k, RAW_MAX), f["raw"])
            if low and not self.ilo["duty_since"]:
                self.ilo["duty_since"] = self.clock()
        if self.clock() - self.duty_low_at > 60:
            self.duty_low_at = self.clock()
            self.save_ilo()

    def fans(self, now):
        """([{"n", "name", "pct", "raw", "ok", "quality", "via", "t"}], source). IPMI gives the duty in steps of
        1/255; Redfish in whole percent."""
        for seen, via in ((self.ipmi_seen, "Local IPMI"), (self.redfish_seen, "iLO Redfish")):
            if seen and seen["fans"] and now - seen["t"] <= BMC_STALE and not (via == "Local IPMI" and self.identity()[0] is False):
                return [{"n": f["n"], "name": f"Fan {f['n']}", "pct": f["pct"], "ok": f["ok"], "t": seen["t"], "via": via,
                         "raw": None if f["pct"] is None else round(f["pct"] * RAW_MAX / 100), "quality": "ok"} for f in seen["fans"]], via
        last = max((s for s in (self.ipmi_seen, self.redfish_seen) if s and s["fans"]), key=lambda s: s["t"], default=None)
        return ([{"n": f["n"], "name": f"Fan {f['n']}", "pct": f["pct"], "ok": f["ok"], "t": last["t"], "via": None, "raw": None,
                  "quality": "stale"} for f in last["fans"]] if last else []), None

    def believe(self, r):
        """A last word on one reading, for a kind of server that knows better."""
        return r

    def readings(self, now):
        """Every temperature, each with where it came from, its age and whether it may be believed."""
        out = []
        for r in self.host_seen.values():
            age = now - r["t"]
            out.append({"key": r["key"], "name": r["name"], "kind": r["kind"], "value": r["value"], "crit": r["crit"], "warn": r["warn"],
                        "source": "Linux hwmon", "needs_lan": False, "t": r["t"] or None,
                        "quality": "ok" if r["value"] is not None and -5 <= age <= HOST_STALE else "stale" if r["t"] else "absent"})
        limits = {t["name"]: t["warn"] for t in (self.redfish_seen or {}).get("temps", [])}
        ours = self.identity()[0] is not False
        rows = {}
        for seen, source, lan in ((self.redfish_seen, "iLO Redfish", True), (self.ipmi_seen if ours else None, "Local IPMI", False)):
            for t in (seen or {}).get("temps", []):
                fresh = -5 <= now - seen["t"] <= BMC_STALE
                fault = t.get("ok") is False or t.get("status") == "unknown"
                quality = "absent" if t["value"] is None else "stale" if not fresh else "fault" if fault else "ok"
                row = {"key": f"bmc:{t['name']}", "name": re.sub(r"^\d+-", "", t["name"]), "kind": kind_of(t["name"]), "value": t["value"],
                       "crit": limits.get(t["name"]), "warn": None, "source": source, "needs_lan": lan, "t": seen["t"], "quality": quality}
                old = rows.get(row["key"])
                # the same sensor of the same chassis over two ways: the local one, unless only the other is good
                if old is None or quality == "ok" or old["quality"] != "ok":
                    rows[row["key"]] = row
        out += rows.values()
        for name, p in sorted(self.pushed.items()):
            out.append({"key": f"push:{name}", "name": name, "kind": "pushed", "value": p["value"], "crit": p["warn"], "warn": None,
                        "source": "Pushed", "needs_lan": True, "t": p["t"], "quality": "ok" if now - p["t"] <= self.PUSH_STALE else "stale"})
        if not self.cfg_floor["local_host"]:  # another machine: its iLO's own CPU sensors are all there is
            for r in out:
                if r["kind"] == "cpu_bmc":
                    r["kind"] = "cpu_package"
        out = [self.believe(r) for r in out]
        for r in out:
            r["alert"] = self.cfg_floor["limits"].get(r["key"])
        return out

    # ---- the checks
    #
    # (ok, text): True, False, or None when it is not known. "gate" checks stand before every write; the rest
    # must also be True to switch control on.

    def identity(self):
        want = self.cfg_floor["host_uuid"]
        there = (self.security or {}).get("uuid")
        here = (self.ipmi_seen or {}).get("uuid")
        if not self.cfg_floor["local_host"]:
            return (True, "a remote server, reached by its address") if there else (None, "the iLO has not said which server it is in")
        if not want:
            return None, "the UUID of this machine is not in the settings; run the installer's check"
        if here and here != want:
            return False, "this machine is not the one in the settings"
        if not there:
            return None, "the iLO has not said which server it is in"
        if there != want:
            return False, "this iLO belongs to another server than this machine"
        return True, "the iLO and this machine report the same UUID"

    def clean_boot(self):
        """Nobody but this program has signed in over SSH since the iLO started."""
        return self.ilo["epoch"] is not None and not self.ilo["foreign"]

    def accepted_now(self):
        a = self.ilo["accepted"]
        return bool(a) and a["epoch"] == self.ilo["epoch"] and all(e["n"] <= a["log_seen"] for e in self.ilo["foreign"])

    def checks(self, now=None):
        now = now or self.clock()
        out = []

        def add(cid, label, ok, detail, gate=True):
            out.append({"id": cid, "label": label, "ok": ok, "detail": detail, "gate": gate})

        trust = self.link["trust"]
        accepted = self.ilo["pins"]
        pins = bool(accepted.get("ssh")) and bool(accepted.get("tls"))
        same = pins and self.pins["tls"] in (None, accepted["tls"]) and self.pins["ssh"] in (None, accepted["ssh"])
        add("pins", "iLO certificate and SSH key", False if trust or (pins and not same) else True if pins else None,
            trust or ("not the ones that were accepted" if pins and not same else "as accepted" if pins else "not accepted yet"))
        ok, why = self.identity()
        add("identity", "Same server", ok, why)
        fresh = self.security and now - self.security_at <= SECURITY_STALE
        fw = (self.security or {}).get("firmware") or ""
        add("firmware", "Unlocked firmware", None if not fw or self.patched is None else bool(FIRMWARE.search(fw)) and self.patched,
            (fw or "not read yet") + ("" if self.patched is None else ", with the fan command" if self.patched else ", without the fan command"))
        override = self.security["override"] if fresh else None
        add("security", "Security override switch off", None if override is None else not override,
            "off" if override is False else "ON: turn the switch off" if override else "not known" + (f" ({self.security_error})" if self.security_error else ""))
        count = self.channel_count()
        fans, _ = self.fans(now)
        listed = [f["n"] for f in fans]
        expected = self.cfg_floor["safety"]["expected_fans"]
        mapped = count and listed == list(range(1, count + 1)) and (expected is None or expected == count)
        add("channels", "Fan channels", None if not count or not fans else bool(mapped),
            f"{count} channels, fans {listed[0]} to {listed[-1]}" if mapped else f"{count or 'no'} channels but fans {listed or 'none'}"
            + (f", expected {expected}" if expected else ""))
        add("caps", "No maximums or locks", *self.caps())
        base = self.ilo["baseline"]
        good = bool(base) and base["firmware"] == fw and (not count or len(base["raw"]) == count)
        add("baseline", "Native minimums known", True if good else None if not base else False if fw else None,
            ("read from the registers" if base["kind"] == "register" else "lowest speed observed, accepted by an admin") if good
            else self.baseline_hint() if not base else f"recorded for {base['firmware']} with {len(base['raw'])} channels")
        add("owner", "Only controller", *self.ownership())
        readings = self.readings(now)
        missing = [w for w, s in self.NEEDS if floor.resolve(s, readings) is None]
        add("sensors", "Temperatures fresh", not missing, f"{' and '.join(w for w, _ in self.NEEDS)} are current" if not missing else "no current reading: " + ", ".join(missing), False)
        bad = [f["name"] for f in fans if not f["ok"] or f["quality"] != "ok"]
        add("fans", "Fans healthy", None if not fans else not bad, "all turning" if fans and not bad else "check " + ", ".join(bad) if bad else "not read yet", False)
        done = self.ilo["commissioned"]
        add("test", "Test passed", None if not done else bool(done.get("ok")) and done["firmware"] == fw,
            f"on {time.strftime('%Y-%m-%d %H:%M', time.localtime(done['t']))}: {done['result']}" if done else "the small speed-up test has not run yet", False)
        return out

    def channel_count(self):
        if self.registers:
            return len(self.registers)
        if self.ilo["baseline"]:
            return len(self.ilo["baseline"]["raw"])
        return len(self.ilo["duty_low"]) or None

    def caps(self):
        table = self.registers or (self.ilo["table"] or {}).get("rows") if (self.ilo["table"] or {}).get("epoch") == self.ilo["epoch"] else self.registers
        if table:
            capped = [int(i) for i, r in table.items() if r["max"] < RAW_MAX]
            locked = [int(i) for i, r in table.items() if r["lock"]]
            if capped or locked:
                return False, "; ".join(filter(None, (f"PWM {', '.join(map(str, capped))} has a maximum below 255" if capped else "",
                                                      f"PWM {', '.join(map(str, locked))} is locked" if locked else ""))) + ". Another tool set this: see the hand-over guide"
            return True, "every maximum is 255 and nothing is locked"
        if self.clean_boot():
            return True, "cleared when the iLO started; nobody else signed in since"
        if self.accepted_now():
            return True, f"not readable in this session; accepted by {self.ilo['accepted']['by'] or 'an admin'}"
        return None, "this iLO session does not show the fan registers" if self.visible is False else "not read yet"

    def baseline_hint(self):
        if self.visible is False:
            low = self.ilo["duty_low"]
            return "this iLO session does not show the fan registers" + (
                f"; the lowest speeds seen since the iLO started are {min(low.values())} to {max(low.values())} of 255" if low else "")
        if self.registers:
            return "read, but someone signed in to the iLO before: an admin has to accept them"
        return "not read yet"

    def ownership(self):
        if self.owner is None and not self.take_owner():
            return False, "another Fan Control on this machine drives the same iLO"
        if self.ilo.get("contested"):
            return False, self.ilo["contested"]
        return True, "one controller"

    def take_owner(self):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind("\0rack-fan-control/" + bare_host(self.host))  # gone with the process, however it ends
            self.owner = s
            return True
        except OSError:
            s.close()
            return False

    def why_not(self, start=False):
        """Why no fan command may be sent now, or None. Asked before every write."""
        mode = self.cfg_floor["mode"]
        if mode != "control" and not self.special:
            return "dry run" if mode == "dry_run" else "monitoring only"
        for c in self.checks():
            if (c["gate"] or start) and c["ok"] is not True and not (c["id"] == "caps" and c["ok"] is None and not start):
                return f"{c['label']}: {c['detail']}"
        return None

    def blockers(self, but=()):
        return [c for c in self.checks() if c["ok"] is not True and c["id"] not in but]

    # ---- deliberate steps by an admin

    def look_at_pins(self):
        """Fetch what the iLO shows, for a person to compare. Nothing is accepted here."""
        fp, line = host_key(self.host)
        self.pins["ssh"], self.pin_line = fp, line
        if self.pins["tls"] is None:
            self.poll_security()
        return dict(self.pins)

    def accept_pins(self, ssh, tls, who=""):
        shown = self.look_at_pins()
        if ssh != shown["ssh"] or not tls or str(tls).replace(":", "").lower() != shown["tls"]:
            raise ValueError("these are not the fingerprints the iLO shows now")
        self.known_hosts.write_text(self.pin_line + "\n")
        self.known_hosts.chmod(0o600)
        with self.lock:
            self.ilo["pins"] = {"ssh": shown["ssh"], "tls": shown["tls"], "by": who, "t": self.clock()}
            self.link["trust"], self.retry_at = None, 0
        self.save_ilo()
        self.log(f"The iLO's certificate and SSH key accepted{' by ' + who if who else ''}")
        self.write_wake.set()

    def accept_baseline(self, who=""):
        """An admin takes responsibility for the native minimums: the ones read although someone signed in before, or
        the lowest speeds observed, which can only be at or above the native ones."""
        now = self.clock()
        with self.lock:
            if self.ilo["epoch"] is None:
                raise ValueError("the iLO's event log does not say when it last started, so nothing is known about its registers")
            if self.registers:
                if self.ilo["wrote_epoch"] == self.ilo["epoch"]:
                    raise ValueError("Fan Control has raised minimums since the iLO started: what the registers hold now is not native")
                if self.caps()[0] is False:
                    raise ValueError(self.caps()[1])
                raw, kind = {str(i): r["min"] for i, r in self.registers.items()}, "register"
            else:
                low, since = self.ilo["duty_low"], self.ilo["duty_since"]
                if not low or not since or now - since < self.OBSERVE:
                    raise ValueError(f"watch the fans for {self.OBSERVE // 60} minutes first")
                raw, kind = dict(low), "duty"
            firmware = (self.security or {}).get("firmware") or ""
            self.ilo["accepted"] = {"by": who, "t": now, "epoch": self.ilo["epoch"], "log_seen": self.ilo["log_seen"]}
            self.ilo["baseline"] = {"raw": raw, "kind": kind, "by": who, "t": now, "epoch": self.ilo["epoch"], "firmware": firmware}
            self.ilo.pop("contested", None)
        self.save_ilo()
        self.log(f"Native minimums accepted by {who or 'an admin'} ({'registers' if kind == 'register' else 'lowest speeds observed'}): "
                 + ", ".join(f"{raw[k]}" for k in sorted(raw, key=int)), "warn")

    def set_mode(self, mode, who=""):
        """Monitoring, dry run or control. Into control only when every check passes; out of it through a hand-back
        that is reported for what it was."""
        if mode not in floor.MODES:
            raise ValueError("mode must be monitor, dry_run or control")
        was = self.cfg_floor["mode"]
        if mode == was:
            return None
        if mode == "control":
            bad = self.blockers()
            if bad:
                raise ValueError("not yet: " + "; ".join(f"{c['label'].lower()}: {c['detail']}" for c in bad))
        result = self.hand_back(who) if was == "control" else None
        with self.lock:
            self.cfg_floor = {**self.cfg_floor, "mode": mode}
            write_json(self.config_file, self.cfg_floor)
            if mode == "control":
                self.left_raised = None
            self.want = {}
        self.log({"monitor": "Monitoring only", "dry_run": "Dry run: decisions are shown, nothing is sent",
                  "control": "Control on: fan minimums follow the profile"}[mode] + (f", set by {who}" if who else ""))
        notify(self, "settings_changed", mode=mode, failsafe=self.cfg_floor["safety"]["cpu_emergency"])
        self.changed()
        return result

    def cool(self, now=None, margin=12):
        """Why the server is too warm, or too little known, to take added cooling away; None when it may be. The test
        asks with a smaller margin: it only ever adds cooling."""
        now = now or self.clock()
        cpu = floor.resolve("cpu", self.readings(now))
        limit = self.cfg_floor["safety"]["cpu_emergency"] - margin
        if self.emergency:
            return self.emergency
        if cpu is None:
            return "the CPU temperature is not known"
        if cpu["value"] >= limit:
            return f"the CPU is at {cpu['value']:.0f}°C, not under {limit:g}°C"
        fans, _ = self.fans(now)
        bad = [f["name"] for f in fans if not f["ok"]]
        return f"{bad[0]} is not healthy" if bad else None

    def hand_back(self, who="", timeout=None):
        """Restore the native minimums when it is cool and the iLO takes it; otherwise leave the raised ones, which
        are safe, and say so. Returns {"restored": bool, "why": text}."""
        base = self.ilo["baseline"]
        if not base or not (self.ilo["wrote_epoch"] == self.ilo["epoch"] and self.ilo["wrote"]):
            return {"restored": True, "why": "nothing had been raised"}
        got = self.link_lock.acquire(timeout=-1 if timeout is None else timeout)
        if not got:
            return self.leave("the iLO connection is busy")
        try:
            self.special = "release"
            why = self.cool()
            if why:
                return self.leave(why)
            try:
                self.connect()
                raw = {int(i): v for i, v in base["raw"].items()}
                self.send(raw, "hand-back")
                if self.visible:
                    self.read_registers()
                    off = [i for i, v in raw.items() if self.registers.get(i, {}).get("min") != v]
                    if off:
                        return self.leave(f"PWM {off[0]} did not take its native minimum")
            except DriverError as e:
                self.drop_link(str(e))
                return self.leave(str(e))
            with self.lock:
                self.ilo["wrote"], self.left_raised = {}, None
                self.sent = {}
            self.save_ilo()
            how = "read back" if self.visible else "sent; this session cannot read them back"
            self.log(f"Native fan minimums restored ({how})")
            return {"restored": True, "why": how}
        finally:
            self.special = None
            self.link_lock.release()

    def leave(self, why):
        raw = {int(i): v for i, v in self.ilo["wrote"].items()}
        self.left_raised = {"raw": raw, "why": why, "t": self.clock()}
        top = pct_of(max(raw.values(), default=0))
        self.log(f"Raised fan minimums (up to {top:g}%) left in place: {why}. {self.WHO[0].upper() + self.WHO[1:]} can still go faster; they last until it restarts", "warn")
        return {"restored": False, "why": why}

    def start_test(self, points=4, who=""):
        """The commissioning test: each channel in turn a few points above what its fan does now, seen in the fan's
        own duty, then back. In its own thread; progress is in self.commissioning."""
        points = floor.number(points, 3, 10, "the test step")
        with self.lock:
            if self.commissioning and self.commissioning["running"]:
                raise ValueError("the test is running already")
            if self.cfg_floor["mode"] == "control":
                raise ValueError("switch control off first")
            bad = self.blockers(but=("test",))
            if bad:
                raise ValueError("not yet: " + "; ".join(f"{c['label'].lower()}: {c['detail']}" for c in bad))
            why = self.cool(margin=0)  # a warm server is no reason to wait: the test only adds cooling
            if why:
                raise ValueError(f"not now: {why}")
            self.commissioning = {"running": True, "rows": [], "points": points, "by": who, "t": self.clock(), "result": "", "ok": None}
        threading.Thread(target=self.run_test, args=(points,), daemon=True, name=f"{self.id}-test").start()

    def duty_after(self, fan, since, enough, timeout):
        """Wait for a duty reading taken after `since` that satisfies `enough`; the last one seen either way."""
        end, last = self.mono() + timeout, None
        while self.mono() < end and not self.stop.is_set():
            fans, _ = self.fans(self.clock())
            f = next((x for x in fans if x["n"] == fan and x["t"] >= since and x["raw"] is not None), None)
            if f:
                last = f["raw"]
                if enough(last):
                    return last, True
            self.stop.wait(0.5)
        return last, False

    def run_test(self, points):
        c, failed, kept = self.commissioning, None, None
        with self.link_lock:
            self.special = "commission"
            try:
                self.log(f"Test started: each fan {points:g} points faster in turn", "warn")
                self.connect()
                fans, _ = self.fans(self.clock())
                step = raw_of(points)
                for f in fans:
                    i, before = f["n"] - 1, f["raw"]
                    test = min(RAW_MAX, before + step)
                    at = self.clock()
                    self.send({i: test}, "test")
                    if self.visible:
                        self.read_registers()
                    shown = self.registers.get(i, {}).get("min") if self.visible else None
                    after, ok = self.duty_after(f["n"], at + self.SETTLE, lambda v, t=test: v >= t - 1, self.CONFIRM)
                    row = {"fan": f["n"], "pwm": i, "before": before, "asked": test, "register": shown, "after": after,
                           "ok": ok and shown in (None, test)}
                    c["rows"].append(row)
                    if not row["ok"]:
                        failed = f"Fan {f['n']} is at {after} of 255 after a minimum of {test}" + (f", register {shown}" if shown is not None else "")
                        break
                    if self.cool(margin=0):
                        failed = self.cool(margin=0)
                        break
                low = {int(i): v for i, v in self.ilo["baseline"]["raw"].items()}
                why = self.cool(margin=6)
                if why and self.visible and not failed and all(self.registers.get(r["pwm"], {}).get("min") == r["asked"] for r in c["rows"]):
                    # the registers prove what was set; what was added stays until it is cooler
                    kept = why
                    self.left_raised = {"raw": {r["pwm"]: r["asked"] for r in c["rows"]}, "why": why, "t": self.clock()}
                elif why:
                    failed = failed or why
                else:
                    at = self.clock()
                    self.send(low, "test, back")
                    if self.visible:
                        self.read_registers()
                    end = self.mono() + self.CONFIRM  # for all of them: they slow down together
                    for row in c["rows"]:
                        row["back"], down = self.duty_after(row["fan"], at + self.SETTLE, lambda v, r=row: v < r["asked"], max(1, end - self.mono()))
                        row["back_register"] = self.registers.get(row["pwm"], {}).get("min") if self.visible else None
                        if not down and self.visible is False and not failed:
                            failed = f"Fan {row['fan']} did not slow down again: its minimum may still be raised"
                    with self.lock:
                        self.ilo["wrote"], self.sent = {}, {}
            except DriverError as e:
                failed = str(e)
                self.drop_link(failed)
            except Exception as e:  # a bug must not look like a pass
                failed = repr(e)
                log.exception("the test failed")
            finally:
                self.special = None
        n = sum(r["ok"] for r in c["rows"])
        result = failed or f"{n} fans followed +{points:g} points" + (f"; they stay there, since {kept}" if kept else "")
        with self.lock:
            c.update(running=False, ok=not failed, result=result, ended=self.clock())
            self.ilo["commissioned"] = {"ok": not failed, "t": self.clock(), "result": result, "points": points, "rows": c["rows"],
                                        "how": "register and duty" if self.visible else "duty", "firmware": (self.security or {}).get("firmware") or ""}
        self.save_ilo()
        self.log(f"Test {'passed' if not failed else 'failed'}: {result}", "info" if not failed else "error")
        self.write_wake.set()

    def reset_ilo(self, who=""):
        """Restart the iLO itself, not the server, so its registers are native and this program's session is the first
        and can read them. Only ever by hand."""
        self.log(f"iLO restart requested by {who or 'an admin'}: the server keeps running, its management is gone for a minute or two", "warn")
        with self.link_lock:
            self.drop_link("the iLO is restarting")
            manager = self.driver.get("/redfish/v1/Managers/")["Members"][0]["@odata.id"].rstrip("/")
            self.driver._get(f"{manager}/", "POST", {"Action": "Reset"})
            self.retry_at = self.mono() + 45
        self.driver.token, self.log_at = None, 0

    # ---- the writer

    def drop_link(self, why=None):
        with self.link_lock:
            if self.active:
                with contextlib.suppress(Exception):
                    self.active.close()
            self.active, self.visible = None, None
            self.registers = {}
            self.link.update(state="reconnecting", error=why)
            with self.lock:
                for s in self.sent.values():
                    if s["state"] == "sent":
                        s["state"] = "unknown"  # it may or may not have arrived: read or sent again, never assumed

    def connect(self):
        """Use the way to the registers that works: the direct one if there is one, else the LAN. A refused identity
        stops here; it is never a reason to try another way."""
        choice = self.cfg_floor["transport"]
        if self.active and choice not in ("auto", self.active.name):
            self.drop_link("the connection setting changed")
        if self.active:
            return
        if self.link["trust"]:
            raise TrustError(self.link["trust"])
        if not self.ilo["pins"].get("ssh"):
            raise DriverError("the iLO's SSH key has not been accepted yet")
        errors = {}
        for name in (("direct", "lan") if choice == "auto" else (choice,)):
            t = self.transports[name]
            try:
                t.connect()
                if name == "lan":
                    self.claims += 1
                self.patched = t.patched()
                if self.patched is False:
                    raise DriverError("the iLO does not have the fan command")
                self.active = t
                self.link.update(state="connected", error=None, since=self.clock(), tried=errors)
                self.log_at = 0  # a connection that had to be made again may mean the iLO restarted: ask its log now
                self.read_registers(first=True)
                return
            except TrustError as e:
                t.close()
                self.active = None
                self.link["trust"] = str(e)
                self.log(f"Security: {e}", "error")
                raise
            except DriverError as e:
                t.close()
                self.active = None
                errors[name] = str(e)
                self.link["tried"] = dict(errors)
        raise DriverError("; ".join(errors.values()))

    def read_registers(self, first=False):
        rows = self.active.channels()
        now = self.clock()
        self.registers, self.registers_at, self.visible = rows, now, bool(rows)
        if not rows:
            return
        epoch = self.ilo["epoch"]
        with self.lock:
            self.ilo["table"] = {"epoch": epoch, "t": now, "rows": {str(i): r for i, r in rows.items()}}
            ours = {int(i): v for i, v in self.ilo["wrote"].items()} if self.ilo["wrote_epoch"] == epoch else {}
            untouched = epoch is not None and self.ilo["wrote_epoch"] != epoch
            base = self.ilo["baseline"]
            fw = (self.security or {}).get("firmware") or ""
            plain = all(r["max"] == RAW_MAX and not r["lock"] for r in rows.values())
            if untouched and plain and self.clean_boot() and fw and (not base or base["kind"] != "register" or base["epoch"] != epoch):
                self.ilo["baseline"] = {"raw": {str(i): r["min"] for i, r in rows.items()}, "kind": "register", "by": "", "t": now,
                                        "epoch": epoch, "firmware": fw}
                self.log("Native fan minimums read: " + ", ".join(str(r["min"]) for _, r in sorted(rows.items())))
            native = {int(i): v for i, v in (self.ilo["baseline"] or {"raw": {}})["raw"].items()}
            for i, s in self.sent.items():
                if rows.get(i, {}).get("min") == s["raw"]:
                    s.update(state="register", seen=now)
            busy = {i for i, x in self.sent.items() if x["state"] in ("sent", "unknown")}
            odd = {i: r["min"] for i, r in rows.items() if ours and i not in busy
                   and r["min"] not in (ours.get(i, native.get(i)), self.sent.get(i, {}).get("raw"))}
        if odd and not first:
            if all(r["min"] == native.get(i) for i, r in rows.items()):
                self.log("Every minimum is back to native: the iLO seems to have restarted", "warn")
                self.log_at = 0
                self.forget_sent()
            else:
                i, v = next(iter(odd.items()))
                self.ilo["contested"] = f"PWM {i} has a minimum of {v} that Fan Control did not set"
                self.log(f"{self.ilo['contested']}: another controller? Not sending anything more", "error")
                notify(self, "control_lost", detail=self.ilo["contested"])
        self.save_ilo()

    def forget_sent(self):
        with self.lock:
            for s in self.sent.values():
                s["state"] = "unknown"

    def send(self, raw, reason):
        """Write minimums, the biggest rise first, through the gate. Stops at the first that fails."""
        base = self.ilo["baseline"]
        self.gate.lowest = {int(i): v for i, v in base["raw"].items()} if base else {}
        for i in sorted(raw, key=lambda i: (self.sent.get(i, {}).get("raw", 0) - raw[i], i)):
            v = max(raw[i], self.gate.lowest.get(i, 0))
            with self.lock:
                self.ilo["wrote_epoch"] = self.ilo["epoch"]
                self.ilo["wrote"][str(i)] = v
                self.sent[i] = {"raw": v, "at": self.clock(), "state": "sent"}
            try:
                self.gate.write(self.active, i, v)
                self.counters["fan_commands"] += 1
            except DriverError:
                self.counters["fan_commands_refused"] += 1
                with self.lock:
                    self.sent[i]["state"] = "unknown"
                raise
            log.debug("PWM %d minimum %d (%s)", i, v, reason, extra={"server": self.id})
        self.save_ilo()

    def pending(self):
        with self.lock:
            return {i: v for i, v in self.want.items()
                    if self.sent.get(i, {}).get("raw") != v or self.sent[i]["state"] in ("unknown", "failed")}

    def writer_turn(self):
        """One look at the registers' side: connect, reconcile, bring the minimums to the newest decision."""
        with self.link_lock:
            if self.commissioning and self.commissioning["running"]:
                return
            self.connect()
            if self.link["trust"]:
                raise TrustError(self.link["trust"])
            if self.cfg_floor["mode"] == "control" and not self.stop.is_set():
                if self.visible and any(s["state"] == "unknown" for s in self.sent.values()):
                    self.read_registers()  # what really is there, before anything is sent again
                    with self.lock:
                        for i, s in self.sent.items():
                            if s["state"] == "unknown" and i in self.registers:
                                s.update(raw=self.registers[i]["min"], state="register", seen=self.clock())
                todo = self.pending()
                if todo and self.why_not() is None:
                    while todo and not self.stop.is_set():  # always towards the newest decision, one channel at a time
                        i = max(todo, key=lambda k: (todo[k] - self.sent.get(k, {}).get("raw", 0), -k))
                        self.send({i: todo[i]}, "profile")
                        todo = {k: v for k, v in self.pending().items() if k != i or v != todo[i]}
                    if self.visible:
                        self.read_registers()
                        self.after_readback()
            if self.clock() - self.registers_at >= self.KEEPALIVE:
                self.read_registers()

    def after_readback(self):
        now = self.clock()
        with self.lock:
            for i, s in self.sent.items():
                if s["state"] == "sent":  # shown, and not what was sent
                    s["state"] = "failed"
                    raise DriverError(f"PWM {i} has a minimum of {self.registers.get(i, {}).get('min')} after {s['raw']} was sent")
            self.last_ok = {"t": now, "raw": {i: s["raw"] for i, s in self.sent.items()}, "how": "register", "transport": self.active.name}

    def confirm_by_duty(self, now):
        """A minimum is also proven by the fan: at or above it, a few seconds on. And one it falls under is gone."""
        fans, via = self.fans(now)
        if not via:
            return
        slack = 1 if via == "Local IPMI" else 4  # Redfish rounds to whole percent
        lost = []
        with self.lock:
            for f in fans:
                s = self.sent.get(f["n"] - 1)
                if not s or f["raw"] is None or f["t"] < s["at"] + self.SETTLE or s["state"] in ("unknown", "failed"):
                    continue
                if f["raw"] >= s["raw"] - slack:
                    s["low"] = 0
                    s["duty_at"] = f["t"]
                    if s["state"] == "sent":
                        s["state"] = "duty"
                        self.last_ok = {"t": f["t"], "raw": {i: x["raw"] for i, x in self.sent.items()}, "how": "duty",
                                        "transport": self.active.name if self.active else None}
                elif f["t"] != s.get("low_at"):
                    s["low"], s["low_at"] = s.get("low", 0) + 1, f["t"]
                    if s["low"] >= 2 and now - s["at"] > self.CONFIRM:
                        s["state"], s["low"] = "failed", 0
                        lost.append((f["n"], f["raw"], s["raw"]))
        if lost:
            n, have, asked = lost[0]
            self.log(f"Fan {n} is at {pct_of(have):g}% although its minimum was set to {pct_of(asked):g}%: checking whether the iLO restarted", "error")
            self.log_at = 0  # read the iLO's log now
            self.write_wake.set()

    def write_loop(self):
        while not self.stop.is_set():
            wait = 5
            if self.mono() >= self.retry_at:
                try:
                    self.writer_turn()
                    self.failures = 0
                except Exception as e:
                    if not isinstance(e, DriverError):
                        log.exception("the writer failed")
                    trust = isinstance(e, TrustError)
                    first = self.link["error"] != str(e)
                    self.drop_link(str(e) or repr(e))
                    self.link["state"] = "refused" if trust else "reconnecting"
                    delay = 300 if trust else self.BACKOFF[min(self.failures, len(self.BACKOFF) - 1)]
                    self.failures += 1
                    self.retry_at = self.mono() + (min(delay, 15) if self.emergency and not trust else delay)
                    if first and (self.cfg_floor["mode"] == "control" or trust):
                        self.log(f"Fan registers not reachable: {e}", "error")
            self.write_wake.wait(wait)
            self.write_wake.clear()

    # ---- pollers

    def poll_loop(self, jobs):
        due = {name: 0 for name, _, _ in jobs}
        while not self.stop.is_set():
            for name, every, fn in jobs:
                if self.mono() >= due[name] or (name == "log" and self.log_at == 0):
                    due[name] = self.mono() + every
                    try:
                        fn()
                    except Exception:
                        log.exception("%s: %s failed", self.id, name)
            self.stop.wait(1)

    # ---- the control loop

    def cycle(self):
        now, t = self.clock(), self.mono()
        self.tick = time.monotonic()
        self.expire()
        self.read_host(now)
        readings = self.readings(now)
        fans, _ = self.fans(now)
        self.confirm_by_duty(now)
        self.check_emergency(readings, t)
        numbers = [f["n"] for f in fans] or sorted(int(i) + 1 for i in (self.ilo["baseline"] or {"raw": self.ilo["duty_low"]})["raw"])
        native = {int(i) + 1: pct_of(v) for i, v in (self.ilo["baseline"] or {"raw": {}})["raw"].items()}
        cfg = self.cfg_floor
        profile, entry = self.profile_now(now)
        trouble = self.fan_trouble(fans)
        with self.lock:
            runtime = self.runtime_view()
            d = floor.demand(cfg, profile, self.averaged(readings, t), numbers, native, runtime, self.curves, self.target, t, self.emergency, trouble)
            want, sm = {}, cfg["smoothing"]
            for n in numbers:
                pct = self.smoother.step(n, d["fans"][n]["want"], t, sm["hold"], sm["down_rate"])
                d["fans"][n]["floor"] = round(pct, 1)
                want[n - 1] = self.quantise(n, pct, t)
            self.decision = d
            self.held = {i + 1: v for i, v in want.items()}
            ready = cfg["mode"] == "control" and self.ilo["baseline"] is not None
            self.want = {i: max(v, self.ilo["baseline"]["raw"].get(str(i), 0)) for i, v in want.items()} if ready else {}
        if self.pending():
            self.write_wake.set()
        self.publish(now, readings, fans, profile, entry, d)

    def averaged(self, readings, t):
        """The same readings with CPU temperatures averaged over a few seconds, for the curves only: each task makes
        them jump and the fans would follow. Near the emergency limit, and for the emergency itself, they count as read."""
        span, near = self.cfg_floor["smoothing"]["average"], self.cfg_floor["safety"]["cpu_emergency"] - 8
        out = []
        for r in readings:
            if r["kind"] == "cpu_package" and r["quality"] == "ok":
                trail = self.trail.setdefault(r["key"], [])
                trail.append((t, r["value"]))
                trail[:] = [p for p in trail if t - p[0] <= span] or trail[-1:]
                if r["value"] < near:
                    r = {**r, "value": sum(v for _, v in trail) / len(trail)}
            out.append(r)
        return out

    def quantise(self, n, pct, t):
        """Register values that do not chatter: up at once, down in steps worth a command."""
        raw, have = raw_of(min(100, pct)), self.held.get(n)
        if have is None or raw >= have:
            self.settled.pop(n, None)
            return raw
        since = self.settled.setdefault(n, t)
        if have - raw >= 5 or t - since >= 60:
            self.settled.pop(n, None)
            return raw
        return have

    def runtime_view(self):
        r = {k: v for k, v in self.runtime.items() if k in ("boost", "target")}
        r["full"] = "full" in self.runtime
        a = self.runtime.get("absolute")
        r["absolute"] = {json.dumps(a["scope"]): a["pct"]} if a else {}
        return r

    def profile_now(self, now):
        if "override" in self.runtime and self.runtime["override"]["profile"] in self.cfg_floor["profiles"]:
            return self.runtime["override"]["profile"], None
        return floor.scheduled(self.cfg_floor, now)

    def fan_trouble(self, fans):
        out = [f"{f['name']} failed" for f in fans if not f["ok"]]
        expected = self.cfg_floor["safety"]["expected_fans"]
        if expected and fans and len(fans) < expected:
            out.append(f"only {len(fans)} of {expected} fans are reported")
        if self.fans_failed != {f["name"] for f in fans if not f["ok"]}:
            for name in {f["name"] for f in fans if not f["ok"]} - self.fans_failed:
                self.log(f"{name} failed", "error")
                notify(self, "fan_failed", fan=name, rpm="a fault")
            self.fans_failed = {f["name"] for f in fans if not f["ok"]}
        return out

    def check_emergency(self, readings, t):
        limit = self.cfg_floor["safety"]["cpu_emergency"]
        cpu = floor.resolve("cpu", readings)
        if cpu:
            self.last_hot = cpu["value"]
            if cpu["value"] >= limit:
                self.emergency, self.emergency_cool = f"{cpu['name']} at {cpu['value']:.0f}°C: emergency cooling", None
                return
            if self.emergency:
                if cpu["value"] >= limit - 5:
                    self.emergency_cool = None
                else:
                    self.emergency_cool = t if self.emergency_cool is None else self.emergency_cool
                    if t - self.emergency_cool >= 60:
                        self.emergency = self.emergency_cool = None
        elif self.last_hot is not None and self.last_hot >= limit - 10:
            self.emergency = "the CPU temperature was lost while it was hot"

    def phase(self):
        """One word for what is going on, for a person."""
        mode, why = self.cfg_floor["mode"], None
        if self.commissioning and self.commissioning["running"]:
            return "testing", "each fan a little faster in turn"
        if self.special == "release":
            return "handover", "restoring the native minimums"
        if mode == "monitor":
            return "monitoring", "nothing is sent to the fans" if not self.left_raised else f"raised minimums were left in place: {self.left_raised['why']}"
        if mode == "dry_run":
            return "dry run", "decisions are shown, nothing is sent"
        why = self.why_not()
        if self.link["state"] == "refused" or self.link["trust"]:
            return "security", self.link["trust"] or self.link["error"]
        if self.link["state"] != "connected":
            return "reconnecting", self.link["error"] or "connecting"
        if why:
            return "degraded", why
        states = {s["state"] for s in self.sent.values()}
        if self.emergency:
            return "emergency", self.emergency
        if self.decision["missing"] or self.fans_failed:
            return "failsafe", f"no reading to trust: {', '.join(self.decision['missing'])}" if self.decision["missing"] else f"{sorted(self.fans_failed)[0]} failed"
        if "failed" in states:
            return "degraded", "a fan does not follow its minimum"
        return "active", "minimums confirmed" if states and states <= {"register", "duty"} and not self.pending() else "minimums being confirmed"

    def confirmed(self):
        """The highest minimum known to be in force, in percent, or None."""
        rows = [s["raw"] for s in self.sent.values() if s["state"] in ("register", "duty")]
        return pct_of(max(rows)) if rows and self.link["state"] == "connected" and self.cfg_floor["mode"] == "control" else None

    def unread(self, readings, fresh):
        """What is wrong when the BMC has said nothing for a while, or None."""
        return None if fresh else f"no current reading ({self.redfish_error or self.ipmi_error or 'no answer'})"

    def publish(self, now, readings, fans, profile, entry, d):
        """State, history, events and alerts of one cycle."""
        cpu = floor.resolve("cpu", readings)
        inlet, drive = floor.resolve("inlet", readings), floor.resolve("storage", readings)
        phase, why = self.phase()
        top = max(d["fans"].items(), key=lambda kv: kv[1]["floor"], default=None)
        reason = top[1]["why"] if top else "waiting for the first readings"
        mode = self.cfg_floor["mode"]
        fresh = [s for s in (self.ipmi_seen, self.redfish_seen) if s and now - s["t"] <= BMC_STALE]
        error = self.unread(readings, fresh) if now - self.recorded_start > 60 else None
        watts = next((s["watts"] for s in fresh if s.get("watts") is not None), None)
        sensors = {"temps": [{"name": r["name"], "entity": r["source"], "value": r["value"], "cpu": r["kind"] == "cpu_package", "ok": r["quality"] != "fault",
                              "warn": r["crit"]} for r in readings if r["quality"] == "ok" and r["kind"] != "cpu_core"],
                   "fans": [{"name": f["name"], "rpm": f.get("rpm"), "pct": f["pct"], "ok": f["ok"], "floor": None} for f in fans if f["quality"] == "ok"],
                   "watts": watts, "power": "on", "inlet": inlet["value"] if inlet else None, "exhaust": None, "faults": []}
        failsafe = phase in ("emergency", "failsafe")
        with self.lock:
            prev = self.state["effective"], self.state["failsafe"], self.state["error"]
            self.state.update(sensors=sensors, cpu_temp=cpu["value"] if cpu else None, updated=now, error=error, power="on",
                              effective="monitor" if mode == "monitor" else "floor", applied_speed=self.confirmed(),
                              target_speed=top[1]["floor"] if top else None, reason=reason if mode != "monitor" else why, failsafe=failsafe,
                              dry_run=mode == "dry_run", phase=phase, phase_why=why, profile=profile, entry=entry, following=None,
                              drive=drive["value"] if drive else None)
            if now - self.recorded >= INTERVAL - 1:
                self.recorded = now
                packages = [r for r in readings if r["kind"] == "cpu_package"]
                point = {"t": round(now), "cpu": self.state["cpu_temp"], "speed": self.state["applied_speed"], "inlet": sensors["inlet"],
                         "exhaust": None, "rpm": fan_avg(sensors["fans"], "rpm"), "fanpct": fan_avg(sensors["fans"], "pct"), "watts": watts,
                         "target": (d["target"] or {}).get("celsius"), "req": self.state["target_speed"], "prof": profile,
                         "alarm": phase if phase in ("emergency", "failsafe", "degraded", "security", "reconnecting") else None}
                if drive:
                    point["drive"] = drive["value"]
                for i, r in enumerate(packages[:4]):
                    point[f"p{i}"] = r["value"] if r["quality"] == "ok" else None
                self.record(point)
        self.tell(now, readings, phase, why, reason, prev, error, d, profile, entry, inlet)

    recorded_start = 0

    def once(self, key, on, message=None, kind=None, level="warn", **values):
        """Log and alert when something begins; say nothing more until it ended."""
        was = self.told.get(key)
        if on and not was:
            self.told[key] = True
            if message:
                self.log(message, level)
            if kind:
                notify(self, kind, detail=message or "", **values)
        elif not on:
            self.told.pop(key, None)
        return bool(was) and not on

    def tell(self, now, readings, phase, why, reason, prev, error, d, profile, entry, inlet):
        name = self.cfg_floor["profiles"][profile]["name"]
        if self.told.get("profile") != profile:
            if "profile" in self.told:
                self.log(f"Profile {name}" + (f" ({entry})" if entry else ""))
            self.told["profile"] = profile
        if self.told.get("phase") != phase:
            self.told["phase"] = phase
            self.log(f"{phase.capitalize()}: {why}", "error" if phase in ("emergency", "security") else "warn" if phase in ("failsafe", "degraded", "reconnecting") else "info")
        controlling = self.cfg_floor["mode"] == "control"
        lost = controlling and phase in ("reconnecting", "degraded", "security")
        since = self.told.setdefault("lost_since", now) if lost else self.told.pop("lost_since", None) and None
        if self.once("control_lost", lost and (phase == "security" or now - since > 60), f"New fan minimums cannot be confirmed: {why}. {self.WHO[0].upper() + self.WHO[1:]} keeps cooling on its own.",
                     "control_lost", "error"):
            self.log("Fan minimums are confirmed again")
            notify(self, "recovered")
        self.once("raised", phase in ("emergency", "failsafe"), f"Fans raised: {why}", "floor_failsafe", "error")
        if self.once("unreadable", bool(error), error, None, "error"):
            notify(self, "recovered")
        if error and not prev[2]:
            notify(self, "unreachable", error=error)
        limit = self.cfg_floor["safety"]["inlet_alert"]
        if inlet and (inlet["value"] >= limit or (self.told.get("inlet") and inlet["value"] >= limit - 2)):
            self.once("inlet", True, f"Inlet air at {inlet['value']:.0f}°C: fans cannot cool the room. Check ventilation or air conditioning.")
            if not self.told.get("inlet_sent"):
                self.told["inlet_sent"] = True
                notify(self, "inlet_hot", inlet=f"{inlet['value']:.0f}", inlet_threshold=f"{limit:g}")
        elif inlet:
            self.told.pop("inlet", None)
            self.told.pop("inlet_sent", None)
        for r in readings:
            if r["alert"] is not None and r["quality"] == "ok":
                on = r["value"] >= r["alert"] or (self.told.get(r["key"]) and r["value"] >= r["alert"] - 2)
                self.once(r["key"], on, f"{r['name']} at {r['value']:.0f}°C, over your {r['alert']:g}°C alert", "sensor_hot")
        hot = alert_config()["hot_threshold"]
        cpu = self.state["cpu_temp"]
        if cpu is not None:
            self.once("hot", cpu >= hot or (self.told.get("hot") and cpu >= hot - 3), None, "hot")
        tg = d["target"]
        if tg:
            self.once("unmet", tg["unmet"], f"{tg['celsius']:g}°C cannot be reached: the fans are at their most and it is still warmer", "target_unmet")
        else:
            self.told.pop("unmet", None)
        if self.logged is None or abs((self.state["target_speed"] or 0) - self.logged) >= 5:
            self.logged = self.state["target_speed"] or 0
            if self.cfg_floor["mode"] != "monitor":
                self.log(f"{'Dry run: would ask' if self.state['dry_run'] else 'Asking'} for at least {self.logged:g}% ({reason})")

    # ---- life

    def start(self):
        self.recorded_start = self.clock()
        self.load_history()
        self.take_owner()
        self.log(f"Started: {self.driver.label}, {self.host}, {self.cfg_floor['mode'].replace('_', ' ')}")
        notify(self, "started")
        if self.cfg_floor["mode"] == "control":  # what is in the registers is not known until it is read or sent again
            self.sent = {int(i): {"raw": v, "at": 0, "state": "unknown"} for i, v in self.ilo["wrote"].items()}
        jobs = [("control", self.run, ()), ("writer", self.write_loop, ()), *((name, self.poll_loop, (rows,)) for name, rows in self.polls())]
        self.threads = [threading.Thread(target=fn, args=args, daemon=True, name=f"{self.id}-{name}") for name, fn, args in jobs]
        self.thread = self.threads[0]
        for t in self.threads:
            t.start()

    def polls(self):
        """[(thread name, [(job, every, function)])]: what is fetched apart from the control loop."""
        out = [("redfish", [("security", self.SECURITY_EVERY, self.poll_security), ("log", self.LOG_EVERY, self.poll_log),
                            ("redfish", self.REDFISH_EVERY, self.poll_redfish)])]
        if hostsensors.IPMI_SOCKET:
            out.append(("ipmi", [("ipmi", self.IPMI_EVERY, self.poll_ipmi)]))
        return out

    def run(self):
        while not self.stop.is_set():
            try:
                self.cycle()
                self.last_bug = None
            except Exception as e:  # the last minimums stay, which is safe; the bug is told once
                if repr(e) != self.last_bug:
                    self.last_bug = repr(e)
                    log.exception("the control loop failed")
                    self.log(f"Controller error: {e!r}; the last fan minimums stay, {self.WHO} can still go faster", "error")
                    notify(self, "controller_error", error=repr(e))
            if time.time() - self.saved > 300:
                self.save_history()
            self.wake.wait(self.CYCLE)
            self.wake.clear()

    def release(self, timeout=None):
        """On stop. See hand_back: native minimums when cool and possible, else the raised ones stay."""
        self.stop.set()
        self.wake.set()
        self.write_wake.set()
        ok = True
        if self.cfg_floor["mode"] == "control":
            ok = self.hand_back("shutdown", timeout=25 if timeout is None else max(timeout, 25))["restored"] or self.left_raised is not None
        self.drop_link("stopped")
        self.driver.timeout = 3
        with contextlib.suppress(Exception):
            self.driver.sign_out()
        if self.owner:
            self.owner.close()
            self.owner = None
        return ok

    def push_sensors(self, temps, now):
        super().push_sensors(temps, now)

    def files(self):
        return [self.config_file, self.runtime_file, self.ilo_file, self.floor_changes_file, self.known_hosts]

    # ---- views

    def info(self):
        return {**super().info(), "control": False, "semantics": "minimum_floor", "monitor_reason": ""}

    def summary(self):
        out = super().summary()
        s = self.state
        with self.lock:
            asked = self.asked()
        return {**out, "phase": s.get("phase"), "phase_why": s.get("phase_why"), "requested": s.get("target_speed"), "confirmed": s["applied_speed"],
                "profile": self.cfg_floor["profiles"].get(s.get("profile"), {}).get("name"), "profile_id": s.get("profile"),
                "profiles": [{"id": k, "name": p["name"]} for k, p in self.cfg_floor["profiles"].items()],
                "drive": s.get("drive"), "runtime": asked}

    def links(self, now):
        """The three questions, kept apart: can temperatures be read, can a minimum be sent, can it be verified."""
        readings = self.readings(now)
        local = [r["t"] for r in readings if r["quality"] == "ok" and not r["needs_lan"]]
        lan = [r["t"] for r in readings if r["quality"] == "ok" and r["needs_lan"]]
        up = self.link["state"] == "connected"
        why = self.why_not()
        confirmed = [s for s in self.sent.values() if s["state"] in ("register", "duty")]
        return {
            "read": {"ok": bool(local or lan), "how": " + ".join(filter(None, ["this machine" if local else "", "the iLO" if lan else ""])) or "nothing answers",
                     "t": max(local + lan, default=None), "errors": {k: v for k, v in (("hwmon", self.host_error), ("ipmi", self.ipmi_error), ("redfish", self.redfish_error)) if v}},
            "send": {"ok": up and why is None, "how": (self.active.label if self.active else None), "state": self.link["state"],
                     "why": why or self.link["error"], "t": self.link["since"] or None, "tried": self.link["tried"], "choice": self.cfg_floor["transport"]},
            "verify": {"ok": bool(confirmed) and len(confirmed) == len(self.sent) if self.sent else bool(up and self.visible) or None,
                       "how": "register readback and fan speed" if self.visible else "fan speed only: this session does not show the registers" if self.visible is False else "not connected",
                       "t": (self.last_ok or {}).get("t"), "last": self.last_ok}}

    def view(self):
        """Everything the page shows about this server's floors."""
        now = self.clock()
        with self.lock:
            readings, (fans, via) = self.readings(now), self.fans(now)
            d, s = self.decision, dict(self.state)
            runtime = self.asked()
            base = self.ilo["baseline"] or {"raw": {}}
            rows = []
            for f in fans:
                n = f["n"]
                sent, x = self.sent.get(n - 1), d["fans"].get(n, {})
                known = sent and sent["state"] in ("register", "duty")
                rows.append({**f, "requested": x.get("floor"), "want": x.get("want"), "why": x.get("why"), "parts": x.get("parts", []),
                             "native": pct_of(base["raw"][str(n - 1)]) if str(n - 1) in base["raw"] else None, "native_raw": base["raw"].get(str(n - 1)),
                             "minimum": pct_of(sent["raw"]) if known else None, "minimum_raw": sent["raw"] if sent else None,
                             "state": sent["state"] if sent else None, "at": sent["at"] or None if sent else None, "pwm": n - 1})
            checks = self.checks(now)
            nxt = floor.next_change(self.cfg_floor, now)
            cpus = [r for r in readings if r["kind"] == "cpu_package"]
            return {
                "kind": self.KIND, "now": now, "phase": s.get("phase") or "starting", "phase_why": s.get("phase_why"), "mode": self.cfg_floor["mode"], "model": s["model"],
                "firmware": (self.security or {}).get("firmware"), "cpu_model": (self.security or {}).get("cpu_model"),
                "security": (self.security or {}).get("override") if now - self.security_at <= SECURITY_STALE else None,
                "cpu": s["cpu_temp"], "cpus": cpus, "inlet": (s["sensors"] or {}).get("inlet"), "watts": (s["sensors"] or {}).get("watts"),
                "reason": (max(d["fans"].values(), key=lambda x: x["floor"])["why"] if d["fans"] else None), "requested": s["target_speed"],
                "confirmed": s["applied_speed"], "profile": s.get("profile"), "entry": s.get("entry"), "next": nxt, "target": d["target"],
                "missing": d["missing"], "runtime": runtime, "fans": rows, "fans_via": via, "readings": readings, "links": self.links(now), "checks": checks,
                "ready": all(c["ok"] is True for c in checks), "pins": {"shown": self.pins, "accepted": self.ilo["pins"]},
                "ilo": {k: self.ilo[k] for k in ("epoch", "epoch_at", "epoch_event", "foreign", "baseline", "accepted", "commissioned", "duty_low", "duty_since")},
                "registers": {"rows": self.registers, "t": self.registers_at or None, "visible": self.visible},
                "supplies": (self.ipmi_seen or {}).get("supplies", []), "redundancy": (self.ipmi_seen or {}).get("redundancy"),
                "test": self.commissioning, "left_raised": self.left_raised, "config": self.cfg_floor,
                "changes": [{"t": r["t"], "who": r.get("who", ""), "note": r.get("note", "")} for r in self.floor_changes()[::-1]]}

    def preview(self, key=None, body=None, config=None):
        """What a request or an edited configuration would ask for now. Changes and sends nothing."""
        now = self.clock()
        cfg = floor.validate_config({**config, "mode": self.cfg_floor["mode"]}, self.cfg_floor) if config is not None else self.cfg_floor
        with self.lock:
            runtime = self.runtime_view()
            text, warnings, profile = "", [], self.profile_now(now)[0]
            readings, (fans, _) = self.readings(now), self.fans(now)
            native = {int(i) + 1: pct_of(v) for i, v in (self.ilo["baseline"] or {"raw": {}})["raw"].items()}
            target = floor.Target()
            if key:
                r = self.check_request(key, body or {}, cfg)
                length = f"for {duration(r['minutes'])}" if r["minutes"] else "until cancelled"
                text = {"target": lambda: f"Aim for {r['celsius']:g}°C {length}", "boost": lambda: f"{r['points']:g} points more {length}",
                        "full": lambda: f"All fans to 100% {length}", "override": lambda: f"Profile {cfg['profiles'][r['profile']]['name']} {length}",
                        "absolute": lambda: f"At least {r['pct']:g}% {length}"}[key]()
                if key == "override":
                    profile = r["profile"]
                elif key == "absolute":
                    runtime["absolute"] = {json.dumps(r["scope"]): r["pct"]}
                else:
                    runtime[key] = True if key == "full" else r
                if key == "target":
                    warnings = self.doubts(r["celsius"], readings)
            if profile not in cfg["profiles"]:
                profile = cfg["profile"]
            if "target" in runtime:
                target.goal, target.extra = runtime["target"]["celsius"], self.target.extra
            d = floor.demand(cfg, profile, readings, [f["n"] for f in fans], native, runtime, floor.Curves(), target, self.mono(), self.emergency,
                             [f"{f['name']} failed" for f in fans if not f["ok"]])
        duty = {f["n"]: f["pct"] for f in fans}
        return {"text": text, "warnings": warnings, "missing": d["missing"], "profile": profile,
                "fans": [{"n": n, "floor": round(max(x["want"], native.get(n, 0)), 1), "raw": raw_of(min(100, x["want"])), "why": x["why"], "duty": duty.get(n)} for n, x in d["fans"].items()],
                "floor": round(max((x["want"] for x in d["fans"].values()), default=0), 1)}

    def doubts(self, goal, readings):
        """Honest warnings about a target: cooling is best effort, and air cools nothing below itself."""
        out = []
        inlet, cpu = floor.resolve("inlet", readings), floor.resolve("cpu", readings)
        if inlet and goal < inlet["value"] + 15:
            out.append(f"The air going in is {inlet['value']:.0f}°C; {goal:g}°C is probably out of reach")
        if cpu and cpu["value"] - goal > 12:
            out.append(f"The hottest package is {cpu['value']:.0f}°C now; {goal:g}°C may not be reached even at full speed")
        return out


def duration(minutes):
    if minutes % 1440 == 0:
        n, unit = minutes // 1440, "day"
    elif minutes % 60 == 0:
        n, unit = minutes // 60, "hour"
    else:
        n, unit = minutes, "minute"
    return f"{n:g} {unit}{'' if n == 1 else 's'}"
