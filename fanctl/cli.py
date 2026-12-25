"""The rack-fan-control command: the same service as the web page, over its local socket, so it works without a
network, a browser or a password. Who may open the socket (root and the service's group) may use it.

This file only needs Python's own library and none of the service's other modules."""

import argparse
import getpass
import http.client
import json
import os
import re
import socket
import sys
import time
from urllib.parse import quote

SOCKET = os.environ.get("CONTROL_SOCKET") or "/run/rack-fan-control/control.sock"


class Problem(Exception):
    pass


class Local(http.client.HTTPConnection):
    def __init__(self, path, timeout=90):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def api(path, body=None, raw=False):
    c = Local(SOCKET)
    try:
        data = None if body is None else json.dumps(body).encode()
        c.request("GET" if body is None else "POST", path, data, {"Content-Type": "application/json"} if data is not None else {})
        r = c.getresponse()
        text = r.read()
    except PermissionError as e:
        raise Problem(f"no permission for {SOCKET}: use sudo, or join the rack-fan-control group") from e
    except (OSError, http.client.HTTPException) as e:
        raise Problem(f"Fan Control does not answer at {SOCKET}. Is it running? systemctl status rack-fan-control") from e
    finally:
        c.close()
    if raw and r.status == 200:
        return text
    try:
        out = json.loads(text)
    except ValueError:
        out = {}
    if r.status >= 400:
        raise Problem(out.get("error") or f"HTTP {r.status}")
    return out


def pick(want=None):
    """The server meant: the one named, or the only one driven by minimums, or the only one."""
    rows = api("/api/overview")["servers"]
    if want:
        hit = [s for s in rows if s["id"] == want or s["name"].lower() == want.lower()]
        if not hit:
            raise Problem(f"no server called {want!r}; there are: {', '.join(s['id'] for s in rows) or 'none'}")
        return hit[0]
    if not rows:
        raise Problem("no server has been added yet")
    ours = [s for s in rows if s.get("semantics") == "minimum_floor"] or rows
    if len(ours) > 1:
        raise Problem(f"say which with --server: {', '.join(s['id'] for s in ours)}")
    return ours[0]


def floor(s, path="", body=None):
    if s.get("semantics") != "minimum_floor":
        raise Problem(f"{s['name']} is not driven by minimum fan speeds; use the web page")
    return api(f"/api/floor{path}?server={quote(s['id'])}", body)


def length(minutes, forever):
    return None if forever else minutes


def left(s):
    return "until cancelled" if s is None else f"{s // 3600} h {s % 3600 // 60} min left" if s >= 3600 else f"{s // 60} min {s % 60} s left"


def age(now, t):
    if not t:
        return "never"
    d = max(0, now - t)
    return f"{d:.0f} s ago" if d < 120 else f"{d / 60:.0f} min ago" if d < 7200 else time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def lines(s, v):
    """The state of one server as text."""
    pct = lambda x: "-" if x is None else f"{round(x, 1):g}%"  # noqa: E731
    now = v["now"]
    cpus = ", ".join(f"{r['name']} {r['value']:.0f}°C" + ("" if r["quality"] == "ok" else f" ({r['quality']})") for r in v["cpus"] if r["value"] is not None)
    out = [f"{s['name']}: {v['phase'].upper()} - {v['phase_why']}",
           f"  Hottest CPU   {'-' if v['cpu'] is None else format(v['cpu'], '.0f') + '°C'}   ({cpus or 'no reading'})"]
    if v["inlet"] is not None:
        out.append(f"  Inlet air     {v['inlet']:.0f}°C")
    profile = v["config"]["profiles"].get(v["profile"], {}).get("name", "-")
    nxt = v["next"]
    out += [f"  Profile       {profile}" + (f" ({v['entry']})" if v["entry"] else "")
            + (f", {v['config']['profiles'][nxt['profile']]['name']} at {time.strftime('%a %H:%M', time.localtime(nxt['t']))}" if nxt else ""),
            f"  Minimum       asked {pct(v['requested'])}, confirmed {pct(v['confirmed'])}   {v['reason'] or ''}"]
    out += [f"  In force      {r['text']}, {left(r['left'])}" for r in v["runtime"].values()]
    if v["target"] and v["target"]["unmet"]:
        out.append(f"  TARGET UNMET  {v['target']['celsius']:g}°C is out of reach with every fan at its most")
    out.append("  Fans          " + ("  ".join(f"{f['n']}:{'FAULT' if not f['ok'] else pct(f['pct'])}" for f in v["fans"]) or "no reading"))
    k = v["links"]
    out += [f"  Read          {'yes' if k['read']['ok'] else 'NO'}, {k['read']['how']}, {age(now, k['read']['t'])}",
            f"  Send          {'yes, ' + str(k['send']['how']) if k['send']['ok'] else 'no: ' + str(k['send']['why'])}",
            f"  Verify        {k['verify']['how']}, last {age(now, k['verify']['t'])}"]
    out += [f"  NOTE          {x['name']}: {x['state']}" for x in v.get("supplies", []) if not x["ok"]]
    return out


