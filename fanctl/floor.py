"""Minimum-floor decisions: what every fan's minimum should be, and why.

Pure functions and small state machines, no I/O. The rule of this file: demands only ever add up to more
cooling. Every profile curve, a boost, a target, a hot component, a lost sensor each ask for a floor, and
the highest one wins; nothing here can hold a fan back, since the BMC may always go above a floor."""

import json
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .ilo4 import RAW_MAX, raw_of

MODES = ("monitor", "dry_run", "control")
TRANSPORTS = ("auto", "direct", "lan")
HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
MAX_MINUTES = 7 * 24 * 60
SOURCES = ("cpu", "inlet", "storage")  # besides these, a curve may follow any single sensor by its key

CPU_CURVE = [[40, 25], [50, 30], [60, 40], [70, 60], [80, 100]]
INLET_CURVE = [[25, 25], [30, 35], [35, 55], [40, 100]]


def _shift(points, by, least):
    return [[t, max(least, min(100, p + by))] for t, p in points]


def _profile(name, cpu, inlet, least, target=None, note=""):
    return {"name": name, "note": note, "min_floor": least, "max_floor": 100, "target": target,
            "curves": [{"id": "cpu", "name": "Hottest CPU package", "source": "cpu", "scope": "all", "points": cpu},
                       {"id": "inlet", "name": "Inlet air", "source": "inlet", "scope": "all", "points": inlet}]}


def starter_profiles():
    """Starting points to measure and adjust, not limits anyone has verified for a given machine."""
    return {
        "balanced": _profile("Balanced", CPU_CURVE, INLET_CURVE, 20, note="Earlier than the iLO on its own, slow to come down."),
        "night": _profile("Night", [[40, 20], [50, 24], [60, 34], [70, 55], [80, 100]],
                          [[25, 20], [30, 28], [35, 50], [40, 100]], 15,
                          note="Less added cooling while cool; the same protection when hot."),
        "hot-day": _profile("Hot day", _shift(CPU_CURVE, 10, 35), _shift(INLET_CURVE, 10, 35), 35,
                            note="A head start for a hot room."),
        "performance": _profile("Performance", _shift(CPU_CURVE, 20, 45), _shift(INLET_CURVE, 15, 40), 45,
                                note="Loud, for long heavy loads."),
        "low-load": _profile("Vacation / low load", [[40, 18], [50, 24], [60, 38], [70, 60], [80, 100]],
                             [[25, 18], [30, 30], [35, 55], [40, 100]], 15, note="For a machine left mostly idle."),
        "boost": _profile("Boost", _shift(CPU_CURVE, 30, 60), _shift(INLET_CURVE, 25, 60), 60,
                          note="To cool down before or during a heavy job; pick it for a limited time."),
    }


DEFAULT_CONFIG = {
    "version": 1,
    "mode": "monitor",
    "transport": "auto",
    "local_host": False,          # this program runs on the server this iLO belongs to
    "host_uuid": "",              # that server's UUID, checked against what the iLO says
    "profile": "balanced",        # outside every schedule entry
    "profiles": None,             # filled with starter_profiles()
    "groups": {},                 # name -> [fan numbers]
    "schedule": {"enabled": False, "timezone": "UTC", "entries": []},
    # degC, seconds, points per minute, and seconds a CPU temperature is averaged over: it jumps with every task
    "smoothing": {"hysteresis": 3, "hold": 120, "down_rate": 6, "average": 15},
    "safety": {"cpu_emergency": 85, "failure_floor": 70, "component_margin": 5, "inlet_alert": 35, "expected_fans": None},
    "limits": {},                 # sensor key -> alert temperature
}


DRIVE_CURVE = [[40, 25], [45, 30], [50, 40], [55, 65], [60, 100]]


def board_profiles():
    """For a computer without a BMC: no inlet sensor, but drives that the board's own fan control never looks at."""
    out = {}
    for pid, p in starter_profiles().items():
        by = {"balanced": 0, "night": -5, "hot-day": 10, "performance": 20, "low-load": -5, "boost": 30}[pid]
        drives = {"id": "drives", "name": "Hottest drive", "source": "storage", "scope": "all", "points": _shift(DRIVE_CURVE, by, p["min_floor"])}
        out[pid] = {**p, "curves": [p["curves"][0], drives]}
    return out


