"""The fans of the computer this runs on, through its motherboard's fan chip: a PC, a NAS, TrueNAS.

Nuvoton chips (nct6775 and its family, on most boards) run a fan curve of their own in hardware, set by
the BIOS. That curve stays in charge. All that changes is how low it may go: each of its points is
raised to the minimum asked for, and never lowered below what the BIOS set. The chip still speeds the
fans up by its own sensors, and goes on doing so if this program stops, is killed, or the system hangs.

Everything here is sysfs: the driver must be loaded (`modprobe nct6775`), and this program must be
allowed to write pwm*_auto_point*_pwm and nothing else (see docs/install.md)."""

import os
import re

from . import hostsensors
from .drivers import DRIVERS, Driver, DriverError
from .floorserver import FloorServer
from .ilo4 import RAW_MAX, Transport

AUTO = 5  # pwmN_enable: the chip's own curve ("Smart Fan IV")


def number(path):
    try:
        return int(hostsensors._text(path))
    except (TypeError, ValueError):
        return None


def chips(root=None):
    """The folders of fan chips that have a curve of their own to raise."""
    root = os.path.realpath(root or hostsensors.SYSFS_ROOT)
    base, out = os.path.join(root, "class", "hwmon"), []
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return []
    for e in entries:
        folder = os.path.realpath(os.path.join(base, e))
        if folder.startswith(root + os.sep) and (hostsensors._text(os.path.join(folder, "name")) or "").startswith("nct6") \
                and os.path.exists(os.path.join(folder, "pwm1_auto_point1_pwm")):
            out.append(folder)
    return out


class BoardTransport(Transport):
    name, label = "direct", "Motherboard fan chip"

    def __init__(self, root=None):
        self.root, self.folder, self.points = root, None, {}

    def connect(self):
        found = chips(self.root)
        if not found:
            raise DriverError("no supported motherboard fan chip: load its driver with `modprobe nct6775`")
        self.folder = found[0]  # its number changes between boots, so it is looked up again each time

    def patched(self):
        return True

    def path(self, n, what):
        return os.path.join(self.folder, f"pwm{n}_{what}" if what else f"pwm{n}")

    def numbers(self):
        """The headers with a fan that reports its speed, on the chip's own curve."""
        try:
            files = os.listdir(self.folder)
        except OSError as e:
            raise DriverError(f"the fan chip cannot be read: {e.strerror}") from e
        out = []
        for n in sorted(int(m.group(1)) for f in files if (m := re.fullmatch(r"pwm(\d+)", f))):
            if number(self.path(n, "enable")) == AUTO and ((number(os.path.join(self.folder, f"fan{n}_input")) or 0) > 0 or n - 1 in self.points):
                out.append(n)
        return out

    def curve(self, n):
        out = []
        for p in range(1, 9):
            v = number(self.path(n, f"auto_point{p}_pwm"))
            if v is None:
                break
            out.append(v)
        return out

    def channels(self):
        if not self.folder:
            raise DriverError("not connected")
        out = {}
        for n in self.numbers():
            curve = self.curve(n)
            if len(curve) < 2:
                raise DriverError(f"fan header {n} has no curve to raise")
            out[n - 1] = {"pwm": number(self.path(n, "")) or 0, "min": min(curve), "max": RAW_MAX, "lock": 0, "curve": curve}
        return out

    def write_min(self, index, raw):
        """Raise the curve's low points to `raw`. self.points holds the BIOS's own curve: no point goes under it."""
        n, own = index + 1, self.points.get(index)
        if not own:
            raise DriverError(f"the BIOS's own curve of fan header {n} is not known")
        for p in range(len(own), 0, -1):  # from the hot end down, so the curve never falls while it is written
            want, at = max(own[p - 1], raw), self.path(n, f"auto_point{p}_pwm")
            if number(at) == want:
                continue
            try:
                with open(at, "w", encoding="ascii") as f:
                    f.write(str(want))
            except OSError as e:
                raise DriverError(f"fan header {n}: {e.strerror}" + (" (see the install guide: allow writing the fan curve)" if e.errno in (1, 13, 30) else "")) from e


