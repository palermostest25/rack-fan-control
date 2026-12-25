"""Temperatures of the machine this runs on: Linux hwmon, and its BMC over the local IPMI interface.

hwmon is read straight from sysfs. The numbers in hwmon<N> change between boots, so a sensor is named by
its chip, the device behind it and its label. In a container the host's /sys is mounted read-only and
HOST_SYSFS_ROOT names the mount; links are followed inside it and never out of it.

Local IPMI needs root, and a web service must not have the raw device. So the service only ever connects
to a socket: systemd then runs one fixed command (scripts/ipmi-read.sh) that prints the sensors, and hands
back its output."""

import json
import math
import os
import re
import socket
import subprocess
from pathlib import Path

SYSFS_ROOT = os.environ.get("HOST_SYSFS_ROOT", "/sys")
IPMI_SOCKET = os.environ.get("IPMI_SOCKET", "")
CPU_CHIPS = ("coretemp", "k10temp", "zenpower")
KINDS = {"nvme": "nvme", "drivetemp": "storage",
         "tg3": "network", "igb": "network", "ixgbe": "network", "i40e": "network", "bnx2x": "network", "bnxt_en": "network",
         "mlx5": "network", "mlx4": "network"}


class HostError(Exception):
    pass


def _text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(200).strip()
    except OSError:
        return None


def _celsius(path):
    raw = _text(path)
    try:
        value = int(raw) / 1000
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and -40 <= value <= 150 else None


def hwmon(root=None):
    """Every temperature hwmon has: [{"key", "name", "kind", "value", "warn", "crit", "chip", "device"}]. value is
    None for one that is there and cannot be read or is not plausible: absent is never cool."""
    root = os.path.realpath(root or SYSFS_ROOT)
    base = os.path.join(root, "class", "hwmon")
    out, seen = [], {}
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return []
    for entry in entries:
        folder = os.path.realpath(os.path.join(base, entry))
        if not folder.startswith(root + os.sep):  # a link out of the mounted tree would read the container's own
            continue
        chip = _text(os.path.join(folder, "name"))
        if not chip:
            continue
        device = os.path.basename(os.path.realpath(os.path.join(folder, "device"))) if \
            os.path.exists(os.path.join(folder, "device")) else ""
        try:
            files = os.listdir(folder)
        except OSError:
            continue
        for n in sorted(int(m.group(1)) for f in files if (m := re.fullmatch(r"temp(\d+)_input", f))):
            at = os.path.join(folder, f"temp{n}_")
            label = _text(at + "label") or f"temp{n}"
            kind = KINDS.get(chip, "board")
            name = f"{chip} {label}" if label != f"temp{n}" else f"{chip} {device}".strip()
            if chip in CPU_CHIPS:
                m = re.fullmatch(r"Package id (\d+)", label)
                package = bool(m) or label in ("Tctl", "Tdie")
                kind = "cpu_package" if package else "cpu_core"
                if m:
                    name = f"CPU package {m.group(1)}"
                elif package:
                    name = f"CPU {device or chip} {label}"
                else:
                    name = f"{device or chip} {label}"
            elif chip == "drivetemp":  # hwmon numbers it by its place on the bus; a person knows it by name
                name = drive_name(os.path.join(folder, "device")) or name
            key = f"host:{chip}/{device}/{label}"
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                key += f"#{seen[key]}"
            out.append({"key": key, "name": name, "kind": kind, "value": _celsius(at + "input"),
                        "warn": _limit(at + "max") if kind != "board" else None,
                        # a board chip lists inputs nothing is wired to, with limits that mean nothing
                        "crit": _limit(at + "crit") if kind != "board" else None, "chip": chip, "device": device})
    # AMD chips give Tctl and Tdie for one socket; Tdie is the temperature, Tctl can carry an offset
    for s in out:
        if s["kind"] == "cpu_package" and s["key"].endswith("/Tctl") and any(
                o["key"] == s["key"][:-4] + "Tdie" for o in out):
            s["kind"] = "cpu_core"
    return out


