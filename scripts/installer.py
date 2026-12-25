"""Installs, checks, upgrades, rolls back and removes Fan Control: natively under systemd, or as one container.

It never sends anything to a fan. A new installation only monitors; control is switched on afterwards, by a
person, once every check passes. It changes nothing outside the paths below, and installs no package unless told to.

  /opt/rack-fan-control        the program: releases/<version>, and `current` pointing at one
  /etc/rack-fan-control        settings (env) and passwords (secrets/, readable by root only)
  /var/lib/rack-fan-control    its data
  /var/backups/rack-fan-control  a copy of settings and data, made before every upgrade"""

import argparse
import getpass
import hashlib
import ipaddress
import json
import os
import platform
import pwd
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE))
NAME = "rack-fan-control"
REPO = "palermostest25/rack-fan-control"
OPT, ETC, VAR, BACKUPS = Path("/opt") / NAME, Path("/etc") / NAME, Path("/var/lib") / NAME, Path("/var/backups") / NAME
UNITS = Path("/etc/systemd/system")
UNIT_FILES = ("rack-fan-control.service", "rack-fan-control-ipmi.socket", "rack-fan-control-ipmi@.service")
SOCKET = "/run/rack-fan-control/control.sock"
COPY = ("app.py", "fanctl", "web", "scripts", "packaging", "install.sh", "LICENSE", "README.md", "CHANGELOG.md")
IMAGE = f"ghcr.io/{REPO}"


class Stop(Exception):
    """Something the person has to know; the installer ends with it."""


class Back(Exception):
    pass


def run(*cmd, check=True, timeout=120, stdin=None):
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, input=stdin)
    except (OSError, subprocess.TimeoutExpired) as e:
        if check:
            raise Stop(f"{cmd[0]}: {e}") from e
        return None
    if check and r.returncode:
        raise Stop(f"{' '.join(map(str, cmd))}: {(r.stderr or r.stdout).strip()[-400:]}")
    return r


def out(*cmd):
    r = run(*cmd, check=False)
    return r.stdout.strip() if r and r.returncode == 0 else ""


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


# ---------------------------------------------------------------- asking

class Plain:
    """Questions one line at a time; for a terminal without curses, and for reading along."""
    def title(self, text):
        print(f"\n== {text}")

    def show(self, rows):
        for r in rows:
            print("  " + r)

    def ask(self, text, default="", secret=False, check=None):
        while True:
            q = f"{text}{f' [{default}]' if default and not secret else ''}: "
            v = (getpass.getpass(q) if secret else input(q)).strip() or default
            if v == "<":
                raise Back
            if v.lower() in ("quit", "cancel") and not secret:
                raise KeyboardInterrupt
            why = check(v) if check else None
            if not why:
                return v
            print("  " + why)

    def choose(self, text, options, default):
        print(text)
        for i, (_, label) in enumerate(options, 1):
            print(f"  {i}. {label}")
        keys = [k for k, _ in options]
        v = self.ask("Number", str(keys.index(default) + 1), check=lambda x: None if x.isdigit() and 1 <= int(x) <= len(options) else "Pick a number from the list")
        return keys[int(v) - 1]

    def close(self):
        pass


class Screen:
    """The same questions, full screen. Escape or F2 goes back, Ctrl-C cancels: nothing is changed before the last page."""
    def __init__(self):
        import curses
        self.c, self.s = curses, curses.initscr()
        curses.noecho()
        curses.cbreak()
        curses.use_default_colors() if curses.has_colors() and not curses.start_color() else None
        self.s.keypad(True)
        curses.set_escdelay(50) if hasattr(curses, "set_escdelay") else None
        self.head, self.rows = "", []

    def title(self, text):
        self.head, self.rows = text, []

    def show(self, rows):
        self.rows += rows

    def draw(self, text, extra=()):
        self.s.erase()
        h, w = self.s.getmaxyx()

        def put(y, x, t, attr=0):
            if 0 <= y < h - 1 and x < w - 1:
                self.s.addnstr(y, x, t, w - x - 1, attr)
        put(0, 2, "Fan Control", self.c.A_BOLD)
        put(0, 16, self.head)
        put(1, 0, "-" * (w - 1))
        room = h - 7 - len(extra)
        flat = [part for r in self.rows for part in ([r[i:i + w - 5] for i in range(0, len(r), w - 5)] or [""])]
        for i, r in enumerate(flat[-room:]):
            put(2 + i, 2, r)
        y = 3 + min(len(flat), room)
        put(y, 2, text, self.c.A_BOLD)
        for i, (t, attr) in enumerate(extra):
            put(y + 1 + i, 4, t, attr)
        self.s.addnstr(h - 1, 0, " Enter next   Esc back   Ctrl-C cancel, nothing changed ".ljust(w - 1), w - 1, self.c.A_REVERSE)
        return y + 1

    def ask(self, text, default="", secret=False, check=None):
        v, why = default, ""
        self.c.curs_set(1)
        while True:
            y = self.draw(text, [("*" * len(v) if secret else v, self.c.A_UNDERLINE), (why, 0)])
            self.s.move(y, min(4 + len(v), self.s.getmaxyx()[1] - 2))
            k = self.s.get_wch()
            if k in ("\n", "\r", self.c.KEY_ENTER):
                why = (check(v.strip()) if check else None) or ""
                if not why:
                    return v.strip()
            elif k in ("\x1b", self.c.KEY_F2):
                raise Back
            elif k in ("\x7f", "\b", self.c.KEY_BACKSPACE):
                v = v[:-1]
            elif k == "\x15":
                v = ""
            elif isinstance(k, str) and k.isprintable():
                v += k

    def choose(self, text, options, default):
        at = [k for k, _ in options].index(default)
        self.c.curs_set(0)
        while True:
            self.draw(text, [(("> " if i == at else "  ") + label, self.c.A_REVERSE if i == at else 0) for i, (_, label) in enumerate(options)])
            k = self.s.get_wch()
            if k in ("\n", "\r", self.c.KEY_ENTER):
                return options[at][0]
            if k in ("\x1b", self.c.KEY_F2):
                raise Back
            if k in (self.c.KEY_DOWN, "\t", "j"):
                at = (at + 1) % len(options)
            elif k in (self.c.KEY_UP, "k"):
                at = (at - 1) % len(options)

    def close(self):
        self.s.keypad(False)
        self.c.nocbreak()
        self.c.echo()
        self.c.endwin()