class BoardDriver(Driver):
    kind = "board"
    label = "This computer: motherboard fans"
    vendor = "PC / NAS"
    description = ("A PC or NAS without a BMC, such as TrueNAS: temperatures of its CPU and drives, and minimum speeds for the fans "
                   "on its motherboard. For the computer Fan Control itself runs on.")
    control = True
    semantics = "minimum_floor"
    needs_host = False
    token = None

    def set_auto(self):
        raise DriverError("this server is driven by minimums only")

    def set_speed(self, pct):
        raise DriverError("this server is driven by minimums only")

    def sign_out(self):
        pass

    def read(self):
        temps = [{"name": r["name"], "entity": r["chip"], "value": r["value"], "cpu": r["kind"] == "cpu_package", "ok": True, "warn": r["warn"]}
                 for r in hostsensors.hwmon() if r["value"] is not None]
        if not temps:
            raise DriverError("no temperature sensors found under " + hostsensors.SYSFS_ROOT)
        t = BoardTransport()
        t.connect()
        self.model = board_name()
        fans = [{"name": f"Fan {n}", "rpm": number(os.path.join(t.folder, f"fan{n}_input")), "pct": None, "ok": True, "floor": None} for n in t.numbers()]
        return {"temps": temps, "fans": fans, "watts": None, "power": "on", "inlet": None, "exhaust": None}


def board_name():
    m = hostsensors.machine()
    dmi = os.path.join(hostsensors.SYSFS_ROOT, "class", "dmi", "id")
    board = " ".join(filter(None, (hostsensors._text(os.path.join(dmi, k)) for k in ("board_vendor", "board_name"))))
    product = " ".join(filter(None, m.values()))
    return board if not product or "O.E.M" in product or "System Product" in product else product