def drive_name(device):
    try:
        block = sorted(os.listdir(os.path.join(device, "block")))
    except OSError:
        block = []
    return " ".join(filter(None, [block[0] if block else "", _text(os.path.join(device, "model"))]))


def _limit(path):
    v = _celsius(path)
    return v if v and v >= 20 else None


def lm_sensors(timeout=5):
    """`sensors -j`, for the diagnostics only: the same hwmon data as another program sees it."""
    try:
        r = subprocess.run(["sensors", "-j"], capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return {"error": str(e)[:200]}


# ---------------------------------------------------------------- the BMC over local IPMI

STATUS = {"ok": "ok", "ns": "absent", "nc": "warning", "cr": "critical", "nr": "critical"}


def parse_ipmi(text):
    """`ipmitool sdr elist full`, after an optional `uuid <host uuid>` line: {"uuid", "temps", "fans",
    "watts", "redundancy", "supplies"}. A sensor the BMC has disabled is listed without a value."""
    temps, fans, supplies = [], {}, []
    out = {"uuid": None, "watts": None, "redundancy": None}
    for line in text.splitlines():
        if line.startswith("uuid "):
            out["uuid"] = line[5:].strip().lower() or None
            continue
        cols = [c.strip() for c in line.split("|")]
        if len(cols) != 5:
            continue
        name, _, status, entity, reading = cols
        status = STATUS.get(status, "unknown")
        m = re.fullmatch(r"(-?\d+(?:\.\d+)?) degrees C", reading)
        if m or (reading == "Disabled" and re.match(r"\d\d-", name)):
            value = float(m.group(1)) if m else None
            if value is not None and not 0 < value <= 150:
                value = None
            temps.append({"name": name, "entity": entity, "value": value, "status": status if value is not None else "absent"})
            continue
        m = re.fullmatch(r"Fan (\d+) DutyCycle", name)
        if m:
            pct = re.match(r"(\d+(?:\.\d+)?) percent", reading)
            fan = fans.setdefault(int(m.group(1)), {})
            fan.update(pct=float(pct.group(1)) if pct else None)
            fan["ok"] = fan.get("ok", True) and status == "ok"
            continue
        m = re.fullmatch(r"Fan (\d+)( Presence)?", name)
        if m:
            fan = fans.setdefault(int(m.group(1)), {})
            bad = status not in ("ok", "unknown") or re.search(r"absent|removed|fail|degraded", reading, re.I)
            fan["ok"] = fan.get("ok", True) and not bad
            continue
        if name == "Fans":
            out["redundancy"] = reading
        m = re.match(r"Power Supply (\d+)$", name)
        if m:
            supplies.append({"name": name, "ok": not re.search(r"fail|lost|absent", reading, re.I), "state": reading})
        m = re.match(r"(\d+(?:\.\d+)?) Watts", reading)
        if m and re.match(r"PwrMeter Output|Power Meter|Pwr Consumption", name):
            out["watts"] = float(m.group(1))
    out.update(temps=temps, supplies=supplies,
               fans=[{"n": n, "name": f"Fan {n}", "pct": f.get("pct"), "ok": f.get("ok", True)} for n, f in sorted(fans.items())])
    return out


def ipmi(path=None, timeout=20):
    """One reading through the socket. Raises HostError when there is none."""
    path = path or IPMI_SOCKET
    if not path:
        raise HostError("local IPMI is not set up")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            data = b""
            while chunk := s.recv(65536):
                data += chunk
                if len(data) > 1_000_000:
                    raise HostError("local IPMI: too long an answer")
    except OSError as e:
        raise HostError(f"local IPMI: {e.strerror or e}") from e
    out = parse_ipmi(data.decode("utf-8", "replace"))
    if not out["temps"] and not out["fans"]:
        raise HostError("local IPMI: " + (data.decode("utf-8", "replace").strip().splitlines() or ["no answer"])[-1][:160])
    return out


def machine(root=None):
    """What DMI lets anyone read about this machine."""
    dmi = Path(root or SYSFS_ROOT) / "class" / "dmi" / "id"
    return {k: _text(dmi / k) for k in ("sys_vendor", "product_name")}