# ---------------------------------------------------------------- looking

def port_user(port):
    """Who listens on a port here, or None when it is free."""
    for line in out("ss", "-Hltnp").splitlines():
        cols = line.split()
        if len(cols) > 3 and cols[3].rsplit(":", 1)[-1] == str(port):
            m = re.search(r'"([^"]+)"', line)
            return m.group(1) if m else "another program"
    return None


def addresses():
    found = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)/", out("ip", "-4", "addr", "show", "scope", "global"))
    return list(dict.fromkeys(found))


def containers():
    """Fan Control containers here, whatever their name."""
    if not shutil.which("docker"):
        return []
    rows = [ln.split("\t") for ln in out("docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}\t{{.State}}").splitlines()]
    return [r for r in rows if len(r) == 3 and re.search(r"rack-fan-control|idrac-fan", r[1] + r[0])]


def facts():
    """What this machine is and has. Only looks."""
    import fanctl.server  # noqa: F401  (first: the others build on it)
    from fanctl import boardserver, hostsensors
    release = dict(ln.split("=", 1) for ln in read("/etc/os-release").splitlines() if "=" in ln)
    temps = [r for r in hostsensors.hwmon() if r["value"] is not None]
    disk = shutil.disk_usage("/opt" if os.path.isdir("/opt") else "/")
    dmi = Path("/sys/class/dmi/id")
    return {
        "os": release.get("PRETTY_NAME", platform.system()).strip('"'), "family": release.get("ID", "") + " " + release.get("ID_LIKE", "").strip('"'),
        "pve": out("pveversion").split("/")[1] if out("pveversion").count("/") > 1 else "", "kernel": platform.release(), "arch": platform.machine(),
        "python": platform.python_version(), "systemd": int((re.search(r"systemd (\d+)", out("systemctl", "--version")) or [0, 0])[1]) if os.path.isdir("/run/systemd/system") else 0,
        "docker": out("docker", "version", "--format", "{{.Server.Version}}"), "ssh": bool(shutil.which("ssh")), "ipmitool": bool(shutil.which("ipmitool")),
        "openssl": bool(shutil.which("openssl")), "zones": os.path.isdir("/usr/share/zoneinfo"),
        "ipmi_device": os.path.exists("/dev/ipmi0"), "machine": " ".join(filter(None, (read(dmi / "sys_vendor"), read(dmi / "product_name")))),
        "uuid": read(dmi / "product_uuid").lower(), "free": disk.free, "timezone": out("timedatectl", "show", "-p", "Timezone", "--value") or read("/etc/timezone") or "UTC",
        "packages": [r for r in temps if r["kind"] == "cpu_package"], "temps": temps, "board": bool(boardserver.chips()), "addresses": addresses(),
        "native": (UNITS / UNIT_FILES[0]).exists(), "running": out("systemctl", "is-active", UNIT_FILES[0]) == "active", "containers": containers(),
        "version": installed(), "container": bool(read("/run/systemd/container") or os.path.exists("/.dockerenv")) or "container" in out("systemd-detect-virt", "-c")}


