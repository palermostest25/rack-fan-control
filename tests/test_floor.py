"""Minimum-floor control: the parser, the write gate, decisions, and the whole controller against a simulated BMC."""

import json
import math
import os
import shutil
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from fanctl import boardserver, floor, floorserver, hostsensors, ilo4
from fanctl.config import DATA_DIR
from fanctl.drivers import DRIVERS, DriverError
from fanctl.floordemo import DemoFloorServer, SimulatedBMC, SimulatedTransport

TAIL = "0x0001    -  00 00 0c 14 00 00 10 00 00 00 00 00 00 00 00 00 (Fan Register [{}])"


def table(mins=(16, 30, 30, 16, 30, 30, 16), maxes=None, locks=None, order=None):
    rows = [f" {i}    {50:>3}   {m:>3}   {(maxes or {}).get(i, 255):>3}    0   255    {(locks or {}).get(i, 0)}      0   {TAIL.format(16 + i)}" for i, m in enumerate(mins)]
    rows = [rows[i] for i in order] if order else rows
    return ("\r\nfan info p\r\n\r\nPWMs:\r\nNo.  PWM   Min   Max  Hyst  BLOW LOCK   PCT   Status   Access Primitive   Access Method\r\n"
            + "\r\n".join(rows) + "\r\n\r\nGlobal PWMs:\r\nNo.  PWM   Min  Max  Hyst  BLOW  LOCK  PCT   Flags\r\n"
            " 7     0     0    0     0     0     0    0   0x1000\r\n\r\n</>hpiLO-> ")


class Registers(unittest.TestCase):
    def test_percent_rounds_up_to_raw(self):
        self.assertEqual([ilo4.raw_of(p) for p in (0, 30, 20, 100, 19.6)], [0, 77, 51, 255, 50])
        for bad in (-1, 101, float("nan"), float("inf"), "30", None, True):
            with self.assertRaises(ValueError):
                ilo4.raw_of(bad)

    def test_seven_channels(self):
        rows = ilo4.parse_channels(table())
        self.assertEqual(sorted(rows), list(range(7)))  # the "Global PWMs" row is not a fan
        self.assertEqual([rows[i]["min"] for i in range(7)], [16, 30, 30, 16, 30, 30, 16])
        self.assertTrue(all(r["max"] == 255 and r["lock"] == 0 for r in rows.values()))

    def test_blank_is_not_a_table(self):
        self.assertEqual(ilo4.parse_channels("fan info p\r\n\r\n</>hpiLO-> "), {})

    def test_odd_layouts_are_refused(self):
        for text in (table(order=[0, 1, 2, 4, 5, 6]), table(order=[0, 0, 1, 2, 3, 4, 5]), table(mins=(16, 300, 30, 16, 30, 30, 16)),
                     table().replace("LOCK", "WHAT"), table().replace("   30   255", "   xx   255", 1)):
            with self.assertRaises(ilo4.LayoutError):
                ilo4.parse_channels(text)

    def test_errors_in_the_text(self):
        self.assertEqual(ilo4.cli_error("status=2\r\nstatus_tag=COMMAND PROCESSING FAILED\r\nerror_tag=COMMAND NOT RECOGNIZED\r\n"), "COMMAND NOT RECOGNIZED")
        self.assertIsNone(ilo4.cli_error("status=0\r\nstatus_tag=COMMAND COMPLETED\r\n"))
        self.assertIsNone(ilo4.cli_error("\r\n"))

    def test_security_override_names(self):
        self.assertFalse(ilo4.security_override({"Oem": {"Hp": {"Sessions": {"SecurityOverride": False}}}}))
        self.assertTrue(ilo4.security_override({"Oem": {"Hpe": {"Sessions": {"SecurityOverride": True}}}}))
        for unknown in ({}, {"Oem": {"Hp": {"Sessions": {}}}}, {"Oem": {"Hp": {"Sessions": {"SecurityOverride": "false"}}}}):
            self.assertIsNone(ilo4.security_override(unknown))

    def test_last_start_and_sign_ins(self):
        rows = [{"RecordId": 10, "Created": "2030-01-01T00:00:00Z", "Message": "SSH login: root - 10.0.0.9(host)."},
                {"RecordId": 11, "Created": None, "Message": "Power restored to iLO."},
                {"RecordId": 12, "Created": "2030-01-01T01:00:00Z", "Message": "Browser login: viewer - 10.0.0.8(host)."},
                {"RecordId": 13, "Created": "2030-01-01T02:00:00Z", "Message": "SSH login: root - 10.0.0.9(host)."}]
        got = ilo4.boot_of(rows)
        self.assertEqual((got["epoch"], got["newest"], [e["n"] for e in got["logins"]]), (11, 13, [13]))
        later = ilo4.boot_of(rows, since=12)  # nothing about a start in what is new
        self.assertEqual((later["epoch"], len(later["logins"]), later["complete"]), (None, 1, True))


class Gate(unittest.TestCase):
    def setUp(self):
        self.bmc, self.why = SimulatedBMC(), None
        self.t = SimulatedTransport(self.bmc)
        self.t.connect()
        self.gate = ilo4.WriteGate(lambda: self.why)
        self.gate.lowest = {0: 16, 1: 30}

    def test_only_through_the_gate(self):
        self.gate.write(self.t, 0, 77)
        self.assertEqual(self.bmc.log, [(0, 77)])
        for index, raw in ((0, 15), (1, 29), (5, 77), (0, 256), (0, 77.0), (0, True)):
            with self.assertRaises(DriverError):
                self.gate.write(self.t, index, raw)
        self.why = "dry run"
        with self.assertRaisesRegex(DriverError, "dry run"):
            self.gate.write(self.t, 0, 255)
        self.assertEqual(len(self.bmc.log), 1)

    def test_only_min_commands_exist(self):
        """No code of the floor path holds another fan command: no maximum, lock, fixed speed or disable."""
        folder = Path(ilo4.__file__).parent
        for name in ("ilo4.py", "floor.py", "floorserver.py", "hostsensors.py", "floordemo.py"):
            text = (folder / name).read_text()
            for bad in (r"fan p \S+ (max|lock|set|unlock)", r"fan t ", r"fan pid", r"\bcaps\("):
                if name == "floorserver.py" and "caps" in bad:
                    continue  # its caps() only reads them
                self.assertNotRegex(text, bad, name)
        s = ilo4.Session("h", "u", "p", "/dev/null")
        for bad in ("fan p 0 max 255", "fan p 0 min 20", "reset /map1", "fan info; fan p 0 min 0", "show"):
            with self.assertRaises(DriverError):
                s.read(bad)

    def test_old_style_commands_go_nowhere(self):
        d = DRIVERS["ilo4-floor"]("h", "u", "p")
        for call in (d.set_auto, lambda: d.set_speed(30), lambda: d.retake(30)):
            with self.assertRaises(DriverError):
                call()