def default_config(kind="ilo"):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    cfg["profiles"] = board_profiles() if kind == "board" else starter_profiles()
    return cfg


# ---------------------------------------------------------------- validation

def number(v, lo, hi, what, whole=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"{what} must be a number from {lo:g} to {hi:g}")
    if whole and v != int(v):
        raise ValueError(f"{what} must be a whole number")
    return int(v) if v == int(v) else round(float(v), 1)


def text(v, what, most=60):
    v = str(v if v is not None else "").strip()
    if not 1 <= len(v) <= most or not v.isprintable():
        raise ValueError(f"{what} needs 1 to {most} printable characters")
    return v


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40] or "profile"


def validate_points(points, what="the curve"):
    if not isinstance(points, list) or not 2 <= len(points) <= 20:
        raise ValueError(f"{what} needs 2 to 20 points")
    out = []
    for p in points:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError(f"{what}: each point is [temperature, percent]")
        out.append([number(p[0], 0, 120, f"{what}: a temperature"), number(p[1], 0, 100, f"{what}: a floor")])
    for (t0, p0), (t1, p1) in zip(out, out[1:], strict=False):
        if t1 <= t0:
            raise ValueError(f"{what}: temperatures must rise from point to point ({t0:g} then {t1:g})")
        if p1 < p0:
            raise ValueError(f"{what}: a floor may not fall as it gets hotter ({p0:g} % then {p1:g} %)")
    return out


def validate_scope(scope, groups):
    if scope in (None, "all"):
        return "all"
    if isinstance(scope, str) and scope.startswith("group:"):
        if scope[6:] not in groups:
            raise ValueError(f"there is no fan group called {scope[6:]!r}")
        return scope
    if isinstance(scope, list) and scope and all(type(n) is int and 1 <= n <= 32 for n in scope):
        return sorted(set(scope))
    raise ValueError("choose all fans, a fan group, or a list of fan numbers")


def fans_of(scope, groups, fans):
    if scope == "all":
        return set(fans)
    if isinstance(scope, str):
        return set(groups.get(scope[6:], [])) & set(fans)
    return set(scope) & set(fans)


def validate_profile(p, groups, what="profile"):
    if not isinstance(p, dict):
        raise ValueError(f"{what} is not a profile")
    name = text(p.get("name"), "the profile name", 40)
    curves, ids = [], set()
    rows = p.get("curves", [])
    if not isinstance(rows, list) or len(rows) > 16:
        raise ValueError(f"{name}: at most 16 curves")
    for c in rows:
        if not isinstance(c, dict):
            raise ValueError(f"{name}: a curve is not readable")
        source = str(c.get("source") or "")
        if source not in SOURCES and not (re.match(r"(host|bmc|push):", source) and len(source) <= 120 and source.isprintable()):
            raise ValueError(f"{name}: choose a temperature for each curve")
        cid = slug(c.get("id") or c.get("name") or source)
        while cid in ids:
            cid += "-2"
        ids.add(cid)
        curves.append({"id": cid, "name": text(c.get("name") or source, "the curve name"), "source": source,
                       "scope": validate_scope(c.get("scope"), groups),
                       "points": validate_points(c.get("points"), f"{name}, {c.get('name') or source}")})
    target, least = p.get("target"), number(p.get("min_floor", 0), 0, 100, "the minimum floor")
    most = number(p.get("max_floor", 100), 10, 100, "the most to ask for")
    if most < least:
        raise ValueError(f"{name}: the most to ask for ({most:g} %) is under the least ({least:g} %)")
    return {"name": name, "note": str(p.get("note") or "")[:200], "min_floor": least, "max_floor": most,
            "target": None if target is None else number(target, 40, 90, "the target temperature"), "curves": curves}


def zone(name):
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError, OSError, TypeError) as e:
        raise ValueError(f"unknown time zone {str(name)[:40]!r}") from e