def report(f, port):
    ok = lambda b: "ok " if b else "NO "  # noqa: E731
    user = port_user(port)
    rows = [f"{ok('debian' in f['family'])} {f['os']}" + (f", Proxmox VE {f['pve']}" if f["pve"] else "") + f", Linux {f['kernel']}, {f['arch']}",
            f"{ok(True)} {f['machine'] or 'unknown machine'}", f"{ok(True)} Python {f['python']}",
            f"{ok(f['systemd'] >= 247)} systemd {f['systemd'] or 'is not running here'}" + ("" if f["systemd"] >= 247 or not f["systemd"] else ": 247 or later is needed for the native installation"),
            f"{'ok ' if f['docker'] else '-  '} Docker {f['docker'] or 'is not here (only needed for the container installation)'}",
            f"{ok(f['ssh'])} OpenSSH client" + ("" if f["ssh"] else ": apt install openssh-client"),
            f"{ok(f['openssl'])} openssl" + ("" if f["openssl"] else ": apt install openssl"),
            f"{'ok ' if f['ipmitool'] and f['ipmi_device'] else '-  '} local BMC sensors: " + ("ready" if f["ipmitool"] and f["ipmi_device"] else "no /dev/ipmi0" if not f["ipmi_device"] else "apt install ipmitool")
            + ("" if f["ipmitool"] and f["ipmi_device"] else " (without them, sensors come over the network)"),
            f"{ok(f['packages'])} CPU packages: " + (", ".join(f"{r['name']} {r['value']:.0f}°C" for r in f["packages"]) or "no sensor visible" + (" (a container or VM does not see the real CPU)" if f["container"] else "")),
            f"ok  {len(f['temps'])} temperature sensors in all" + (", and a motherboard fan chip that can be driven" if f["board"] else ""),
            f"{ok(f['free'] > 200e6)} {f['free'] / 1e9:.1f} GB free", f"{ok(not user or f['running'])} port {port}: {'used by ' + user if user else 'free'}"]
    if f["native"]:
        rows.append(f"-   installed natively: {f['version'] or 'unknown version'}, {'running' if f['running'] else 'stopped'}")
    rows += [f"-   container {n} ({i}) is {st}" for n, i, st in f["containers"]]
    return rows


def installed():
    return read(OPT / "current" / "VERSION")


def bmc_look(host, user, password):
    """Read-only: what the iLO is and shows. Its passwords go to it only over the certificate just pinned."""
    from fanctl import ilo4
    from fanctl.drivers import DriverError, make_driver
    res = {"rows": [], "ssh": None, "tls": None, "ok": False}
    try:
        with socket.create_connection((host, 443), timeout=8) as s, ssl._create_unverified_context().wrap_socket(s) as t:  # noqa: S323
            res["tls"] = hashlib.sha256(t.getpeercert(binary_form=True)).hexdigest()
    except OSError as e:
        res["rows"].append(f"NO  {host} does not answer over HTTPS: {e}")
        return res
    try:
        res["ssh"], _ = ilo4.host_key(host)
    except DriverError as e:
        res["rows"].append(f"NO  SSH: {e}")
    if password:
        with tempfile.TemporaryDirectory() as d:
            os.environ["DATA_DIR"] = d
            drv = make_driver({"driver": "ilo4-floor", "host": host, "username": user, "password": password, "id": "check", "name": "check"}, d)
            try:
                s = drv.security()
                res.update(ok=True, security=s)
                res["rows"] += [f"ok  {s['model']}, {s['firmware']}", f"{'ok ' if s['override'] is False else 'NO '} security override switch: {'off' if s['override'] is False else 'ON' if s['override'] else 'not known'}"]
                if not re.search(r"iLO 4 v?2\.77", s["firmware"] or ""):
                    res["rows"].append("NO  only the unlocked iLO 4 2.77 has the fan command; this one can be monitored")
            except (DriverError, KeyError, TypeError) as e:
                res["rows"].append(f"NO  signing in: {e}")
            finally:
                try:
                    drv.sign_out()
                except Exception:
                    res["rows"].append("-   the session on the iLO could not be closed; it ends by itself")
    return res


# ---------------------------------------------------------------- the questions

def good_password(v):
    return None if len(v) >= 10 else "At least 10 characters"


def good_port(v):
    if not v.isdigit() or not 1 <= int(v) <= 65535:
        return "A number from 1 to 65535"
    if int(v) == 8006:
        return "8006 is Proxmox's own page"
    user = port_user(v)
    return f"Port {v} is used by {user}" if user and user != "python3" else None


def good_host(v):
    return None if re.fullmatch(r"[A-Za-z0-9.-]{1,253}", v) else "An address like 192.168.1.20, or a name"


def good_zone(v):
    return None if re.fullmatch(r"[A-Za-z0-9_+/-]+", v) and os.path.isfile(f"/usr/share/zoneinfo/{v}") else "A name like Europe/Lisbon"