def say(v, text):
    print(text)
    print(f"Now asking for at least {v['requested'] or 0:g}%: {v['reason']}")
    if v["mode"] != "control":
        print("Nothing is sent to the fans in this mode (" + v["mode"].replace("_", " ") + ").")


def confirm(question, yes):
    if yes:
        return
    if not sys.stdin.isatty() or input(f"{question} [y/N] ").strip().lower() not in ("y", "yes"):
        raise Problem("not confirmed; nothing was changed")


# ---------------------------------------------------------------- commands

def cmd_status(a):
    rows = [pick(a.server)] if a.server else api("/api/overview")["servers"]
    views = [(s, floor(s) if s.get("semantics") == "minimum_floor" else s) for s in rows]
    if a.json:
        print(json.dumps([v for _, v in views], indent=2))
        return 0
    bad = False
    for s, v in views:
        if v is s:
            print(f"{s['name']}: {s['effective'] or 'starting'}, CPU {s['cpu_temp']}°C, {s['error'] or s['reason']}")
            bad |= bool(s["error"])
        else:
            print("\n".join(lines(s, v)))
            bad |= v["phase"] in ("emergency", "failsafe", "degraded", "security", "reconnecting")
    if not rows:
        print("No servers yet.")
    return 3 if bad else 0


def ask(a, key, body, text):
    s = pick(a.server)
    p = floor(s, "/preview", {"key": key, **body})
    for w in p["warnings"]:
        print("Note:", w)
    say(floor(s, "/ask", {"key": key, **body}), f"{p['text']}." if not text else text)


def cmd_target(a):
    ask(a, "target", {"celsius": a.celsius, "minutes": length(a.minutes, a.forever)}, None)


def cmd_boost(a):
    ask(a, "boost", {"points": a.points, "minutes": length(a.minutes, a.forever)}, None)


def cmd_full(a):
    ask(a, "full", {"minutes": length(a.minutes, a.forever)}, None)


def cmd_minimum(a):
    ask(a, "absolute", {"pct": a.percent, "minutes": length(a.minutes, a.forever)}, None)


def cmd_profile(a):
    s = pick(a.server)
    v = floor(s)
    profiles = v["config"]["profiles"]
    if not a.name:
        for pid, p in profiles.items():
            print(("* " if pid == v["profile"] else "  ") + f"{pid:<14} {p['name']}" + (" (default)" if pid == v["config"]["profile"] else ""))
        return
    pid = next((i for i, p in profiles.items() if a.name.lower() in (i, p["name"].lower())), None)
    if not pid:
        raise Problem(f"no profile called {a.name!r}; there are: {', '.join(profiles)}")
    if a.default:
        say(floor(s, "/config", {"profile": pid}), f"{profiles[pid]['name']} is the default profile.")
    else:
        ask(a, "override", {"profile": pid, "minutes": length(a.minutes, a.forever)}, None)


def cmd_cancel(a):
    s = pick(a.server)
    keys = {"boost": ["boost"], "target": ["target"], "full": ["full"], "profile": ["override"], "minimum": ["absolute"]}.get(
        a.what, ["boost", "target", "full", "override", "absolute"])
    say(floor(s, "/cancel", {"keys": keys}), "Cancelled; back to the schedule.")


def cmd_say(a):
    s = pick(a.server)
    p = floor(s, "/preview", {"phrase": " ".join(a.words)})
    print(p["text"] + "".join(f"\nNote: {w}" for w in p["warnings"]))
    if p["action"] == "cancel" and p["text"].startswith("Nothing"):
        return
    confirm("Do it?", a.yes)
    say(floor(s, "/cancel", {"keys": p["keys"]}) if p["action"] == "cancel" else floor(s, "/ask", {"key": p["key"], **p["body"]}), "Done.")


def cmd_mode(a):
    s = pick(a.server)
    if not a.mode:
        print(floor(s)["mode"].replace("_", "-"))
        return
    v = floor(s, "/mode", {"mode": a.mode.replace("-", "_")})
    print(f"Mode: {v['mode'].replace('_', ' ')}")
    if v.get("result") and not v["result"]["restored"]:
        print(f"The raised minimums were left in place: {v['result']['why']}")