def validate_config(new, current=None):
    """A full configuration from a partial one. Unknown keys are refused, so a typo is heard of."""
    cfg = json.loads(json.dumps(current or default_config()))
    if not isinstance(new, dict):
        raise ValueError("expected an object")
    unknown = set(new) - set(DEFAULT_CONFIG)
    if unknown:
        raise ValueError(f"unknown setting {sorted(unknown)[0]!r}")
    cfg.update({k: v for k, v in new.items() if k not in ("smoothing", "safety", "schedule")})
    if cfg["mode"] not in MODES:
        raise ValueError("mode must be monitor, dry_run or control")
    if cfg["transport"] not in TRANSPORTS:
        raise ValueError("connection must be auto, direct or lan")
    if type(cfg["local_host"]) is not bool:
        raise ValueError("local_host must be true or false")
    cfg["host_uuid"] = str(cfg["host_uuid"] or "").strip().lower()
    if cfg["host_uuid"] and not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", cfg["host_uuid"]):
        raise ValueError("the host UUID is not one")
    groups = cfg["groups"]
    if not isinstance(groups, dict) or len(groups) > 16:
        raise ValueError("at most 16 fan groups")
    clean = {}
    for name, fans in groups.items():
        scope = validate_scope(fans if isinstance(fans, list) else [], {})
        clean[text(name, "the group name", 30)] = scope
    cfg["groups"] = groups = clean
    profiles = cfg["profiles"]
    if not isinstance(profiles, dict) or not 1 <= len(profiles) <= 30:
        raise ValueError("keep 1 to 30 profiles")
    cfg["profiles"] = {pid: validate_profile(p, groups) for pid, p in profiles.items()
                       if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(pid)) or _bad(f"profile id {str(pid)[:40]!r} is not valid")}
    if cfg["profile"] not in cfg["profiles"]:
        raise ValueError("the default profile does not exist")
    cfg["schedule"] = validate_schedule({**cfg["schedule"], **_part(new, "schedule")}, cfg["profiles"])
    sm = {**cfg["smoothing"], **_part(new, "smoothing")}
    cfg["smoothing"] = {"hysteresis": number(sm.get("hysteresis"), 0, 10, "hysteresis"), "hold": number(sm.get("hold"), 0, 1800, "hold"),
                        "down_rate": number(sm.get("down_rate"), 1, 100, "the slow-down rate"), "average": number(sm.get("average", 15), 0, 60, "the averaging time")}
    sa = {**cfg["safety"], **_part(new, "safety")}
    cfg["safety"] = {"cpu_emergency": number(sa.get("cpu_emergency"), 60, 90, "the CPU emergency temperature"),
                     "failure_floor": number(sa.get("failure_floor"), 50, 100, "the lost-sensor floor"),
                     "component_margin": number(sa.get("component_margin"), 2, 20, "the component margin"),
                     "inlet_alert": number(sa.get("inlet_alert"), 20, 45, "the inlet alert"),
                     "expected_fans": None if sa.get("expected_fans") is None else number(sa["expected_fans"], 1, 32, "the number of fans", True)}
    if not isinstance(cfg["limits"], dict) or len(cfg["limits"]) > 64:
        raise ValueError("at most 64 sensor alerts")
    cfg["limits"] = {text(k, "a sensor", 120): number(v, 10, 120, "a sensor alert") for k, v in cfg["limits"].items()}
    cfg["version"] = 1
    return cfg


def _bad(msg):
    raise ValueError(msg)


def _part(new, key):
    v = new.get(key, {})
    if not isinstance(v, dict):
        raise ValueError(f"{key} is not readable")
    return v


def validate_schedule(s, profiles):
    if type(s.get("enabled")) is not bool:
        raise ValueError("the schedule is on or off")
    zone(s.get("timezone"))
    entries = s.get("entries")
    if not isinstance(entries, list) or len(entries) > 40:
        raise ValueError("at most 40 schedule entries")
    out = []
    for e in entries:
        if not isinstance(e, dict):
            raise ValueError("a schedule entry is not readable")
        days = e.get("days")
        if not isinstance(days, list) or not days or not all(type(d) is int and 0 <= d <= 6 for d in days):
            raise ValueError("pick at least one day for each schedule entry")
        if not (HHMM.fullmatch(str(e.get("start"))) and HHMM.fullmatch(str(e.get("end")))):
            raise ValueError("schedule times look like 22:30")
        if e.get("profile") not in profiles:
            raise ValueError("a schedule entry uses a profile that does not exist")
        out.append({"name": text(e.get("name") or profiles[e["profile"]]["name"], "the entry name", 40), "profile": e["profile"],
                    "days": sorted(set(days)), "start": e["start"], "end": e["end"], "enabled": e.get("enabled", True) is True})
    return {"enabled": s["enabled"], "timezone": str(s["timezone"]), "entries": out}


