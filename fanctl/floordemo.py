"""A simulated server with minimum-floor control: to try the page without hardware, and what the tests
drive. SimulatedBMC keeps the registers and fans of a made-up 1U server with seven fans; everything above
it (checks, decisions, writer, page) is the real code."""

import math
import random
import time

from .drivers import DRIVERS, Driver, DriverError
from .floorserver import FloorServer
from .ilo4 import RAW_MAX, Transport, Unverified

UUID = "00000000-0000-4000-8000-00000000d3a0"
NATIVE = (16, 30, 30, 16, 30, 30, 16)


class SimulatedBMC:
    def __init__(self, native=NATIVE):
        self.native, self.own = native, 46     # own: the speed its own control asks for, of 255
        self.visible = True                    # shows the registers to an SSH session
        self.down = self.refuse = self.ignore = False
        self.lose_next = 0                     # writes that arrive while their answer is lost
        self.log = []                          # every write that arrived: (index, raw)
        self.boot = 100
        self.logins = []
        self.duty = [float(self.own)] * len(native)
        self.reset()

    def reset(self):
        self.rows = {i: {"pwm": self.own, "min": m, "max": RAW_MAX, "hyst": 0, "blow": RAW_MAX, "lock": 0} for i, m in enumerate(self.native)}
        self.boot += 1
        self.logins = []

    def fan_duty(self, i):
        r = self.rows[i]
        return min(r["max"], max(r["min"], self.own))


class SimulatedTransport(Transport):
    name, label = "lan", "Simulated iLO"

    def __init__(self, bmc, name="lan"):
        self.bmc, self.name, self.open = bmc, name, False

    def connect(self):
        if self.bmc.down:
            raise DriverError("SSH: the simulated iLO does not answer")
        self.open = True

    def patched(self):
        return True

    def channels(self):
        if self.bmc.down or not self.open:
            raise Unverified("SSH: the connection ended")
        return {i: {**r, "pwm": self.bmc.fan_duty(i)} for i, r in self.bmc.rows.items()} if self.bmc.visible else {}

    def write_min(self, index, raw):
        if self.bmc.down or not self.open:
            raise Unverified("SSH: no answer from the iLO in time")
        if self.bmc.refuse:
            raise DriverError("the iLO refused the command: COMMAND PROCESSING FAILED")
        self.bmc.log.append((index, raw))
        if not self.bmc.ignore:
            self.bmc.rows[index]["min"] = raw
        if self.bmc.lose_next:
            self.bmc.lose_next -= 1
            self.open = False
            raise Unverified("SSH: no answer from the iLO in time")

    def close(self):
        self.open = False


class DemoFloorDriver(Driver):
    kind = "demo-floor"
    label = "Demo server with minimum fan speeds"
    vendor = "Demo"
    description = "Simulated readings and fans, to try minimum fan speed control without hardware."
    control = True
    semantics = "minimum_floor"
    needs_host = False
    paths = None
    token = None

    def set_auto(self):
        raise DriverError("this server is driven by minimums only")

    set_speed = retake = lambda self, pct: DemoFloorDriver.set_auto(self)

    def sign_out(self):
        pass