FAKE_SSH = """#!/usr/bin/env python3
import os, sys, subprocess
mode = open(os.environ["PATH"].split(":")[0] + "/mode").read().strip()
log = open(os.environ["PATH"].split(":")[0] + "/log", "a")
log.write("ARGS " + " ".join(sys.argv[1:]) + "\\n")
if mode == "changed":
    print("Host key verification failed."); sys.exit(255)
secret = subprocess.run([os.environ["SSH_ASKPASS"], "password:"], capture_output=True, text=True).stdout.strip()
if secret != "s3cret":
    print("Permission denied (password,keyboard-interactive)."); sys.exit(255)
out = sys.stdout
mins = [16, 30, 30, 16, 30, 30, 16]
out.write("User:u logged-in to ILO(192.0.2.4)\\r\\n</>hpiLO-> "); out.flush()
buf = b""
while True:
    c = os.read(0, 1)
    if not c: break
    if c not in b"\\r\\n": buf += c; continue
    cmd, buf = buf.decode(), b""
    if not cmd: continue
    log.write(cmd + "\\n"); log.flush()
    if cmd == "exit": sys.exit(0)
    out.write(cmd + "\\r\\n\\r\\n")
    if cmd.startswith("fan p "):
        if mode == "hang": __import__("time").sleep(60)
        if mode == "refuse": out.write("status=2\\r\\nstatus_tag=COMMAND PROCESSING FAILED\\r\\nerror_tag=COMMAND NOT RECOGNIZED\\r\\n")
        else: mins[int(cmd.split()[2])] = int(cmd.split()[4])
    elif cmd.startswith("fan info"):
        if mode != "blind":
            out.write("PWMs:\\r\\nNo.  PWM   Min   Max  Hyst  BLOW LOCK   PCT   Status\\r\\n")
            for i, m in enumerate(mins): out.write(f" {i}  50  {m}  255  0  255  0  0  0x0001\\r\\n")
    else:
        out.write("status=2\\r\\nstatus_tag=COMMAND PROCESSING FAILED\\r\\nerror_tag=COMMAND NOT RECOGNIZED\\r\\n")
    out.write("\\r\\n</>hpiLO-> "); out.flush()
"""