def cmd_checks(a):
    v = floor(pick(a.server))
    if a.json:
        print(json.dumps(v["checks"], indent=2))
    else:
        for c in v["checks"]:
            print(f"[{'ok' if c['ok'] is True else 'NO' if c['ok'] is False else '??'}] {c['label']}: {c['detail']}")
    return 0 if v["ready"] else 1


def cmd_pins(a):
    s = pick(a.server)
    p = floor(s, "/pins", {})["result"]
    print(f"SSH {p['ssh']}\nTLS {p['tls']}")
    if a.accept or a.ssh:
        want = (a.ssh or p["ssh"], (a.tls or p["tls"]).replace(":", "").lower())
        if not a.ssh:
            confirm("Compare these with the iLO's own Administration > Security pages. Are they the same?", False)
        floor(s, "/pins", {"accept": True, "ssh": want[0], "tls": want[1]})
        print("Accepted.")


def cmd_accept_baseline(a):
    s = pick(a.server)
    v = floor(s)
    low = v["ilo"]["duty_low"]
    regs = v["registers"]["rows"]
    print("Registers: " + ", ".join(f"PWM {i} min {r['min']}" for i, r in regs.items()) if regs
          else "Lowest speeds seen: " + (", ".join(f"fan {int(i) + 1} {n / 2.55:.1f}%" for i, n in sorted(low.items(), key=lambda x: int(x[0]))) or "none yet"))
    confirm("Take these as the native minimums, never to go below?", a.yes)
    floor(s, "/accept-baseline", {})
    print("Accepted.")


def cmd_test(a):
    s = pick(a.server)
    confirm(f"Run each fan of {s['name']} {a.points} points faster in turn, then back?", a.yes)
    floor(s, "/test", {"points": a.points})
    shown = 0
    while True:
        t = floor(s)["test"]
        for r in t["rows"][shown:]:
            print(f"Fan {r['fan']}: {r['before'] / 2.55:.1f}% -> asked {r['asked'] / 2.55:.1f}% -> {(r['after'] or 0) / 2.55:.1f}% {'ok' if r['ok'] else 'FAILED'}")
        shown = len(t["rows"])
        if not t["running"]:
            print(("Passed: " if t["ok"] else "Failed: ") + t["result"])
            return 0 if t["ok"] else 1
        time.sleep(2)


def cmd_reset_ilo(a):
    s = pick(a.server)
    print("This restarts the iLO, not the server. The server and everything on it keep running. For a minute or two there is\n"
          "no iLO web page, remote console or virtual media, and its fan minimums go back to the firmware's own.")
    if input("Type RESET ILO to go on: ").strip() != "RESET ILO":
        raise Problem("not confirmed; nothing was changed")
    floor(s, "/reset-ilo", {"confirm": "RESET ILO"})
    print("Restarting. Fan Control reads the fan registers as soon as it is back.")