# ---------------------------------------------------------------- schedule
#
# The first entry in the list that covers the moment wins; outside all of them the default profile runs.
# An entry past midnight belongs to the day it starts on, and start == end is the whole day.

def _covers(entry, local):
    minute, day = local.hour * 60 + local.minute, local.weekday()
    a, b = (int(entry[k][:2]) * 60 + int(entry[k][3:]) for k in ("start", "end"))
    if a == b:
        return day in entry["days"]
    if a < b:
        return day in entry["days"] and a <= minute < b
    return (day in entry["days"] and minute >= a) or ((day - 1) % 7 in entry["days"] and minute < b)


def scheduled(cfg, now):
    """(profile id, entry name or None) at `now` (Unix time)."""
    s = cfg["schedule"]
    if s["enabled"]:
        local = datetime.fromtimestamp(now, zone(s["timezone"]))
        for e in s["entries"]:
            if e["enabled"] and _covers(e, local):
                return e["profile"], e["name"]
    return cfg["profile"], None


def next_change(cfg, now):
    """{"t", "profile"} of the next time the schedule picks another profile, or None within 8 days."""
    s = cfg["schedule"]
    if not s["enabled"] or not s["entries"]:
        return None
    tz = zone(s["timezone"])
    today = datetime.fromtimestamp(now, tz).date()
    times = {"00:00"} | {e[k] for e in s["entries"] if e["enabled"] for k in ("start", "end")}
    moments = sorted({datetime(d.year, d.month, d.day, int(t[:2]), int(t[3:]), tzinfo=tz).astimezone(timezone.utc).timestamp()
                      for n in range(9) for d in [today + timedelta(days=n)] for t in times})
    current = scheduled(cfg, now)[0]
    for t in moments:
        if t > now:
            pid = scheduled(cfg, t)[0]
            if pid != current:
                return {"t": t, "profile": pid}
    return None


# ---------------------------------------------------------------- demand

def curve_at(points, temp):
    if temp <= points[0][0]:
        return float(points[0][1])
    for (t0, p0), (t1, p1) in zip(points, points[1:], strict=False):
        if temp <= t1:
            return p0 + (p1 - p0) * (temp - t0) / (t1 - t0)
    return float(points[-1][1])


class Curves:
    """Each curve's own memory: up at once, down only once it is `hysteresis` degrees cooler."""
    def __init__(self):
        self.last = {}

    def value(self, key, points, temp, hysteresis):
        up, was = curve_at(points, temp), self.last.get(key)
        out = up if was is None or up >= was else min(was, curve_at(points, temp + hysteresis))
        self.last[key] = out
        return out

    def forget(self):
        self.last.clear()


class Smoother:
    """Per fan: a higher floor applies at once; a lower one after `hold` seconds, then `rate` points a minute."""
    def __init__(self):
        self.now = {}    # fan -> floor in force
        self.since = {}  # fan -> when demand first fell under it
        self.at = {}

    def step(self, fan, want, t, hold, rate):
        have = self.now.get(fan)
        if have is None or want >= have:
            self.now[fan] = want
            self.since.pop(fan, None)
        else:
            start = self.since.setdefault(fan, t)
            if t - start >= hold:
                self.now[fan] = max(want, have - rate * max(0.0, t - max(self.at.get(fan, t), start + hold)) / 60)
        self.at[fan] = t
        return self.now[fan]

    def forget(self):
        self.now.clear()
        self.since.clear()