class RealSession(unittest.TestCase):
    """The SSH session code against a program that stands in for ssh and an iLO's shell."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        ssh = Path(self.dir) / "ssh"
        ssh.write_text(FAKE_SSH)
        ssh.chmod(0o755)
        self.mode("ok")
        p = mock.patch.dict(os.environ, PATH=self.dir + ":" + os.environ["PATH"])
        p.start()
        self.addCleanup(p.stop)

    def mode(self, m):
        (Path(self.dir) / "mode").write_text(m)

    def transport(self, password="s3cret"):
        t = ilo4.SSHTransport("192.0.2.4", "u", password, "/dev/null")
        self.addCleanup(t.close)
        return t

    def test_read_write_read_back(self):
        t = self.transport()
        t.connect()
        self.assertTrue(t.patched())
        self.assertEqual([r["min"] for r in t.channels().values()], [16, 30, 30, 16, 30, 30, 16])
        began = time.monotonic()
        t.write_min(0, 77)
        t.write_min(6, 77)
        self.assertGreaterEqual(time.monotonic() - began, ilo4.Session.PACE)  # one at a time, not back to back
        rows = t.channels()
        self.assertEqual((rows[0]["min"], rows[1]["min"], rows[6]["min"]), (77, 30, 77))
        log = (Path(self.dir) / "log").read_text()
        self.assertNotIn("s3cret", log)
        self.assertIn("KexAlgorithms=diffie-hellman-group14-sha1", log)
        self.assertNotIn("=+", log)
        self.assertIn("StrictHostKeyChecking=yes", log)

    def test_refused_although_ssh_is_fine(self):
        self.mode("refuse")
        t = self.transport()
        t.connect()
        with self.assertRaisesRegex(DriverError, "COMMAND NOT RECOGNIZED"):
            t.write_min(0, 77)

    def test_blank_output(self):
        self.mode("blind")
        t = self.transport()
        t.connect()
        self.assertTrue(t.patched())
        self.assertEqual(t.channels(), {})

    def test_no_answer_is_unverified_and_closes(self):
        self.mode("hang")
        t = self.transport()
        t.connect()
        with mock.patch.object(ilo4.Session, "ANSWER", 0.5), self.assertRaises(ilo4.Unverified):
            t.write_min(0, 77)
        self.assertIsNone(t.session)

    def test_trust(self):
        with self.assertRaises(ilo4.TrustError):
            self.transport("wrong").connect()
        self.mode("changed")
        with self.assertRaises(ilo4.TrustError):
            self.transport().connect()


class Hwmon(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "class/hwmon").mkdir(parents=True)

    def chip(self, n, name, device, temps):
        d = self.root / f"devices/platform/{device}/hwmon/hwmon{n}"
        d.mkdir(parents=True)
        (d / "name").write_text(name + "\n")
        (d / "device").symlink_to("../../../" + device)
        for i, (label, value) in enumerate(temps, 1):
            if label:
                (d / f"temp{i}_label").write_text(label + "\n")
            (d / f"temp{i}_input").write_text(value)
        (self.root / f"class/hwmon/hwmon{n}").symlink_to(f"../../devices/platform/{device}/hwmon/hwmon{n}")

    def test_two_packages_whatever_their_number(self):
        for a, b in ((1, 2), (7, 3)):
            with self.subTest(a=a):
                shutil.rmtree(self.root)
                (self.root / "class/hwmon").mkdir(parents=True)
                self.chip(a, "coretemp", "coretemp.0", [("Package id 0", "66500\n"), ("Core 0", "60000")])
                self.chip(b, "coretemp", "coretemp.1", [("Package id 1", "68000")])
                got = {s["key"]: s for s in hostsensors.hwmon(self.root)}
                self.assertEqual(got["host:coretemp/coretemp.0/Package id 0"]["value"], 66.5)
                self.assertEqual(got["host:coretemp/coretemp.1/Package id 1"]["name"], "CPU package 1")
                self.assertEqual([s["kind"] for s in got.values()].count("cpu_package"), 2)

    def test_nonsense_is_not_a_temperature(self):
        self.chip(0, "coretemp", "coretemp.0", [("Package id 0", "nan"), ("Core 0", "-60000"), ("Core 1", "999000"), ("Core 2", "")])
        self.assertEqual([s["value"] for s in hostsensors.hwmon(self.root)], [None] * 4)

    def test_a_link_out_of_the_mount_is_not_followed(self):
        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other)
        (other / "name").write_text("coretemp")
        (other / "temp1_input").write_text("50000")
        (self.root / "class/hwmon/hwmon9").symlink_to(other)
        self.assertEqual(hostsensors.hwmon(self.root), [])
        self.assertEqual(hostsensors.hwmon("/does/not/exist"), [])


IPMI = """uuid 11111111-2222-4333-8444-555555555555
UID              | 01h | ok  | 23.1 |
01-Inlet Ambient | 03h | ok  | 64.1 | 30 degrees C
02-CPU 1         | 04h | ok  | 65.1 | 40 degrees C
09-Exp Bay Drive | 0Bh | ns  |  4.2 | Disabled
Fan 1            | 28h | ok  | 29.1 | 19.60 percent, Transition to Running
Fan 1 DutyCycle  | 29h | ok  | 29.1 | 19.60 percent
Fan 1 Presence   | 2Ah | ok  | 29.1 | Device Present
Fan 2 DutyCycle  | 2Ch | cr  | 29.2 | 0 percent
Power Supply 1   | 3Dh | ok  | 10.1 | 0 Watts, Presence detected, Failure detected, Power Supply AC lost
PwrMeter Output  | 44h | ok  |  7.1 | 135 Watts
Fans             | 46h | ok  | 29.8 | Fully Redundant
"""


class LocalIPMI(unittest.TestCase):
    def test_parse(self):
        d = hostsensors.parse_ipmi(IPMI)
        self.assertEqual((d["uuid"][:8], d["watts"], d["redundancy"]), ("11111111", 135.0, "Fully Redundant"))
        self.assertEqual({t["name"]: t["value"] for t in d["temps"]}, {"01-Inlet Ambient": 30.0, "02-CPU 1": 40.0, "09-Exp Bay Drive": None})
        self.assertEqual([(f["n"], f["pct"], f["ok"]) for f in d["fans"]], [(1, 19.6, True), (2, 0.0, False)])
        self.assertFalse(d["supplies"][0]["ok"])

    def test_no_socket(self):
        with self.assertRaises(hostsensors.HostError):
            hostsensors.ipmi("/nowhere/ipmi.sock")
        with self.assertRaises(hostsensors.HostError):
            hostsensors.ipmi("")


def reading(kind, value, name=None, quality="ok", crit=None):
    return {"key": f"t:{name or kind}", "name": name or kind, "kind": kind, "value": value, "quality": quality, "crit": crit}


class Decisions(unittest.TestCase):
    def setUp(self):
        self.cfg = floor.default_config()
        self.room = [reading("cpu_package", 50, "a"), reading("cpu_package", 65, "b"), reading("inlet", 22)]

    def demand(self, readings=None, profile="balanced", runtime=None, emergency=None, curves=None, target=None, t=0, native=None):
        return floor.demand(self.cfg, profile, self.room if readings is None else readings, range(1, 8), native or {}, runtime or {}, curves or floor.Curves(),
                            target or floor.Target(), t, emergency)

    def test_interpolation_and_hottest_package(self):
        self.assertEqual(floor.curve_at(floor.CPU_CURVE, 65), 50)
        self.assertEqual(floor.curve_at(floor.CPU_CURVE, 20), 25)
        self.assertEqual(floor.curve_at(floor.CPU_CURVE, 99), 100)
        d = self.demand()
        self.assertEqual({f["want"] for f in d["fans"].values()}, {50.0})
        self.assertIn("b at 65", d["fans"][1]["why"])

    def test_a_limit_is_for_quiet_and_not_for_heat(self):
        p = self.cfg["profiles"]["balanced"]
        p["max_floor"] = 40
        self.assertEqual(self.demand()["fans"][1]["want"], 40)
        self.assertIn("limited by Balanced", self.demand()["fans"][1]["why"])
        room = lambda t: [reading("cpu_package", t), reading("inlet", 22)]
        self.assertEqual(self.demand(room(80))["fans"][1]["want"], 70)   # halfway to the emergency temperature
        self.assertEqual(self.demand(room(85))["fans"][1]["want"], 100)
        self.assertEqual(self.demand(runtime={"boost": {"points": 20, "scope": "all"}})["fans"][1]["want"], 60)  # asked for by hand
        self.assertEqual(self.demand(runtime={"full": True})["fans"][1]["want"], 100)
        self.assertEqual(self.demand(emergency="hot")["fans"][1]["want"], 100)
        self.assertEqual(self.demand([reading("inlet", 22)])["fans"][1]["want"], 70)  # no CPU reading: the failure floor
        self.assertEqual(self.demand(native={n: 55 for n in range(1, 8)})["fans"][1]["want"], 55)
        p["target"], target = 55, floor.Target()
        for t in range(0, 600, 10):
            d = self.demand(target=target, t=t)
        self.assertEqual(d["fans"][1]["want"], 40)
        with self.assertRaisesRegex(ValueError, "under the least"):
            floor.validate_profile({**p, "min_floor": 50}, {})
        self.assertEqual(floor.validate_profile({k: v for k, v in p.items() if k != "max_floor"}, {})["max_floor"], 100)

    def test_boost_is_added_once_to_the_base(self):
        d = self.demand(runtime={"boost": {"points": 10, "scope": [2]}})
        self.assertEqual((d["fans"][1]["want"], d["fans"][2]["want"]), (50, 60))
        self.assertEqual(self.demand(runtime={"boost": {"points": 90, "scope": "all"}})["fans"][1]["want"], 100)

    def test_highest_demand_wins_even_at_night(self):
        hot = [reading("cpu_package", 80), reading("inlet", 22)]
        self.assertEqual(self.demand(hot, "night")["fans"][3]["want"], 100)
        self.assertEqual(self.demand([reading("cpu_package", 30), reading("inlet", 40)], "night")["fans"][3]["want"], 100)
        self.cfg["groups"] = {"rear": [6, 7]}
        self.cfg["profiles"]["balanced"]["curves"].append({"id": "x", "name": "x", "source": "cpu", "scope": "group:rear", "points": [[40, 90], [50, 95]]})
        d = self.demand()
        self.assertEqual((d["fans"][5]["want"], d["fans"][6]["want"]), (50, 95))

    def test_lost_or_stale_is_never_cool(self):
        for rows in ([], [reading("cpu_package", 30, "a"), reading("cpu_package", 90, "b", "stale"), reading("inlet", 20)],
                     [reading("cpu_package", 30, quality="fault"), reading("inlet", 20)], [reading("cpu_package", 30), reading("inlet", 20, quality="stale")]):
            d = self.demand(rows)
            self.assertTrue(d["missing"])
            self.assertGreaterEqual(d["fans"][1]["want"], self.cfg["safety"]["failure_floor"])

    def test_parts_near_their_limit_and_emergency(self):
        d = self.demand([*self.room, reading("storage", 60, "HD Max", crit=60)])
        self.assertEqual((d["fans"][1]["want"], d["fans"][1]["urgent"]), (100, True))
        self.assertEqual(self.demand(emergency="hot", profile="night")["fans"][1]["want"], 100)

    def test_native_minimum_is_a_floor(self):
        self.assertEqual(self.demand([reading("cpu_package", 20), reading("inlet", 20)], native={4: 60})["fans"][4]["want"], 60)
        self.assertEqual(floor.to_raw(5, 30), 30)
        self.assertEqual(floor.to_raw(30, 30), 77)

    def test_up_at_once_down_slowly(self):
        s = floor.Smoother()
        self.assertEqual(s.step(1, 40, 0, 120, 6), 40)
        self.assertEqual(s.step(1, 90, 5, 120, 6), 90)
        self.assertEqual(s.step(1, 40, 10, 120, 6), 90)
        self.assertEqual(s.step(1, 40, 129, 120, 6), 90)
        self.assertAlmostEqual(s.step(1, 40, 140, 120, 6), 89)
        self.assertEqual(s.step(1, 95, 141, 120, 6), 95)
        c = floor.Curves()
        self.assertEqual(c.value("k", floor.CPU_CURVE, 60, 3), 40)
        self.assertEqual(c.value("k", floor.CPU_CURVE, 58, 3), 40)
        self.assertEqual(c.value("k", floor.CPU_CURVE, 55, 3), 38)

    def test_target_steps_up_holds_and_decays(self):
        t = floor.Target()
        got = [t.step(65, 70, 40, s) for s in range(0, 100, 5)]
        self.assertGreater(got[-1], got[0])
        self.assertLessEqual(max(b - a for a, b in zip(got, got[1:], strict=False)), t.UP[1])
        for s in range(100, 3000, 5):
            t.step(65, 75, 40, s)
        self.assertEqual(t.extra, 60)  # never past full speed, so nothing to unwind
        self.assertTrue(t.unmet(3000))
        self.assertEqual(t.step(65, 64.5, 40, 3005), 60)  # inside the dead band
        t.step(65, 60, 40, 3010)
        self.assertEqual(t.step(65, 60, 40, 3100), 60)
        for s in range(3130, 9000, 5):
            t.step(65, 60, 40, s)
        self.assertEqual(t.extra, 0)
        self.assertEqual(t.step(65, None, 40, 9001), 0)

    def test_validation(self):
        ok = floor.default_config()
        self.assertEqual(floor.validate_config(ok), floor.validate_config({}))
        curve = lambda pts: {**ok["profiles"], "balanced": {**ok["profiles"]["balanced"], "curves": [{"name": "c", "source": "cpu", "points": pts}]}}
        for bad in ({"mode": "off"}, {"nope": 1}, {"profile": "x"}, {"transport": "usb"}, {"groups": {"a": []}}, {"groups": {"a": ["1"]}},
                    {"profiles": curve([[50, 40], [40, 50]])}, {"profiles": curve([[40, 50], [50, 40]])}, {"profiles": curve([[40, 50]])},
                    {"profiles": curve([[40, 50], [50, float("nan")]])}, {"profiles": curve([[40, 50], [50, 101]])}, {"profiles": curve([[40, 50], [40, 60]])},
                    {"safety": {"cpu_emergency": 120}}, {"safety": {"failure_floor": 10}}, {"schedule": {"timezone": "Mars/Base"}},
                    {"schedule": {"entries": [{"profile": "night", "days": [7], "start": "22:00", "end": "07:00"}]}},
                    {"schedule": {"entries": [{"profile": "night", "days": [1], "start": "25:00", "end": "07:00"}]}}, {"host_uuid": "x"}, {"limits": {"a": "hot"}}):
            with self.subTest(bad=str(bad)[:60]), self.assertRaises(ValueError):
                floor.validate_config(bad)


class Schedule(unittest.TestCase):
    def setUp(self):
        self.cfg = floor.validate_config({"schedule": {"enabled": True, "timezone": "Asia/Singapore", "entries": [
            {"name": "Nights", "profile": "night", "days": [4], "start": "22:00", "end": "07:00"},
            {"name": "Weekend", "profile": "low-load", "days": [5, 6], "start": "00:00", "end": "00:00"}]}})

    def at(self, text):
        from datetime import datetime
        return datetime.fromisoformat(text + "+08:00").timestamp()

    def test_past_midnight_and_order(self):
        for when, pid in (("2030-01-04T21:59", "balanced"), ("2030-01-04T22:00", "night"), ("2030-01-05T06:59", "night"),  # a Friday; listed first
                          ("2030-01-05T07:00", "low-load"), ("2030-01-07T00:00", "balanced"), ("2030-01-03T23:00", "balanced")):
            self.assertEqual(floor.scheduled(self.cfg, self.at(when))[0], pid, when)

    def test_next_change(self):
        self.assertEqual(floor.next_change(self.cfg, self.at("2030-01-04T12:00")), {"t": self.at("2030-01-04T22:00"), "profile": "night"})
        self.assertEqual(floor.next_change(self.cfg, self.at("2030-01-05T12:00")), {"t": self.at("2030-01-07T00:00"), "profile": "balanced"})
        self.cfg["schedule"]["enabled"] = False
        self.assertIsNone(floor.next_change(self.cfg, self.at("2030-01-04T12:00")))


class Rig(unittest.TestCase):
    """The real controller, one step at a time, with a clock of its own."""
    N = 0

    def setUp(self):
        Rig.N += 1
        self.cfg = {"id": f"rig-{Rig.N}", "name": "Rig", "driver": "demo-floor", "host": ""}
        self.t = 1_900_000_000.0
        self.off = 0.0  # what the wall clock is ahead of the steady one
        self.bmc = SimulatedBMC()
        self.temp, self.inlet = 60.0, 25.0
        self.fans_ok = True
        self.srv = self.make()

    def make(self):
        rig = self

        class Fixed(DemoFloorServer):
            def physics(self):
                self.cpu = rig.temp
                for i in self.bmc.rows:
                    self.bmc.duty[i] = self.bmc.fan_duty(i)

            def room(self):
                return rig.inlet

            def poll_ipmi(self):
                super().poll_ipmi()
                if not rig.fans_ok:
                    self.ipmi_seen["fans"][2]["ok"] = False

            def load_runtime(self):
                self.clock, self.mono = (lambda: rig.t + rig.off), (lambda: rig.t)
                super().load_runtime()
        srv = Fixed(self.cfg, self.bmc)
        srv.recorded_start = self.t
        self.addCleanup(lambda: srv.owner and srv.owner.close())
        return srv

    def step(self, seconds=5, times=1, write=True):
        for _ in range(times):
            self.t += seconds
            s = self.srv
            s.poll_security()
            if s.log_at == 0 or self.bmc.boot != s.ilo["epoch"]:
                s.poll_log()
            s.poll_ipmi()
            s.poll_redfish()
            s.cycle()
            if write:
                try:
                    s.writer_turn()
                except DriverError as e:
                    s.drop_link(str(e))
            s.poll_ipmi()

    def commission(self):
        self.step(times=3)
        self.srv.ilo["commissioned"] = {"ok": True, "t": self.t, "result": "", "firmware": "iLO 4 v2.77"}

    def control(self):
        self.commission()
        self.srv.set_mode("control", "test")
        self.step(times=2)

    def mins(self):
        return [self.bmc.rows[i]["min"] for i in range(7)]


class Controller(Rig):
    def test_monitor_and_dry_run_write_nothing(self):
        self.commission()
        self.temp = 90
        self.step(times=5)
        self.srv.ask("full", {"minutes": 10})
        self.step(times=3)
        self.srv.preview("boost", {"points": 20, "minutes": 5})
        self.srv.set_mode("dry_run")
        self.step(times=5)
        self.assertEqual(self.srv.state["target_speed"], 100)
        self.srv.set_mode("monitor")
        self.srv.release()
        self.assertEqual(self.bmc.log, [])

    def test_control_sets_and_confirms_minimums(self):
        self.control()
        self.assertEqual(self.mins(), [102] * 7)  # 40 % at 60 degrees
        self.assertEqual({s["state"] for s in self.srv.sent.values()}, {"register"})
        self.assertEqual(self.srv.phase()[0], "active")
        sent = len(self.bmc.log)
        self.step(times=10)
        self.assertEqual(len(self.bmc.log), sent)  # nothing changed, nothing sent

    def test_the_bmc_may_go_faster(self):
        self.control()
        self.bmc.own = 220
        self.step(times=20)
        self.assertEqual(self.mins(), [102] * 7)
        self.assertEqual(self.srv.phase()[0], "active")

    def test_every_check_stands_before_control(self):
        self.step(times=2)
        with self.assertRaisesRegex(ValueError, "test passed"):
            self.srv.set_mode("control")
        self.commission()
        for spoil in (lambda: self.bmc.rows[3].update(max=100), lambda: self.bmc.rows[3].update(lock=50)):
            self.bmc.reset()
            self.step(times=3)
            spoil()
            self.t += 100
            self.step(times=2)
            self.assertIs(self.srv.caps()[0], False)
            with self.assertRaisesRegex(ValueError, "maximums or locks"):
                self.srv.set_mode("control")
        self.assertEqual(self.bmc.log, [])

    def test_security_and_identity_stop_writes(self):
        self.control()
        n = len(self.bmc.log)
        real = self.srv.poll_security
        for change, word in (({"override": True}, "override"), ({"override": None}, "override"), ({"uuid": "f" * 8}, "server"), ({"firmware": "iLO 4 v2.78"}, "firmware")):
            def poll(change=change):
                real()
                self.srv.security.update(change)
            self.srv.poll_security = poll
            self.temp += 3
            self.step(times=2)
            self.assertEqual(len(self.bmc.log), n, change)
            self.assertIn(word, self.srv.why_not())
        self.srv.poll_security = real
        self.step(times=2)
        self.assertGreater(len(self.bmc.log), n)

    def test_failed_fan_and_lost_sensors(self):
        self.control()
        self.fans_ok = False
        self.step(times=2)
        self.assertGreaterEqual(min(self.mins()), 179)  # 70 %
        self.fans_ok = True
        self.srv.read_host = lambda now: None
        self.step(20, times=4)
        self.assertEqual(self.srv.phase()[0], "failsafe")
        self.assertGreaterEqual(min(self.mins()), 179)

    def test_emergency_is_immediate_and_survives_cancel(self):
        self.control()
        self.srv.ask("boost", {"points": 5, "minutes": 30})
        self.temp = 86
        self.step()
        self.assertEqual(self.mins(), [255] * 7)
        self.srv.cancel(["boost", "full"])
        self.step()
        self.assertEqual(self.mins(), [255] * 7)
        self.temp = 60
        self.step(times=3)
        self.assertEqual(self.mins(), [255] * 7)  # eased out, not dropped
        self.step(times=400)
        self.assertEqual(self.mins(), [118] * 7)  # what 63 degrees asks for: 3 of hysteresis on the way down

    def test_ilo_reset(self):
        self.control()
        self.bmc.reset()
        self.assertEqual(self.mins(), [16, 30, 30, 16, 30, 30, 16])
        self.step(times=4)
        self.assertEqual(self.mins(), [102] * 7)
        self.assertEqual(self.srv.ilo["baseline"]["raw"]["1"], 30)  # native, not what was set

    def test_ilo_reset_seen_after_signing_in_again(self):
        """The registers are shown to the first session only. When that one is open before the iLO's log tells of the
        restart, it must be kept: another would see nothing."""
        self.step(times=3)
        lan = self.srv.transports["lan"]
        real, opened = lan.connect, []

        def connect():
            real()
            opened.append(1)
            self.bmc.visible = len(opened) == 1
        lan.connect = connect
        self.bmc.reset()
        self.bmc.visible = True
        self.srv.drop_link("the connection ended")
        self.srv.connect()
        self.assertTrue(self.srv.visible)
        self.step(times=4)
        self.assertEqual((len(opened), self.srv.visible), (1, True))
        self.assertEqual((self.srv.ilo["baseline"]["kind"], self.srv.ilo["baseline"]["epoch"]), ("register", self.bmc.boot))
        self.assertIsNone(next((c for c in self.srv.checks() if c["gate"] and c["ok"] is not True and c["id"] != "test"), None))

    def test_lost_answer_is_reconciled(self):
        self.control()
        self.temp = 70
        self.bmc.lose_next = 1
        self.step()
        self.assertIn("unknown", {s["state"] for s in self.srv.sent.values()})
        self.assertIsNone(self.srv.confirmed())
        self.temp = 76
        self.step(times=5)
        self.assertEqual(self.mins(), [floor.to_raw(84, 0)] * 7)  # the newest decision, not the lost one
        self.assertEqual({s["state"] for s in self.srv.sent.values()}, {"register"})

    def test_outage(self):
        self.control()
        self.bmc.down = True
        self.temp = 70
        self.step(times=30)
        self.assertEqual((self.srv.phase()[0], self.srv.state["applied_speed"], self.srv.state["target_speed"]), ("reconnecting", None, 60))
        self.assertIsNotNone(self.srv.last_ok)
        self.assertTrue(self.srv.links(self.t)["read"]["ok"])
        self.assertFalse(self.srv.links(self.t)["send"]["ok"])
        self.bmc.down = False
        self.step(times=3)
        self.assertEqual(self.mins(), [153] * 7)

    def test_refused_and_ignored_writes(self):
        self.control()
        self.bmc.refuse = True
        self.temp = 72
        self.step()
        self.assertNotIn(self.srv.phase()[0], ("active",))
        self.bmc.refuse, self.bmc.ignore = False, True
        self.step(times=2)
        self.assertIn("failed", {s["state"] for s in self.srv.sent.values()})
        self.assertNotEqual(self.srv.phase()[0], "active")

    def test_another_controller_is_noticed(self):
        self.control()
        self.bmc.rows[2]["min"] = 200
        self.t += 100
        self.step(times=2)
        self.assertIn("did not set", self.srv.why_not())
        n = len(self.bmc.log)
        self.temp = 75
        self.step(times=3)
        self.assertEqual(len(self.bmc.log), n)

    def test_second_instance(self):
        self.commission()
        self.assertTrue(self.srv.take_owner())
        other = self.make()
        self.assertFalse(other.take_owner())
        self.assertIs(other.ownership()[0], False)

    def test_stop_when_cool_and_when_hot(self):
        self.control()
        self.srv.release()
        self.assertEqual(self.mins(), [16, 30, 30, 16, 30, 30, 16])
        self.srv = self.make()  # the service starts again: control resumes by itself, checks first
        self.assertEqual(self.srv.cfg_floor["mode"], "control")
        self.temp = 78
        self.step(times=3)
        high = self.mins()
        self.assertGreater(min(high), 200)
        self.assertTrue(self.srv.release())
        self.assertEqual(self.mins(), high)
        self.assertIn("78", self.srv.left_raised["why"])

    def test_killed_and_started_again(self):
        self.control()
        self.srv.owner.close()  # SIGKILL: nothing else runs
        self.srv = self.make()
        self.srv.sent = {int(i): {"raw": v, "at": 0, "state": "unknown"} for i, v in self.srv.ilo["wrote"].items()}
        self.assertIsNone(self.srv.confirmed())
        self.step(times=3)
        self.assertEqual(self.mins(), [102] * 7)
        self.assertNotIn("contested", self.srv.ilo)
        self.assertEqual(self.srv.ilo["baseline"]["raw"]["0"], 16)

    def test_only_minimums_ever_change(self):
        self.control()
        self.temp = 90
        self.step(times=3)
        self.srv.release()
        self.assertTrue(all(r["max"] == 255 and r["lock"] == 0 for r in self.bmc.rows.values()))
        self.assertTrue(all(raw >= self.bmc.native[i] for i, raw in self.bmc.log))


class Blind(Rig):
    """An iLO that shows the registers to nobody any more."""

    def setUp(self):
        super().setUp()
        self.bmc.visible = False

    def test_needs_an_admin_then_confirms_by_duty(self):
        self.step(times=2)
        ids = {c["id"] for c in self.srv.blockers()}
        self.assertEqual(ids, {"baseline", "test"})
        with self.assertRaisesRegex(ValueError, "watch the fans"):
            self.srv.accept_baseline("me")
        self.step(times=10)
        self.srv.accept_baseline("me")
        self.assertEqual(self.srv.ilo["baseline"]["kind"], "duty")
        self.assertEqual(set(self.srv.ilo["baseline"]["raw"].values()), {46})
        self.control()
        self.step(times=2)
        self.assertEqual({s["state"] for s in self.srv.sent.values()}, {"duty"})
        self.assertEqual(self.mins(), [102] * 7)
        self.assertEqual(self.srv.phase()[0], "active")

    def test_a_sign_in_before_us_needs_accepting(self):
        self.step()
        self.srv.ilo["foreign"] = [{"n": 5, "user": "root", "from": "10.0.0.9"}]
        self.assertIsNone(self.srv.caps()[0])
        self.step(times=10)
        self.srv.accept_baseline("me")
        self.assertFalse(self.srv.caps()[0])  # newer than what was accepted
        self.srv.ilo["log_seen"] = 9
        self.srv.accept_baseline("me")
        self.assertTrue(self.srv.caps()[0])

    def test_reset_seen_through_the_fans(self):
        self.step(times=12)
        self.srv.accept_baseline("me")
        self.control()
        for r in self.bmc.rows.values():
            r["min"] = 16  # gone, and the log does not say so
        self.step(times=14)
        self.assertEqual(self.mins(), [102] * 7)


class Test(Rig):
    def run_test(self):
        """The test waits for readings: give them as it goes."""
        s = self.srv
        s.stop.wait = lambda *_: (setattr(self, "t", self.t + 1), s.physics(), s.poll_ipmi())
        s.commissioning = {"running": True, "rows": [], "points": 4, "by": "", "t": self.t, "result": "", "ok": None}
        s.run_test(4)

    def test_each_fan_answers_to_its_channel(self):
        self.step(times=3)
        self.run_test()
        done = self.srv.ilo["commissioned"]
        self.assertTrue(done["ok"], done)
        self.assertEqual([r["fan"] - r["pwm"] for r in done["rows"]], [1] * 7)
        self.assertEqual({r["asked"] for r in done["rows"]}, {46 + 11})
        self.assertEqual(self.mins(), [16, 30, 30, 16, 30, 30, 16])
        self.step(times=2)
        self.assertEqual(self.srv.blockers(), [])

    def test_a_warm_server_keeps_what_was_added(self):
        self.temp = 80
        self.step(times=3)
        self.run_test()
        done = self.srv.ilo["commissioned"]
        self.assertTrue(done["ok"], done)
        self.assertIn("stay there", done["result"])
        self.assertTrue(all(m >= 46 + 11 for m in self.mins()))
        self.temp = 60
        self.srv.set_mode("control")
        self.step(times=2)
        self.srv.set_mode("monitor")
        self.assertEqual(self.mins(), [16, 30, 30, 16, 30, 30, 16])

    def test_a_fan_that_does_not_follow(self):
        self.step(times=3)
        self.bmc.ignore = True
        self.run_test()
        self.assertFalse(self.srv.ilo["commissioned"]["ok"])
        self.assertEqual(len(self.srv.ilo["commissioned"]["rows"]), 1)


class Requests(Rig):
    def test_target_and_boost_across_a_schedule_change(self):
        self.commission()
        entries = [{"name": "Later", "profile": "performance", "days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "00:00"}]
        self.srv.set_mode("control")
        self.srv.ask("target", {"celsius": 65, "minutes": 30}, "me")
        self.srv.ask("boost", {"points": 10, "minutes": 60}, "me")
        self.step()
        self.assertEqual(self.srv.state["target_speed"], 50)
        self.srv.save_config({"schedule": {"enabled": True, "entries": entries}})
        self.step()
        self.assertEqual(self.srv.state["profile"], "performance")
        self.assertEqual(self.srv.state["target_speed"], 70)  # 60 at 60 degrees, plus the 10 once
        self.step(60, times=31)
        self.assertNotIn("target", self.srv.runtime)
        self.assertIn("boost", self.srv.runtime)
        self.step(60, times=35)
        self.assertEqual((self.srv.runtime, self.srv.state["target_speed"]), ({}, 60))

    def test_asked_twice_counts_once(self):
        self.commission()
        self.assertFalse(self.srv.seen_request("abc"))
        self.assertTrue(self.srv.seen_request("abc"))
        for _ in range(3):
            self.srv.ask("boost", {"points": 10, "minutes": 60})
        self.step()
        self.assertEqual(self.srv.state["target_speed"], 50)

    def test_what_ended_while_away_is_not_replayed(self):
        self.srv.ask("boost", {"points": 10, "minutes": 5})
        self.srv.ask("target", {"celsius": 65, "minutes": 120})
        self.t += 3600
        again = self.make()
        self.assertEqual(set(again.runtime), {"target"})
        self.assertAlmostEqual(again.deadline["target"] - self.t, 3600, delta=2)

    def test_bad_clock(self):
        self.srv.ask("boost", {"points": 10, "minutes": 30})
        self.off = -20 * 365 * 86400  # the battery died
        again = self.make()
        self.assertAlmostEqual(again.deadline["boost"] - self.t, 1800, delta=2)
        self.off = 86400 * 30         # and is set right while running: the steady clock counts
        again.expire()
        self.assertIn("boost", again.runtime)
        self.t += 1801
        again.expire()
        self.assertEqual(again.runtime, {})

    def test_limits_and_doubts(self):
        self.step()
        for key, body in (("target", {"celsius": 20}), ("target", {"celsius": 95}), ("boost", {"points": 0}), ("boost", {"points": "10"}), ("boost", {"points": 5, "minutes": -1}),
                          ("boost", {"points": 5, "scope": "group:none"}), ("override", {"profile": "x"}), ("absolute", {"pct": 101}), ("sudo", {})):
            with self.subTest(key=key, body=body), self.assertRaises(ValueError):
                self.srv.ask(key, body)
        p = self.srv.preview("target", {"celsius": 40, "minutes": 30})
        self.assertEqual(p["text"], "Aim for 40°C for 30 minutes")
        self.assertEqual(len(p["warnings"]), 2 if self.temp - 40 > 12 and self.inlet > 25 else 1)
        self.assertEqual(self.srv.runtime, {})

    def test_undo_and_persistence(self):
        cfg = json.loads(json.dumps(self.srv.cfg_floor))
        cfg["profiles"]["mine"] = {**cfg["profiles"]["night"], "name": "Mine"}
        self.srv.save_config({k: v for k, v in cfg.items() if k != "mode"} | {"profile": "mine"}, "me")
        self.assertEqual(self.make().cfg_floor["profile"], "mine")
        self.srv.undo(self.srv.floor_changes()[-1]["t"])
        self.assertEqual(self.srv.cfg_floor["profile"], "balanced")

    def test_damaged_settings_mean_monitoring(self):
        (DATA_DIR / f"floor-{self.srv.id}.json").write_text('{"mode": "control", "profile": "gone"}')
        self.assertEqual(self.make().cfg_floor["mode"], "monitor")

    def test_no_nan_anywhere(self):
        self.control()
        json.dumps(self.srv.view(), allow_nan=False)
        self.assertTrue(all(math.isfinite(p["fanpct"]) for p in self.srv.history))
        drives = [r["value"] for r in self.srv.view()["readings"] if r["kind"] == "storage" and r["quality"] == "ok"]
        self.assertEqual(self.srv.history[-1].get("drive"), max(drives, default=None))


class Board(unittest.TestCase):
    """A motherboard's fan chip, as files: seven headers, three with a fan, one set to a fixed speed in the BIOS."""
    RPM = {3: 1172, 5: 630, 6: 1425, 7: 900}
    CURVES = {3: [51, 89, 150, 255, 255], 5: [48, 102, 255, 255, 255], 6: [48, 102, 255, 255, 255]}

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.chip = self.root / "devices/platform/nct6775.656/hwmon/hwmon17"
        self.chip.mkdir(parents=True)
        (self.root / "class/hwmon").mkdir(parents=True)
        (self.root / "class/hwmon/hwmon17").symlink_to("../../devices/platform/nct6775.656/hwmon/hwmon17")
        cpu = self.root / "devices/platform/coretemp.0/hwmon/hwmon5"
        cpu.mkdir(parents=True)
        (self.root / "class/hwmon/hwmon5").symlink_to("../../devices/platform/coretemp.0/hwmon/hwmon5")
        (cpu / "name").write_text("coretemp")
        (cpu / "temp1_label").write_text("Package id 0")
        self.cpu = cpu / "temp1_input"
        self.cpu.write_text("45000")
        self.put("name", "nct6798")
        self.put("temp4_input", 93000)
        self.put("temp4_label", "AUXTIN1")
        self.put("temp4_max", 80000)
        for n in range(1, 8):
            self.put(f"fan{n}_input", self.RPM.get(n, 0))
            self.put(f"pwm{n}", 70)
            self.put(f"pwm{n}_enable", 1 if n == 7 else 5)
            for i, v in enumerate(self.CURVES.get(n, [51, 102, 255, 255, 255]), 1):
                self.put(f"pwm{n}_auto_point{i}_pwm", v)
        for target, value in ((mock.patch.object(hostsensors, "SYSFS_ROOT", str(self.root)), None),
                              (mock.patch.object(boardserver.BoardFloorServer, "boot_id", staticmethod(lambda: self.boot)), None)):
            target.start()
            self.addCleanup(target.stop)
        self.boot, self.t = "boot-1", 1_900_000_000.0
        self.srv = self.make()

    def put(self, name, v):
        (self.chip / name).write_text(f"{v}\n")

    def curve(self, n):
        return [int((self.chip / f"pwm{n}_auto_point{i}_pwm").read_text()) for i in range(1, 6)]

    def make(self):
        srv = boardserver.BoardFloorServer({"id": f"nas-{self.id().split('.')[-1]}", "name": "NAS", "driver": "board", "host": ""})
        srv.clock = srv.mono = lambda: self.t
        srv.recorded_start = self.t
        self.addCleanup(lambda: srv.owner and srv.owner.close())
        self.addCleanup(lambda: [f.unlink(missing_ok=True) for f in srv.files()])
        return srv

    def step(self, times=1):
        for _ in range(times):
            self.t += 5
            for n in self.RPM:  # the chip follows its curve's low end, unless its own sensor asks for more
                if n != 7:
                    self.put(f"pwm{n}", max(70, self.curve(n)[0]))
            self.srv.cycle()
            self.srv.writer_turn()

    def test_raises_the_low_points_only_and_puts_them_back(self):
        self.step(3)
        self.assertEqual([f["n"] for f in self.srv.view()["fans"]], [3, 5, 6])  # no fan on 1, 2 and 4; 7 is fixed
        self.assertEqual({c["id"] for c in self.srv.blockers()}, {"test"})
        self.srv.ilo["commissioned"] = {"ok": True, "t": 0, "result": "", "firmware": "board"}
        self.srv.set_mode("control")
        self.cpu.write_text("60000")
        self.step(6)
        self.assertEqual(self.curve(3), [102, 102, 150, 255, 255])  # 40 %; the hot end stays the BIOS's
        self.assertEqual(self.curve(5), [102, 102, 255, 255, 255])
        self.assertEqual(self.curve(7), [51, 102, 255, 255, 255])
        self.assertEqual((self.chip / "pwm5_enable").read_text().strip(), "5")
        self.assertEqual(self.srv.phase()[0], "active")
        self.assertEqual(self.srv.confirmed(), 40)
        self.assertLess(self.srv.state["cpu_temp"], 93)  # an input nothing is wired to is not a hot part
        self.srv.owner.close()
        self.srv = self.make()  # killed and started again: the BIOS's curve is still known
        self.step(2)
        self.assertEqual(self.srv.ilo["baseline"]["curves"]["2"], self.CURVES[3])
        self.srv.set_mode("monitor")
        self.assertEqual({n: self.curve(n) for n in self.CURVES}, self.CURVES)

    def test_a_drive_controller_is_no_drive(self):
        kinds = {n: floorserver.kind_of(n) for n in ("08-HD Max", "24-HD Controller", "34-HD Cntlr Zone", "36-Storage Batt")}
        self.assertEqual(kinds, {"08-HD Max": "storage", "24-HD Controller": "chassis", "34-HD Cntlr Zone": "chassis", "36-Storage Batt": "chassis"})

    def test_no_bmc_is_no_fault(self):
        self.step(20)
        self.assertIsNone(self.srv.state["error"])
        self.cpu.unlink()
        (self.chip / "temp4_input").unlink()
        self.step(20)
        self.assertIn("no current reading", self.srv.state["error"])

    def test_not_allowed_to_write_is_said(self):
        self.step(3)
        self.srv.ilo["commissioned"] = {"ok": True, "t": 0, "result": "", "firmware": "board"}
        self.srv.set_mode("control")
        with mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")), self.assertRaisesRegex(DriverError, "allow writing"):
            self.srv.transports["direct"].write_min(2, 200)

    def test_no_chip(self):
        shutil.rmtree(self.chip)
        with self.assertRaisesRegex(DriverError, "modprobe nct6775"):
            self.srv.connect()
        self.assertEqual(self.srv.fans(self.t), ([], None))