class BoardFloorServer(FloorServer):
    KIND = "board"
    WHO = "the motherboard"
    NEEDS = (("CPU packages", "cpu"),)
    CONFIRM = 120  # the chip steps the fans up gently
    KEEPALIVE = 30

    def __init__(self, cfg, transport=None):
        super().__init__(cfg, {"direct": transport or BoardTransport()})
        self.host = "local-board"
        self.cfg_floor = {**self.cfg_floor, "local_host": True, "transport": "direct"}
        self.security = {"override": False, "firmware": "board", "model": board_name(), "uuid": "", "cpu_model": self.cpu_model()}
        self.state["model"] = self.security["model"]
        self.stopped = {}  # header -> when its fan was first seen standing

    @staticmethod
    def cpu_model():
        try:
            with open("/proc/cpuinfo", encoding="utf-8") as f:
                return next((ln.split(":", 1)[1].strip() for ln in f if ln.startswith("model name")), "")
        except OSError:
            return ""

    @staticmethod
    def boot_id():
        return hostsensors._text("/proc/sys/kernel/random/boot_id") or "unknown"

    def polls(self):
        return []

    def identity(self):
        return True, "this computer"

    def poll_log(self):
        """The BIOS sets the chip's curves anew at every start: a new boot is what an iLO restart is."""
        boot = self.boot_id()
        self.log_at = self.clock()
        if self.ilo["epoch"] != boot:
            self.on_reset({"epoch": boot, "at": None, "event": "computer started"}, True)
            self.save_ilo()

    def connect(self):
        if self.active:
            return
        self.poll_log()
        t = self.transports["direct"]
        base = self.ilo["baseline"]
        t.points = {int(i): list(c) for i, c in (base or {}).get("curves", {}).items()}
        t.connect()
        self.active, self.patched = t, True
        rows = t.channels()
        with self.lock:
            untouched = self.ilo["wrote_epoch"] != self.ilo["epoch"]
            if rows and (not base or untouched):
                # the curves as the BIOS set them: nothing here has raised them since the computer started
                self.ilo["baseline"] = {"raw": {str(i): r["min"] for i, r in rows.items()}, "curves": {str(i): r["curve"] for i, r in rows.items()},
                                        "kind": "register", "by": "", "t": self.clock(), "epoch": self.ilo["epoch"], "firmware": "board"}
                t.points = {i: list(r["curve"]) for i, r in rows.items()}
        self.save_ilo()
        self.link.update(state="connected", error=None, since=self.clock(), tried={})
        self.read_registers(first=True)

    def fans(self, now):
        t = self.active
        if not t:
            return [], None
        try:
            rows = []
            for n in t.numbers():
                rpm, pwm = number(os.path.join(t.folder, f"fan{n}_input")), number(t.path(n, ""))
                if rpm:
                    self.stopped.pop(n, None)
                still = rpm == 0 and now - self.stopped.setdefault(n, now) > 15
                rows.append({"n": n, "name": f"Fan {n}", "pct": None if pwm is None else round(pwm * 100 / RAW_MAX, 1), "rpm": rpm, "ok": not still, "t": now,
                             "via": "Motherboard", "raw": pwm, "quality": "ok"})
            return rows, "Local IPMI" if rows else None  # as exact as IPMI: steps of 1/255
        except DriverError:
            return [], None

    def track_duty(self):
        pass

    def believe(self, r):
        if r["kind"] == "board":
            r["name"] += " (as wired)"
        return r

    def unread(self, readings, fresh):  # there is no BMC here: the computer's own sensors are all there is
        return None if any(r["quality"] == "ok" for r in readings) else f"no current reading ({self.host_error or 'no sensor answers'})"

    def readings(self, now):
        out = super().readings(now)
        drives = any(r["kind"] == "storage" for r in out)
        if drives and not self.ilo.get("drives"):
            self.ilo["drives"] = True
            self.save_ilo()
        elif self.ilo.get("drives") and not drives:  # their driver is not loaded any more: that is not a cool drive
            out.append({"key": "host:drivetemp", "name": "Drives", "kind": "storage", "value": None, "crit": None, "warn": None, "source": "Linux hwmon",
                        "needs_lan": False, "t": None, "quality": "absent", "alert": None})
        return out

    def checks(self, now=None):
        now = now or self.clock()
        fans, _ = self.fans(now)
        base, rows = self.ilo["baseline"], self.readings(now)
        missing = [w for w, s in self.NEEDS if not self.good(s, rows)]
        bad = [f["name"] for f in fans if not f["ok"]]
        done = self.ilo["commissioned"]
        err = self.link["error"]

        def row(cid, label, ok, detail, gate=True):
            return {"id": cid, "label": label, "ok": ok, "detail": detail, "gate": gate}
        return [
            row("channels", "Fan chip", bool(fans) if self.active else None, f"{len(fans)} fans on the chip's own curve" if fans else err or "no fan on an automatic header"),
            row("baseline", "BIOS fan curves known", bool(base) and all(str(f["n"] - 1) in base["raw"] for f in fans) if base else None, "kept, and put back when control ends"),
            row("owner", "Only controller", *self.ownership()),
            row("sensors", "Temperatures fresh", not missing, "current" if not missing else "no current reading: " + ", ".join(missing), False),
            row("fans", "Fans healthy", None if not fans else not bad, "all turning" if fans and not bad else "check " + ", ".join(bad) if bad else "not read yet", False),
            row("test", "Test passed", bool(done) and bool(done.get("ok")), done["result"] if done else "the small speed-up test has not run yet", False)]

    @staticmethod
    def good(source, rows):
        from .floor import resolve
        return resolve(source, rows) is not None

    def look_at_pins(self):
        return dict(self.pins)

    def accept_pins(self, ssh, tls, who=""):
        raise ValueError("there is no connection to accept here")

    def reset_ilo(self, who=""):
        raise ValueError("there is no iLO here")


DRIVERS[BoardDriver.kind] = BoardDriver