class Target:
    """Extra cooling on top of the profile so the hottest CPU package stays under a temperature. Bounded steps,
    a pause after each to see what it did, a dead band, and no memory of past error to wind up."""
    EVERY = 20        # s between steps up
    UP = (2, 6)       # points per step, least and most
    DEAD = 1.0        # within this many degrees under the target: leave it
    HEADROOM = 3.0    # this far under it...
    SUSTAINED = 120   # ...for this long, before giving any back
    DOWN_EVERY, DOWN = 30, 1
    UNMET = 180       # s at full floors and still over: say it cannot be met

    def __init__(self):
        self.reset()

    def reset(self):
        self.extra, self.goal = 0.0, None
        self.stepped = self.cool_since = self.full_since = self.previous = None

    def step(self, goal, temp, base, t):
        """The extra points now. base: the highest floor the profile already asks for."""
        if goal != self.goal:
            self.reset()
            self.goal = goal
        if temp is None:  # not known: keep what there is; a lost sensor has its own floor
            return self.extra
        room, over = max(0.0, 100 - base), temp - goal
        due = self.stepped is None or t - self.stepped >= self.EVERY
        if over > 0 or over > -self.DEAD:
            self.cool_since = None
            falling = self.previous is not None and temp < self.previous - 1
            if over > 0 and due and not falling:
                self.extra += max(self.UP[0], min(self.UP[1], over * 1.5))
                self.stepped = t
            if due:
                self.previous = temp
        elif over < -self.HEADROOM:
            self.cool_since = t if self.cool_since is None else self.cool_since
            if self.extra and t - self.cool_since >= self.SUSTAINED and t - (self.stepped or 0) >= self.DOWN_EVERY:
                self.extra -= self.DOWN
                self.stepped = t
            self.previous = temp
        else:
            self.cool_since = None
        self.extra = min(room, max(0.0, self.extra))
        if over > 0 and self.extra >= room:
            self.full_since = t if self.full_since is None else self.full_since
        else:
            self.full_since = None
        return self.extra

    def unmet(self, t):
        return self.full_since is not None and t - self.full_since >= self.UNMET


CAP_LIFT = 10  # °C under the emergency temperature over which a profile's limit gives way


def cap(profile, cpu, emergency):
    """The most a profile asks for now. A limit is for quiet, not for heat: it gives way over the last degrees before
    the emergency temperature, and does not hold at all without a CPU reading."""
    most = profile.get("max_floor", 100)
    if cpu is None:
        return 100
    return most + (100 - most) * min(1, max(0, (cpu - (emergency - CAP_LIFT)) / CAP_LIFT))


def component_demand(value, crit, margin):
    """What a part near its limit asks for on its own: 60 % at `margin` under it, 100 % at the limit."""
    if value is None or crit is None or value < crit - margin:
        return None
    return min(100.0, 60 + 40 * (value - (crit - margin)) / margin)


def resolve(source, readings):
    """The reading a curve follows: the hottest valid one for "cpu" and "storage", the inlet, or a single sensor. None when
    it is not there, not valid or too old: a value that cannot be trusted is never a cool one."""
    good = [r for r in readings if r["quality"] == "ok" and r["value"] is not None]
    if source == "cpu":
        rows = [r for r in readings if r["kind"] == "cpu_package"]
        if not rows or any(r["quality"] != "ok" for r in rows):  # one socket unseen could be the hot one
            return None
        return max(rows, key=lambda r: r["value"])
    if source == "storage":
        rows = [r for r in good if r["kind"] == "storage"]  # a drive that sleeps or was pulled is no fault; all of them are
        return max(rows, key=lambda r: r["value"], default=None)
    if source == "inlet":
        return next((r for r in good if r["kind"] == "inlet"), None)
    return next((r for r in good if r["key"] == source), None)