def questions(ui, f, a):
    """Fill `a` with answers. Each page may go back to the one before."""
    def welcome():
        ui.title("What this machine has")
        ui.show(report(f, a.port or 8443))
        native = f["systemd"] >= 247
        options = [("systemd", "On this machine, as a service (recommended)")] * native + [("docker", "As one Docker container")] * bool(f["docker"])
        if not options:
            raise Stop("neither systemd 247 or later nor Docker is here")
        a.mode = ui.choose("Install how?", options, a.mode if a.mode in dict(options) else options[0][0])

    def network():
        ui.title("Web page")
        listen = f["addresses"][0] if f["addresses"] else "127.0.0.1"
        ui.show(["Served over HTTPS, with a certificate made here.", "0.0.0.0 listens on every address of this machine, 127.0.0.1 only on itself."])
        a.bind = ui.ask("Address to listen on", a.bind or listen, check=lambda v: None if _ip(v) else "An IP address of this machine")
        a.port = int(ui.ask("Port", str(a.port or 8443), check=good_port))
        a.timezone = ui.ask("Time zone, for schedules", a.timezone or f["timezone"], check=good_zone)

    def accounts():
        ui.title("Password for the web page")
        ui.show(["The user is the administrator. A second, read-only password is optional."])
        a.web_password = ui.ask("Administrator password", secret=True, check=good_password)
        ui.ask("Once more", secret=True, check=lambda v: None if v == a.web_password else "They are not the same")
        a.view_password = ui.ask("Read-only password (empty for none)", secret=True, check=lambda v: None if not v or v != a.web_password and not good_password(v) else "At least 10 characters, and not the same one")

    def hardware():
        ui.title("Which server")
        options = [("ilo", "HPE with an unlocked iLO 4 (2.77): this machine's own fans"), ("remote", "HPE with an unlocked iLO 4 (2.77): another server")]
        if f["board"]:
            options.insert(0, ("board", "This computer has no BMC: its motherboard's fans"))
        options.append(("none", "I will add it on the web page"))
        a.hardware = ui.choose("What should it look after?", options, a.hardware or ("ilo" if f["machine"].startswith(("HP", "Hewlett")) else options[0][0]))
        if a.hardware in ("ilo", "remote"):
            a.bmc_host = ui.ask("Address of the iLO", a.bmc_host or "", check=good_host)
            a.bmc_user = ui.ask("User on the iLO", a.bmc_user or "")
            a.bmc_password = ui.ask("Its password", secret=True, check=lambda v: None if v else "Needed to read the iLO")
            a.name = ui.ask("Name for this server", a.name or socket.gethostname().split(".")[0])
        elif a.hardware == "board":
            a.name = ui.ask("Name for this computer", a.name or socket.gethostname().split(".")[0])

    def identity():
        if a.hardware not in ("ilo", "remote"):
            return
        ui.title("Is this the right iLO?")
        ui.show(["Looking, read-only..."])
        r = bmc_look(a.bmc_host, a.bmc_user, a.bmc_password)
        ui.show([*r["rows"], "", f"SSH key      {r['ssh'] or 'not shown'}", f"Certificate  {r['tls'] or 'not shown'}", "",
                 "Compare both with the iLO's own pages (Administration > Security)."])
        if r["ssh"] and r["tls"] and ui.choose("Are they the same?", [("yes", "Yes, remember them"), ("later", "I cannot tell now: only monitor until I accept them")], "later") == "yes":
            a.ilo_ssh, a.ilo_tls = r["ssh"], r["tls"]

    def last():
        ui.title("Ready")
        ui.show(plan(a) + ["", "It starts in monitoring: no command is sent to any fan. When you are ready, open the server's", "Checks page, run the test, and choose Control."])
        if ui.choose("Install?", [("yes", "Install"), ("no", "Cancel")], "yes") == "no":
            raise KeyboardInterrupt

    pages, i = [welcome, network, accounts, hardware, identity, last], 0
    while i < len(pages):
        try:
            pages[i]()
            i += 1
        except Back:
            i = max(0, i - (2 if pages[max(0, i - 1)] is identity and a.hardware not in ("ilo", "remote") else 1))


def _ip(v):
    try:
        return bool(ipaddress.ip_address(v))
    except ValueError:
        return False


def plan(a):
    where = {"ilo": f"this machine's fans through the iLO at {a.bmc_host}", "remote": f"the server of the iLO at {a.bmc_host}", "board": "this computer's motherboard fans"}.get(a.hardware, "servers added on the web page")
    rows = [f"Version {version()} as {'a service' if a.mode == 'systemd' else 'a container'}, for {where}", f"Web page: https://{a.bind if a.bind != '0.0.0.0' else (addresses() or ['this machine'])[0]}:{a.port}"]  # noqa: S104
    return rows + ([f"Program {OPT}, settings {ETC}, data {VAR}", "A system user called rack-fan-control. About 60 MB of memory."] if a.mode == "systemd"
                   else [f"Compose file and data in {a.docker_dir}", f"Image {IMAGE}:{version()}"])


# ---------------------------------------------------------------- doing

def version():
    v = read(SOURCE / "VERSION")
    if not v:
        m = re.search(r"^## \[(\d+\.\d+\.\d+)\]", read(SOURCE / "CHANGELOG.md"), re.M)
        v = m.group(1) if m else "dev"
    return v


