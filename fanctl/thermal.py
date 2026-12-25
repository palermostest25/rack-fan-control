"""The thermal snapshot other programs read: /api/v1/thermal. Read-only, versioned, with its units in the names.
Fields are only ever added within v1. It holds no address, account or setting of a BMC."""

import time
from datetime import datetime, timezone

from .config import INTERVAL, VERSION

SCHEMA = "fan-control.thermal/v1"
EXPIRES = 60  # s after which a reader should call what it has stale


def iso(t):
    return None if not t else datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def snapshot(servers, more=()):
    now = time.time()
    return {"schema": SCHEMA, "app_version": VERSION, "generated_at": iso(now), "expires_at": iso(now + EXPIRES),
            "servers": [one(s, now) for s in servers] + list(more)}


def one(srv, now):
    with srv.lock:
        s = dict(srv.state)
        alarms = [e for e in list(srv.events)[:20] if e["level"] in ("warn", "error") and now - e["t"] < 3600][:5]
    floors = hasattr(srv, "cfg_floor")
    sens = s["sensors"] or {}
    old = not s["updated"] or now - s["updated"] > max(60, INTERVAL * 4)
    out = {"id": srv.id, "name": srv.name, "model": s["model"], "control": "minimum_floor" if floors else srv.driver.semantics,
           "last_sample_at": iso(s["updated"]), "hottest_cpu_celsius": s["cpu_temp"], "inlet_celsius": sens.get("inlet"), "power_watts": sens.get("watts"),
           "reason": s["reason"], "events": [{"at": iso(e["t"]), "level": e["level"], "message": e["msg"]} for e in alarms], "path": f"/#/server/{srv.id}"}
    if floors:
        v = srv.view()
        link = v["links"]
        profile = srv.cfg_floor["profiles"].get(v["profile"], {})
        bad = [c for c in v["checks"] if c["ok"] is False]
        faults = [f"{f['name']} failed" for f in v["fans"] if not f["ok"]] + [f"no reading: {m}" for m in v["missing"]] + [f"{c['label']}: {c['detail']}" for c in bad if c["gate"]]
        out.update(
            state=v["phase"], state_detail=v["phase_why"], profile={"id": v["profile"], "name": profile.get("name"), "schedule_entry": v["entry"]},
            cpu_packages=[reading(r) for r in v["cpus"]], hottest_drive_celsius=max((r["value"] for r in v["readings"] if r["kind"] == "storage" and r["quality"] == "ok"), default=None),
            requested_minimum_percent=v["requested"], confirmed_minimum_percent=v["confirmed"],
            target=None if not v["target"] else {"celsius": v["target"]["celsius"], "unmet": v["target"]["unmet"]},
            fans=[{"name": f["name"], "duty_percent": f["pct"], "rpm": f.get("rpm"), "healthy": f["ok"], "requested_minimum_percent": f["requested"],
                   "confirmed_minimum_percent": f["minimum"], "quality": f["quality"], "sampled_at": iso(f["t"])} for f in v["fans"]],
            transport={"active": link["send"]["how"], "connected": link["send"]["state"] == "connected", "can_write": link["send"]["ok"],
                       "last_confirmed_at": iso(link["verify"]["t"])}, faults=faults)
    else:
        fans = sens.get("fans", [])
        out.update(state="failsafe" if s["failsafe"] else {"auto": "automatic", "manual": "controlling", "monitor": "monitoring"}.get(s["effective"], "starting"),
                   state_detail=s["error"] or s["reason"], profile=None, cpu_packages=[], hottest_drive_celsius=None, requested_minimum_percent=None,
                   confirmed_minimum_percent=None, target=None,
                   fans=[{"name": f["name"], "duty_percent": f["pct"], "rpm": f["rpm"], "healthy": f.get("ok", True), "requested_minimum_percent": None,
                          "confirmed_minimum_percent": None, "quality": "stale" if old else "ok", "sampled_at": iso(s["updated"])} for f in fans],
                   transport=None, faults=list(sens.get("faults", [])))
    out["health"], out["health_reason"] = health(out, s, old)
    return out


def reading(r):
    return {"name": r["name"], "celsius": r["value"], "source": r["source"], "quality": r["quality"], "sampled_at": iso(r["t"])}


def health(out, s, old):
    if old:
        return "stale", "no recent sample"
    if s["error"]:
        return "critical", s["error"]
    if out["state"] in ("emergency", "security") or any(not f["healthy"] for f in out["fans"]):
        return "critical", out["faults"][0] if out["faults"] else out["state_detail"]
    if out["state"] in ("failsafe", "degraded", "reconnecting"):
        return "warning", out["state_detail"]
    return "ok", "normal"