def demand(cfg, profile_id, readings, fans, native, runtime, curves, target, t, emergency=None, trouble=()):
    """What every fan's minimum should be before smoothing.

    fans: fan numbers. native: fan -> verified native minimum in percent. runtime: {"boost": {"points",
    "scope"}, "target": {"celsius", "scope"}, "full": bool, "absolute": {scope text: percent}}.
    emergency: a reason for full floors. trouble: reasons the temperatures cannot be trusted.
    Returns {"fans": {n: {"base", "want", "urgent", "why", "parts"}}, "missing": [...], "target": {...}}."""
    profile, groups = cfg["profiles"][profile_id], cfg["groups"]
    missing, parts = [], {n: [(native.get(n, 0), "native minimum")] for n in fans}
    for n in fans:
        if profile["min_floor"]:
            parts[n].append((profile["min_floor"], f"{profile['name']} minimum"))
    for c in profile["curves"]:
        r = resolve(c["source"], readings)
        if r is None:
            if c["source"] == "storage" and not any(x["kind"] == "storage" for x in readings):
                continue  # a computer whose drives never reported a temperature; one that did is in the list
            missing.append(c["name"])
            continue
        v = curves.value(f"{profile_id}/{c['id']}", c["points"], r["value"], cfg["smoothing"]["hysteresis"])
        for n in fans_of(c["scope"], groups, fans):
            parts[n].append((v, f"{r['name']} at {r['value']:.0f}°C"))
    cpu = resolve("cpu", readings)
    if cpu is None and "CPU packages" not in missing:
        missing.append("CPU packages")
    base, most = {n: max(parts[n], key=lambda p: p[0]) for n in fans}, cap(profile, cpu["value"] if cpu else None, cfg["safety"]["cpu_emergency"])
    for n in fans:
        limit = max(most, native.get(n, 0))
        if base[n][0] > limit:
            base[n] = (limit, f"{base[n][1]}, limited by {profile['name']}")

    boost, goal = runtime.get("boost"), runtime.get("target")
    if not goal and profile.get("target"):
        goal = {"celsius": profile["target"], "scope": "all", "from": "profile"}
    extra, target_info = 0.0, None
    if goal:
        top = max((base[n][0] for n in fans), default=0)
        extra = target.step(goal["celsius"], cpu["value"] if cpu else None, top, t)
        target_info = {"celsius": goal["celsius"], "extra": round(extra, 1), "unmet": target.unmet(t),
                       "from": goal.get("from", "manual")}
    else:
        target.reset()

    margin, hot = cfg["safety"]["component_margin"], []
    for r in readings:
        if r["quality"] == "ok" and r["kind"] not in ("cpu_package", "cpu_core", "cpu_bmc"):
            v = component_demand(r["value"], r.get("crit"), margin)
            if v is not None:
                hot.append((v, f"{r['name']} at {r['value']:.0f}°C, near its {r['crit']:.0f}°C limit"))

    out = {}
    for n in fans:
        rows = [(base[n][0], base[n][1], False)]
        if boost and n in fans_of(boost["scope"], groups, fans):
            rows.append((min(100, base[n][0] + boost["points"]), f"{base[n][1]}, plus {boost['points']:g} points", False))
        if goal and extra and n in fans_of(goal["scope"], groups, fans):
            limit = 100 if goal.get("from") != "profile" else max(most, base[n][0])  # what a person asks for by hand goes past it
            rows.append((min(limit, base[n][0] + extra), f"keeping under {goal['celsius']:g}°C", False))
        for scope, pct in (runtime.get("absolute") or {}).items():
            if n in fans_of(json.loads(scope), groups, fans):
                rows.append((pct, "your minimum", False))
        rows += [(v, why, True) for v, why in hot]
        if missing or trouble:
            why = trouble[0] if trouble else f"{missing[0]}: no reading to trust"
            rows.append((cfg["safety"]["failure_floor"], why, True))
        if runtime.get("full"):
            rows.append((100, "full cooling", False))
        if emergency:
            rows.append((100, emergency, True))
        want, why, urgent = max(rows, key=lambda r: r[0])
        out[n] = {"base": round(base[n][0], 1), "want": round(float(want), 2), "why": why, "urgent": urgent,
                  "parts": [{"pct": round(v, 1), "why": w} for v, w, _ in sorted(rows, key=lambda r: -r[0])]
                  + [{"pct": round(v, 1), "why": w} for v, w in sorted(parts[n], key=lambda p: -p[0]) if w != base[n][1]]}
    return {"fans": out, "missing": missing, "target": target_info}


def to_raw(pct, native_raw):
    """The register value for a floor: rounded up, never under the native minimum."""
    return min(RAW_MAX, max(native_raw, raw_of(min(100, max(0, pct)))))