class Isolation(unittest.TestCase):
    def test_local_sensors_stay_with_the_local_server(self):
        """Another server's BMC never gets this machine's temperatures, nor does one whose UUID differs."""
        srv = floorserver.FloorServer({"id": "remote-x", "name": "Remote", "driver": "ilo4-floor", "host": "192.0.2.9", "username": "u", "password": "p"})
        with mock.patch.object(hostsensors, "hwmon", side_effect=AssertionError("read")):
            srv.read_host(time.time())
        srv.cfg_floor = {**srv.cfg_floor, "local_host": True, "host_uuid": "11111111-2222-4333-8444-555555555555"}
        srv.security = {"uuid": "99999999-2222-4333-8444-555555555555", "firmware": "", "override": False}
        with mock.patch.object(hostsensors, "hwmon", side_effect=AssertionError("read")):
            srv.read_host(time.time())
        self.assertEqual(srv.readings(time.time()), [])
        self.assertIs(srv.identity()[0], False)

    def test_transports(self):
        """Direct when it works, else the LAN; a refused identity stops both."""
        def server(direct, lan):
            s = floorserver.FloorServer({"id": "tr", "name": "T", "driver": "ilo4-floor", "host": "192.0.2.9", "username": "u", "password": "p"},
                                        {"direct": direct, "lan": lan})
            s.ilo["pins"] = {"ssh": "x", "tls": "y"}
            return s
        good, other = SimulatedTransport(SimulatedBMC(), "direct"), SimulatedTransport(SimulatedBMC())
        s = server(good, other)
        s.connect()
        self.assertEqual((s.active.name, other.open), ("direct", False))
        s = server(ilo4.DirectTransport(), other)
        s.connect()
        self.assertEqual(s.active.name, "lan")
        self.assertIn("no documented host interface", s.link["tried"]["direct"])
        s.cfg_floor = {**s.cfg_floor, "transport": "direct"}
        with self.assertRaises(DriverError):
            s.connect()

        class Liar(SimulatedTransport):
            def connect(self):
                raise ilo4.TrustError("not the same key")
        s = server(Liar(SimulatedBMC(), "direct"), SimulatedTransport(SimulatedBMC()))
        for _ in range(2):
            with self.assertRaises(ilo4.TrustError):
                s.connect()
        self.assertIsNone(s.active)

    def test_no_ssh_before_the_key_is_accepted(self):
        lan = mock.Mock(side_effect=AssertionError)
        s = floorserver.FloorServer({"id": "np", "name": "T", "driver": "ilo4-floor", "host": "192.0.2.9", "username": "u", "password": "p"},
                                    {"direct": lan, "lan": lan})
        with self.assertRaisesRegex(DriverError, "not been accepted"):
            s.connect()


if __name__ == "__main__":
    print(textwrap.dedent(__doc__))
    unittest.main()