class DemoFloorServer(FloorServer):
    IPMI_EVERY, REDFISH_EVERY = 5, 15
    SETTLE, OBSERVE = 1, 30

    def __init__(self, cfg, bmc=None):
        self.bmc = bmc or SimulatedBMC()
        super().__init__(cfg, {"direct": SimulatedDirect(), "lan": SimulatedTransport(self.bmc)})
        self.host = self.id  # nothing to reach; names the owner lock
        self.cpu, self.load = 62.0, 0.5
        self.ilo["pins"] = {"ssh": "simulated", "tls": "simulated"}
        if self.cfg_floor["host_uuid"] != UUID:
            self.cfg_floor = {**self.cfg_floor, "local_host": True, "host_uuid": UUID}
        self.at = None

    def physics(self):
        """Heat from a wandering load, taken away by the fans, seen a little late."""
        now = self.clock()
        dt = 1 if self.at is None else min(60, max(0, now - self.at))
        self.at = now
        self.load = 0.45 + 0.25 * math.sin(now / 420) + 0.12 * math.sin(now / 97)
        air = sum(self.bmc.fan_duty(i) for i in self.bmc.rows) / len(self.bmc.rows) / RAW_MAX
        goal = self.room() + 14 + self.load * 50 / (0.55 + 1.9 * air) + random.uniform(-.4, .4)
        self.cpu += (goal - self.cpu) * (1 - math.exp(-dt / 25))
        self.bmc.own = 46 if self.cpu < 72 else round(46 + (self.cpu - 72) * 9)
        for i in self.bmc.rows:
            self.bmc.duty[i] = self.bmc.fan_duty(i)

    def room(self):
        return 27 + 2 * math.sin(self.clock() / 5400)

    def read_host(self, now):
        self.physics()
        for i, off in enumerate((0, -2.4)):
            for name, kind, extra in ((f"CPU package {i}", "cpu_package", 0), *((f"coretemp.{i} Core {c}", "cpu_core", -1 - c % 3) for c in range(4))):
                key = f"host:coretemp/coretemp.{i}/{name.split('.')[-1] if kind == 'cpu_core' else f'Package id {i}'}"
                self.host_seen[key] = {"key": key, "name": name, "kind": kind, "value": round(self.cpu + off + extra, 1), "warn": 82.0, "crit": 100.0,
                                       "chip": "coretemp", "device": f"coretemp.{i}", "t": now}

    def poll_ipmi(self):
        inlet = round(self.room())
        rows = [("01-Inlet Ambient", inlet), ("02-CPU 1", 40), ("03-CPU 2", 40), ("04-P1 DIMM 1-6", inlet + 9), ("08-HD Max", 35), ("10-Chipset", inlet + 20),
                ("13-VR P1", inlet + 17), ("24-HD Controller", inlet + 30), ("27-Front Ambient", inlet + 3), ("21-PCI 1", None)]
        fans = [{"n": i + 1, "name": f"Fan {i + 1}", "pct": round(d * 100 / RAW_MAX, 2), "ok": True} for i, d in enumerate(self.bmc.duty)]
        self.ipmi_seen = {"uuid": UUID, "watts": round(110 + self.load * 180), "redundancy": "Fully Redundant", "supplies": [], "t": self.clock(), "fans": fans,
                          "temps": [{"name": n, "entity": "", "value": None if v is None else float(v), "status": "absent" if v is None else "ok"} for n, v in rows]}
        self.track_duty()

    def poll_redfish(self):
        if self.bmc.down:
            self.redfish_error = "no answer"
            return
        limits = {"01-Inlet Ambient": 42, "08-HD Max": 60, "10-Chipset": 105, "13-VR P1": 115, "24-HD Controller": 100, "04-P1 DIMM 1-6": 89}
        self.redfish_seen = {"t": self.clock(), "watts": None, "fans": [], "temps": [
            {"name": t["name"], "value": t["value"], "ok": True, "warn": limits.get(t["name"])} for t in (self.ipmi_seen or {"temps": []})["temps"] if t["value"]]}
        self.redfish_error = None

    def poll_security(self):
        if self.bmc.down:
            self.security_error = "no answer"
            return
        self.security = {"override": False, "firmware": "iLO 4 v2.77", "model": "1U server (simulated)", "uuid": UUID, "serial": "", "cpu_model": "Simulated CPU"}
        self.security_at, self.security_error = self.clock(), None
        self.state["model"] = self.security["model"]

    def poll_log(self):
        self.log_at = self.clock()
        if not self.bmc.down and self.ilo["epoch"] != self.bmc.boot:
            self.on_reset({"epoch": self.bmc.boot, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), "event": "Power restored to iLO (simulated)."},
                          self.ilo["epoch"] is None)
            self.save_ilo()

    def look_at_pins(self):
        return {"ssh": "simulated", "tls": "simulated"}

    def accept_pins(self, ssh, tls, who=""):
        pass

    def polls(self):
        return [*super().polls()[:1], ("ipmi", [("ipmi", self.IPMI_EVERY, self.poll_ipmi)])]

    def reset_ilo(self, who=""):
        self.log(f"iLO restart requested by {who} (simulated)", "warn")
        self.bmc.reset()
        self.log_at = 0


class SimulatedDirect(Transport):
    name, label = "direct", "Direct (inside the host)"

    def connect(self):
        raise DriverError("this simulated iLO has no host interface")


DRIVERS[DemoFloorDriver.kind] = DemoFloorDriver