def cmd_token(a):
    if a.do == "create":
        if not a.kind or not a.name:
            raise Problem("rack-fan-control token create KIND NAME; KIND is hub, thermal, control, sensor, metrics or widget")
        t = api("/api/tokens", {"kind": a.kind, "name": a.name})["token"]
        if a.out:
            fd = os.open(a.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(t + "\n")
            print(f"Written to {a.out}")
        else:
            print(t)
    elif a.do == "revoke":
        rows = [t for t in api("/api/integrations")["tokens"] if a.kind in (t["id"], t["name"])]
        if len(rows) != 1:
            raise Problem("name one token by its id or name: rack-fan-control token list")
        api("/api/tokens/revoke", {"id": rows[0]["id"]})
        print("Revoked.")
    else:
        for t in api("/api/integrations")["tokens"]:
            print(f"{t['id']}  {t['kind']:<8} {t['name']}")


def cmd_systems(a):
    if a.do == "add":
        if not a.url:
            raise Problem("rack-fan-control systems add https://address:port --token-file FILE")
        seen = api("/api/systems/look", {"url": a.url})
        if seen["pin"]:
            shown = ":".join(re.findall("..", seen["pin"]))
            print(f"It shows the certificate\n  {shown}")
            if a.pin:
                if a.pin.replace(":", "").lower() != seen["pin"]:
                    raise Problem("that is not the certificate you gave; nothing was sent")
            else:
                confirm("Compare it with `rack-fan-control fingerprint` over there. Is it the same?", False)
        token = open(a.token_file, encoding="utf-8").read().strip() if a.token_file else getpass.getpass("Dashboard token: ")
        r = api("/api/systems", {"url": seen["url"], "token": token, "pin": seen["pin"], "name": a.name})
        print(f"Added {r['name']}")
    elif a.do == "remove":
        api(f"/api/systems/{quote(a.url or '')}/delete", {})
        print("Removed.")
    else:
        for x in api("/api/systems")["systems"]:
            print(f"{x['id']:<16} {x['url']:<34} {'ok' if x['ok'] else x['error']}")


def cmd_set_password(a):
    if a.stdin:
        new = sys.stdin.readline().rstrip("\r\n")
    else:
        new = getpass.getpass("New password: ")
        if getpass.getpass("Again: ") != new:
            raise Problem("they are not the same; nothing was changed")
    api("/api/password", {"role": "viewer" if a.viewer else "admin", "password": new})
    print("Password changed. Every browser is signed out.")


def cmd_fingerprint(a):
    p = api("/api/systems").get("fingerprint")
    if not p:
        raise Problem("this installation does not use HTTPS")
    print(":".join(re.findall("..", p)))


def cmd_backup(a):
    data = api("/api/export" + ("?secrets=1" if a.secrets else ""), raw=True)
    fd = os.open(a.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    print(f"Saved to {a.file}")


# ---------------------------------------------------------------- full screen

def cmd_tui(a):
    import curses
    s = pick(a.server)
    floor(s)
    curses.wrapper(tui, s)


KEYS = "t target  b more cooling  f full cooling  p profile  c cancel all  m mode  q quit"


def tui(scr, s):
    import curses
    curses.curs_set(0)
    curses.use_default_colors()
    scr.timeout(1000)
    said, v, at = "", None, 0

    def put(y, x, text, attr=0):
        h, w = scr.getmaxyx()
        if 0 <= y < h and x < w - 1:
            scr.addnstr(y, x, text, w - x - 1, attr)

    def prompt(text):
        h, _ = scr.getmaxyx()
        scr.move(h - 2, 0)
        scr.clrtoeol()
        put(h - 2, 0, text, curses.A_BOLD)
        curses.echo()
        curses.curs_set(1)
        scr.timeout(-1)
        try:
            return scr.getstr(h - 2, len(text) + 1, 30).decode("utf-8", "replace").strip()
        finally:
            curses.noecho()
            curses.curs_set(0)
            scr.timeout(1000)

    def minutes():
        text = prompt("For how many minutes (empty: until cancelled)?")
        return int(text) if text else None

    def send(path, body):
        nonlocal said, at
        try:
            p = floor(s, "/preview", body) if path == "/ask" else {"text": "Done", "warnings": []}
            floor(s, path, body)
            said, at = ". ".join([p["text"], *p["warnings"]]), 0
        except Problem as e:
            said = f"Not done: {e}"

    while True:
        if time.monotonic() - at > 2:
            try:
                v, at = floor(s), time.monotonic()
            except Problem as e:
                said, at = str(e), time.monotonic()
        scr.erase()
        h, w = scr.getmaxyx()
        if v:
            rows = lines(s, v)
            bad = v["phase"] in ("emergency", "failsafe", "degraded", "security", "reconnecting")
            put(0, 0, rows[0], curses.A_BOLD | (curses.A_REVERSE if bad else 0))
            for y, text in enumerate(rows[1:], 2):
                put(y, 0, text)
            y, wide = len(rows) + 2, max(10, min(60, w - 34))
            for f in v["fans"]:
                n = round((f["pct"] or 0) / 100 * wide)
                bar = list("#" * n + "." * (wide - n))
                if f["minimum"] is not None:
                    bar[min(wide - 1, round(f["minimum"] / 100 * wide))] = "|"
                put(y, 2, f"{f['name']:<7}{''.join(bar)} {'-' if f['pct'] is None else round(f['pct'], 1)}%" + (f"  >= {f['minimum']:g}%" if f["minimum"] is not None else ""))
                y += 1
            put(y, 2, "# speed now   | confirmed minimum")
        put(h - 3, 0, said, curses.A_BOLD)
        put(h - 1, 0, KEYS, curses.A_REVERSE)
        k = scr.getch()
        try:
            if k in (ord("q"), 27):
                return
            if k == ord("t"):
                c = prompt("Keep the hottest CPU under how many °C?")
                if c:
                    send("/ask", {"key": "target", "celsius": float(c), "minutes": minutes()})
            elif k == ord("b"):
                c = prompt("How many points more?")
                if c:
                    send("/ask", {"key": "boost", "points": float(c), "minutes": minutes()})
            elif k == ord("f"):
                send("/ask", {"key": "full", "minutes": 10})
            elif k == ord("c"):
                send("/cancel", {"keys": ["boost", "target", "full", "override", "absolute"]})
            elif k == ord("p") and v:
                c = prompt("Profile (" + ", ".join(v["config"]["profiles"]) + ")?")
                if c:
                    send("/ask", {"key": "override", "profile": c, "minutes": minutes()})
            elif k == ord("m"):
                c = prompt("Mode: monitor, dry_run or control?")
                if c:
                    send("/mode", {"mode": c})
        except ValueError:
            said = "Not done: that is not a number"


def parser():
    p = argparse.ArgumentParser(prog="rack-fan-control", description="Look at and steer Fan Control on this machine. Without a command: status.")
    p.add_argument("--server", help="which server, when there are several (its id or name)")
    sub = p.add_subparsers(dest="cmd")

    def add(name, fn, text, timed=None):
        c = sub.add_parser(name, help=text, description=text)
        c.set_defaults(fn=fn)
        if timed:
            c.add_argument("--minutes", type=int, default=timed, help=f"for how long (default {timed})")
            c.add_argument("--forever", action="store_true", help="until cancelled")
        return c

    add("status", cmd_status, "what is going on, and why").add_argument("--json", action="store_true")
    add("tui", cmd_tui, "the same, full screen, with keys to steer")
    add("target", cmd_target, "keep the hottest CPU under a temperature", 30).add_argument("celsius", type=float)
    add("boost", cmd_boost, "more cooling: points on top of the profile", 30).add_argument("points", type=float)
    add("full", cmd_full, "every fan to 100%%", 10)
    add("minimum", cmd_minimum, "never less than this speed", 30).add_argument("percent", type=float)
    c = add("profile", cmd_profile, "list profiles, or use one for a while", 60)
    c.add_argument("name", nargs="?")
    c.add_argument("--default", action="store_true", help="make it the default instead")
    add("cancel", cmd_cancel, "end what was asked for by hand").add_argument("what", nargs="?", choices=["boost", "target", "full", "profile", "minimum", "all"], default="all")
    c = add("say", cmd_say, 'a sentence: say "keep CPU under 65 C for 30 minutes"')
    c.add_argument("words", nargs="+")
    c.add_argument("--yes", action="store_true")
    add("mode", cmd_mode, "monitor, dry-run or control").add_argument("mode", nargs="?", choices=["monitor", "dry-run", "control"])
    add("checks", cmd_checks, "what must be true before control").add_argument("--json", action="store_true")
    c = add("pins", cmd_pins, "show the iLO's SSH key and certificate, and accept them")
    c.add_argument("--accept", action="store_true")
    c.add_argument("--ssh", help="accept only if it is this fingerprint (SHA256:...)")
    c.add_argument("--tls", help="and the certificate this one")
    c = add("accept-baseline", cmd_accept_baseline, "take the minimums read or observed as the native ones")
    c.add_argument("--yes", action="store_true")
    c = add("test", cmd_test, "prove that each fan follows")
    c.add_argument("--points", type=int, default=4)
    c.add_argument("--yes", action="store_true")
    add("reset-ilo", cmd_reset_ilo, "restart the iLO so that its fan registers can be read")
    c = add("token", cmd_token, "tokens for other programs")
    c.add_argument("do", choices=["list", "create", "revoke"], nargs="?", default="list")
    c.add_argument("kind", nargs="?", help="hub, thermal, control, sensor, metrics or widget; for revoke, the token")
    c.add_argument("name", nargs="?")
    c.add_argument("--out", help="write it to this file (mode 600) instead of the screen")
    c = add("systems", cmd_systems, "other systems shown on this one's page")
    c.add_argument("do", choices=["list", "add", "remove"], nargs="?", default="list")
    c.add_argument("url", nargs="?", help="its address; for remove, its id")
    c.add_argument("--name")
    c.add_argument("--token-file")
    c.add_argument("--pin", help="the certificate fingerprint it must show")
    c = add("set-password", cmd_set_password, "change the web page's password")
    c.add_argument("--viewer", action="store_true", help="the read-only account's")
    c.add_argument("--stdin", action="store_true", help="read it from standard input")
    add("fingerprint", cmd_fingerprint, "this installation's HTTPS certificate, to compare when connecting it elsewhere")
    c = add("backup", cmd_backup, "save every setting to a file")
    c.add_argument("file")
    c.add_argument("--secrets", action="store_true", help="with passwords")
    return p


def main(argv=None):
    a = parser().parse_args(argv)
    if not a.cmd:
        a.fn, a.json = cmd_status, False
    try:
        return a.fn(a) or 0
    except Problem as e:
        print(f"rack-fan-control: {e}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        return 130


if __name__ == "__main__":
    sys.exit(main())