def private(path, text, mode=0o600):
    path = Path(path)
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def quoted(v):
    if "\n" in str(v):
        raise Stop("a setting cannot hold a line break")
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`") + '"'


def unpack():
    """Copy this version next to the ones before. Returns its folder."""
    folder = OPT / "releases" / f"{version()}-{time.strftime('%Y%m%d%H%M%S')}"
    folder.mkdir(parents=True)
    for name in COPY:
        src = SOURCE / name
        if src.is_dir():
            shutil.copytree(src, folder / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif src.exists():
            shutil.copy2(src, folder / name)
    (folder / "VERSION").write_text(version() + "\n")
    for p in [folder, *folder.rglob("*")]:
        os.chown(p, 0, 0)
        p.chmod(0o755 if p.is_dir() or p.suffix == ".sh" or p.name == NAME else 0o644)
    return folder


def point(folder):
    tmp = OPT / "current.new"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(folder)
    os.replace(tmp, OPT / "current")


def user():
    try:
        pwd.getpwnam(NAME)
    except KeyError:
        run("useradd", "--system", "--user-group", "--no-create-home", "--home-dir", str(VAR), "--shell", "/usr/sbin/nologin", NAME)


def units(folder):
    for u in UNIT_FILES:
        shutil.copy2(folder / "packaging" / "systemd" / u, UNITS / u)
        (UNITS / u).chmod(0o644)
    shutil.copy2(folder / "packaging" / NAME, "/usr/local/bin/" + NAME)
    os.chmod("/usr/local/bin/" + NAME, 0o755)  # noqa: S103  (a command for everyone)
    run("systemctl", "daemon-reload")


def drop_in(a):
    """The parts of the unit that depend on the answers: which passwords there are, and the motherboard's fan chip."""
    d = UNITS / f"{UNIT_FILES[0]}.d"
    d.mkdir(exist_ok=True)
    rows = ["# Written by the installer. Passwords reach the service as systemd credentials, not in its environment.", "[Service]"]
    for name, var in (("web-password", "WEB_PASSWORD"), ("view-password", "VIEW_PASSWORD"), ("server-1-password", "SERVER_1_PASSWORD")):
        if (ETC / "secrets" / name).exists():
            rows += [f"LoadCredential={name}:{ETC}/secrets/{name}", f"Environment={var}_FILE={name}"]
    if a.hardware == "board":
        rows += ["# the motherboard's fan chip: root lets this user write the points of its fan curves, and nothing else",
                 f"ExecStartPre=+{OPT}/current/scripts/allow-board.sh {NAME}", "ProtectKernelTunables=no", "ReadWritePaths=/sys/devices/platform"]
    (d / "10-installer.conf").write_text("\n".join(rows) + "\n")


def wait_for(what, seconds=45):
    end, last = time.time() + seconds, None
    while time.time() < end:
        try:
            v = what()
            if v:
                return v
        except Exception as e:  # not up yet
            last = e
        time.sleep(1)
    raise Stop(f"the service did not come up in {seconds} s ({last or 'no answer'}). Look at: journalctl -u {NAME} -n 50")


def local(path, body=None):
    os.environ["CONTROL_SOCKET"] = SOCKET
    from fanctl import cli
    cli.SOCKET = SOCKET
    return cli.api(path, body)


def install_native(a, f):
    if any(st == "running" for _, _, st in f["containers"]) and not a.force:
        raise Stop("a Fan Control container runs here already. Two must never drive the same fans: stop it first (docker compose down), then run this again. "
                   "Its settings come along with Backup > Export and Import.")
    for need, pkg in (("ssh", "openssh-client"), ("openssl", "openssl"), ("ipmitool", "ipmitool")):
        if not f[need]:
            if a.install_packages:
                run("apt-get", "install", "-y", "--no-install-recommends", pkg, timeout=600)
            elif need != "ipmitool":
                raise Stop(f"{pkg} is missing: apt install {pkg}, or run this with --install-packages")
    if f["systemd"] < 247:
        raise Stop("systemd 247 or later is needed (Debian 11, Proxmox VE 7 or newer)")
    user()
    ETC.mkdir(exist_ok=True)
    os.chmod(ETC, 0o755)  # noqa: S103  (secrets/ is the private part)
    (ETC / "secrets").mkdir(exist_ok=True)
    os.chmod(ETC / "secrets", 0o700)
    for name, value in (("web-password", a.web_password), ("view-password", a.view_password), ("server-1-password", a.bmc_password if a.hardware in ("ilo", "remote") else "")):
        if value:
            private(ETC / "secrets" / name, value + "\n")
    env = {"BIND": a.bind, "PORT": a.port, "TLS": "auto", "TLS_NAMES": a.names or "", "TZ": a.timezone, "CHECK_INTERVAL": 15}
    if a.hardware in ("ilo", "remote"):
        env.update(SERVER_1_NAME=a.name, SERVER_1_DRIVER="ilo4-floor", SERVER_1_HOST=a.bmc_host, SERVER_1_USERNAME=a.bmc_user)
    elif a.hardware == "board":
        env.update(SERVER_1_NAME=a.name, SERVER_1_DRIVER="board", SERVER_1_HOST="local")
    private(ETC / "env", "# Fan Control's settings; restart the service after a change. Passwords are in secrets/.\n"
            + "".join(f"{k}={quoted(v)}\n" for k, v in env.items()))
    folder = unpack()
    units(folder)
    drop_in(a)
    point(folder)
    run("systemctl", "enable", "--now", "rack-fan-control-ipmi.socket")
    run("systemctl", "enable", UNIT_FILES[0])
    run("systemctl", "restart", UNIT_FILES[0], timeout=120)
    rows = wait_for(lambda: local("/api/overview"))["servers"]
    ours = next((s for s in rows if s["driver"] == "ilo4-floor"), None)
    if ours:
        path = f"?server={ours['id']}"
        cfg = {"schedule": {"timezone": a.timezone}}
        if a.hardware == "ilo":
            cfg.update(local_host=True, host_uuid=f["uuid"])
        if a.expected_fans:
            cfg["safety"] = {"expected_fans": a.expected_fans}
        local("/api/floor/config" + path, cfg)
        if a.ilo_ssh and a.ilo_tls:
            local("/api/floor/pins" + path, {"accept": True, "ssh": a.ilo_ssh, "tls": a.ilo_tls})
    return folder


COMPOSE = """# Fan Control. Start: docker compose up -d. Works as an Arcane or Portainer project as it is.
services:
  fan-control:
    image: {image}
    container_name: rack-fan-control
    restart: unless-stopped
    stop_grace_period: 70s
    init: true
    ports:
      - "{bind}:{port}:{port}"
    volumes:
      - ./data:/data
      - /sys:/host/sys:ro        # this machine's temperatures, read-only{board}
    environment:
      PORT: "{port}"
      TLS: auto
      TLS_NAMES: "{names}"
      TZ: {tz}
      HOST_SYSFS_ROOT: /host/sys
      WEB_PASSWORD_FILE: /run/secrets/web_password
{server}    secrets: [{secrets}]
    read_only: true
    tmpfs: [/tmp]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    logging:
      options: {{max-size: 10m, max-file: "3"}}
secrets:
{files}"""


def install_docker(a, f):
    if f["running"]:
        raise Stop("Fan Control runs here as a service already. Two must never drive the same fans: `install.sh --uninstall` first (it keeps the data).")
    folder = Path(a.docker_dir)
    (folder / "data").mkdir(parents=True, exist_ok=True)
    os.chmod(folder / "data", 0o700)
    os.chown(folder / "data", 1000, 1000)
    (folder / "secrets").mkdir(exist_ok=True)
    os.chmod(folder / "secrets", 0o711)  # noqa: S103  (the files are private; the container's user may only reach its own)
    names, server = {"web_password": a.web_password}, ""
    if a.view_password:
        names["view_password"] = a.view_password
        server += "      VIEW_PASSWORD_FILE: /run/secrets/view_password\n"
    if a.hardware in ("ilo", "remote"):
        names["bmc_password"] = a.bmc_password
        server += (f"      SERVER_1_NAME: {json.dumps(a.name)}\n      SERVER_1_DRIVER: ilo4-floor\n      SERVER_1_HOST: {json.dumps(a.bmc_host)}\n"
                   f"      SERVER_1_USERNAME: {json.dumps(a.bmc_user)}\n      SERVER_1_PASSWORD_FILE: /run/secrets/bmc_password\n")
    elif a.hardware == "board":
        server += f"      SERVER_1_NAME: {json.dumps(a.name)}\n      SERVER_1_DRIVER: board\n      SERVER_1_HOST: local\n"
    for n, v in names.items():
        private(folder / "secrets" / n, v + "\n")
        os.chown(folder / "secrets" / n, 1000, 1000)
    text = COMPOSE.format(image=a.image or f"{IMAGE}:{version()}", bind=a.bind, port=a.port, tz=a.timezone, names=",".join(filter(None, [a.names, *addresses()])), server=server, secrets=", ".join(names),
                          files="".join(f"  {n}:\n    file: ./secrets/{n}\n" for n in names),
                          board="\n      - /sys/devices/platform:/host/sys/devices/platform   # the fan chip's curves; root allows only those files" if a.hardware == "board" else "")
    old = folder / "docker-compose.yml"
    if old.exists():
        shutil.copy2(old, folder / f"docker-compose.yml.{time.strftime('%Y%m%d%H%M%S')}")
    old.write_text(text)
    run("docker", "compose", "-f", old, "up", "-d", timeout=600)

    def up():
        with socket.create_connection((a.bind if a.bind != "0.0.0.0" else "127.0.0.1", int(a.port)), timeout=3) as s:  # noqa: S104
            s.sendall(b"GET /livez HTTP/1.0\r\n\r\n")
            return b"200" in s.recv(64)
    wait_for(up, 60)
    return folder


def snapshot():
    """Settings and data as they are now, for root's eyes only."""
    BACKUPS.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUPS, 0o700)
    target = BACKUPS / f"{time.strftime('%Y%m%d%H%M%S')}-{installed() or 'none'}.tar.gz"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh, tarfile.open(fileobj=fh, mode="w:gz") as t:
        for p in (ETC, VAR, UNITS / f"{UNIT_FILES[0]}.d"):
            if p.exists():
                t.add(p)
    for old in sorted(BACKUPS.glob("*.tar.gz"))[:-10]:
        old.unlink()
    return target


def latest(tag=None):
    """Download a release and check it against its published checksum. Returns the folder it was unpacked to."""
    api = f"https://api.github.com/repos/{REPO}/releases/" + (f"tags/{tag}" if tag else "latest")
    with urllib.request.urlopen(api, timeout=30) as r:  # noqa: S310
        rel = json.load(r)
    files = {x["name"]: x["browser_download_url"] for x in rel["assets"]}
    pack = f"{NAME}.tar.gz"
    if pack not in files or pack + ".sha256" not in files:
        raise Stop(f"release {rel.get('tag_name')} has no {pack}")
    d = Path(tempfile.mkdtemp(prefix=NAME))
    for n in (pack, pack + ".sha256"):
        with urllib.request.urlopen(files[n], timeout=120) as r, open(d / n, "wb") as fh:  # noqa: S310
            shutil.copyfileobj(r, fh)
    if hashlib.sha256((d / pack).read_bytes()).hexdigest() != read(d / (pack + ".sha256")).split()[0]:
        raise Stop("the download does not match its checksum; nothing was changed")
    with tarfile.open(d / pack) as t:
        t.extractall(d, filter="data") if hasattr(tarfile, "data_filter") else t.extractall(d)  # noqa: S202
    return d / NAME


def restart_or_back(before):
    """Start what `current` points at; go back to `before` if it does not come up."""
    run("systemctl", "restart", UNIT_FILES[0], timeout=120)
    try:
        wait_for(lambda: local("/api/overview"), 60)
    except Stop as e:
        if not before or not before.exists():
            raise
        point(before)
        units(before)
        run("systemctl", "restart", UNIT_FILES[0], timeout=120)
        wait_for(lambda: local("/api/overview"), 60)
        raise Stop(f"the new version did not start, so the one before is running again. {e}") from e


def upgrade(a):
    if not (OPT / "current").exists():
        raise Stop("there is no native installation here. For a container: docker compose pull && docker compose up -d")
    was, before = installed(), (OPT / "current").resolve()
    kept = snapshot()
    folder = unpack()
    units(folder)
    point(folder)
    restart_or_back(before)
    for old in sorted((OPT / "releases").iterdir(), key=lambda p: p.stat().st_mtime)[:-4]:
        if old not in (folder, before):
            shutil.rmtree(old)
    print(f"Upgraded from {was or 'unknown'} to {version()}. Settings, profiles and history are as they were.\nA copy from before: {kept}\nBack again: sudo {OPT}/current/install.sh --rollback")


def rollback(a):
    now = (OPT / "current").resolve()
    rows = sorted((p for p in (OPT / "releases").iterdir() if p.stat().st_mtime < now.stat().st_mtime), key=lambda p: p.stat().st_mtime) if now.exists() else []
    if not rows:
        raise Stop("there is no earlier version to go back to")
    kept = snapshot()
    units(rows[-1])
    point(rows[-1])
    restart_or_back(now)
    print(f"Running {installed()} again. The data was kept; a copy from before is {kept}")


def uninstall(a):
    if not (UNITS / UNIT_FILES[0]).exists():
        raise Stop("there is no native installation here. For a container: docker compose down")
    run("systemctl", "disable", "--now", UNIT_FILES[0], timeout=120)
    said = out("journalctl", "-u", UNIT_FILES[0], "-n", "15", "-o", "cat")
    run("systemctl", "disable", "--now", "rack-fan-control-ipmi.socket", check=False)
    for u in UNIT_FILES:
        (UNITS / u).unlink(missing_ok=True)
    shutil.rmtree(UNITS / f"{UNIT_FILES[0]}.d", ignore_errors=True)
    Path("/usr/local/bin/" + NAME).unlink(missing_ok=True)
    run("systemctl", "daemon-reload")
    shutil.rmtree(OPT, ignore_errors=True)
    left = [ln for ln in said.splitlines() if "left in place" in ln]
    if left:
        print(left[-1])
    if a.purge:
        kept = snapshot()
        for p in (ETC, VAR, Path("/var/cache") / NAME):
            shutil.rmtree(p, ignore_errors=True)
        run("userdel", NAME, check=False)
        print(f"Removed, with settings and data. A last copy, for root: {kept}")
    else:
        print(f"Removed. Settings ({ETC}) and data ({VAR}) are still there; --purge removes them too.")


def done(a, where):
    shown = a.bind if a.bind != "0.0.0.0" else (addresses() or ["this-machine"])[0]  # noqa: S104
    print(f"\nFan Control {version()} is running, in monitoring: nothing is sent to any fan.\n\n  Open   https://{shown}:{a.port}\n")
    if a.mode == "systemd":
        print(f"""  Here   {NAME} status      or  {NAME} tui
  Next   {NAME} checks      then, when they pass: {NAME} test, {NAME} mode control
  Trust  the certificate: compare `{NAME} fingerprint`, or install https://{shown}:{a.port}/ca.crt once
  Log    journalctl -u {NAME} -f
  Files  {OPT}, {ETC}, {VAR}
  Later  sudo {OPT}/current/install.sh --upgrade --latest | --rollback | --uninstall""")
    else:
        print(f"""  Files  {where}
  Log    docker logs -f rack-fan-control
  Later  cd {where} && docker compose pull && docker compose up -d     (or down)""")


def secret_arg(path):
    if not path:
        return ""
    text = Path(path).read_text(encoding="utf-8").splitlines()
    return text[0] if text else ""


def main():
    p = argparse.ArgumentParser(prog="install.sh", description="Install Fan Control on this machine. Without options it asks everything.")
    p.add_argument("--mode", choices=["systemd", "docker"], help="a service on this machine (recommended), or one container")
    what = p.add_mutually_exclusive_group()
    what.add_argument("--check", action="store_true", help="only look at this machine and report; changes nothing")
    what.add_argument("--upgrade", action="store_true", help="replace the program, keep settings and data; goes back by itself if the new one does not start")
    what.add_argument("--rollback", action="store_true", help="back to the version before")
    what.add_argument("--uninstall", action="store_true", help="stop and remove it; keeps settings and data")
    p.add_argument("--latest", action="store_true", help="with --upgrade: download the newest release first")
    p.add_argument("--release", metavar="TAG", help="with --upgrade: download this release, like v3.0.0")
    p.add_argument("--purge", action="store_true", help="with --uninstall: settings and data too")
    p.add_argument("--plain", action="store_true", help="ask line by line instead of full screen")
    g = p.add_argument_group("without questions (--yes)")
    g.add_argument("--yes", action="store_true", help="ask nothing: everything comes from these options")
    g.add_argument("--bind", help="address to listen on")
    g.add_argument("--port", type=int)
    g.add_argument("--names", default="", help="more names or addresses for the HTTPS certificate, comma separated")
    g.add_argument("--timezone")
    g.add_argument("--web-password-file", help="made up and saved in /etc/rack-fan-control/secrets if left out")
    g.add_argument("--view-password-file")
    g.add_argument("--hardware", choices=["ilo", "remote", "board", "none"], help="ilo: this machine, through its iLO; remote: another one; board: this computer's motherboard")
    g.add_argument("--name")
    g.add_argument("--bmc-host")
    g.add_argument("--bmc-user")
    g.add_argument("--bmc-password-file")
    g.add_argument("--ilo-ssh", metavar="SHA256:...", help="the iLO's SSH key, if you have checked it")
    g.add_argument("--ilo-tls", metavar="SHA-256", help="and its certificate")
    g.add_argument("--expected-fans", type=int, help="how many fans must be there")
    g.add_argument("--install-packages", action="store_true", help="apt install what is missing (openssh-client, openssl, ipmitool)")
    p.add_argument("--docker-dir", default="/opt/docker/rack-fan-control")
    p.add_argument("--image", help="another image than the published one")
    p.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.check:
        rows = report(facts(), a.port or 8443)
        print("\n".join(rows))
        if a.bmc_host:
            print("\n".join(bmc_look(a.bmc_host, a.bmc_user or "", secret_arg(a.bmc_password_file))["rows"]))
        return 1 if any(r.startswith("NO") for r in rows) else 0
    if os.geteuid():
        raise Stop("run it as root: sudo ./install.sh")
    if a.upgrade and (a.latest or a.release):
        os.execv(sys.executable, [sys.executable, str(latest(a.release) / "scripts" / "installer.py"), "--upgrade"])  # noqa: S606
    for on, fn in ((a.upgrade, upgrade), (a.rollback, rollback), (a.uninstall, uninstall)):
        if on:
            fn(a)
            return 0
    f = facts()
    if f["native"] and not a.yes:
        print(f"Fan Control {f['version']} is installed here already. Going on replaces its settings; to keep them, use --upgrade.")
    a.web_password, a.view_password, a.bmc_password = secret_arg(a.web_password_file), secret_arg(a.view_password_file), secret_arg(a.bmc_password_file)
    if a.yes:
        a.mode = a.mode or "systemd"
        a.hardware = a.hardware or "none"
        a.bind = a.bind or (f["addresses"] or ["127.0.0.1"])[0]
        a.port = a.port or 8443
        a.timezone = a.timezone or f["timezone"]
        a.name = a.name or socket.gethostname().split(".")[0]
        if not a.web_password:
            a.web_password = read(ETC / "secrets" / "web-password") or secrets.token_urlsafe(18)
        for bad in (None if f["running"] else good_port(str(a.port)), good_password(a.web_password), good_zone(a.timezone),
                    "--bmc-host, --bmc-user and --bmc-password-file are needed" if a.hardware in ("ilo", "remote") and not (a.bmc_host and a.bmc_user and a.bmc_password) else None):
            if bad:
                raise Stop(bad)
    else:
        if not sys.stdin.isatty():
            raise Stop("there is no terminal to ask in; use --yes with the options in --help")
        ui = Plain()
        if not a.plain and os.environ.get("TERM", "dumb") != "dumb":
            try:
                ui = Screen()
            except Exception:
                ui = Plain()
        try:
            questions(ui, f, a)
        finally:
            ui.close()
    print("\n".join(plan(a)))
    if f["native"]:
        print(f"A copy of the settings and data from before: {snapshot()}")
    where = install_native(a, f) if a.mode == "systemd" else install_docker(a, f)
    done(a, where)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stop as e:
        print(f"install.sh: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nCancelled; nothing was changed.", file=sys.stderr)
        sys.exit(130)
