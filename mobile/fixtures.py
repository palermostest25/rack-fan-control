#!/usr/bin/env python3
"""A demo Fan Control for the apps' tests, with invented servers and the password "fan-control-demo".

  fixtures.py serve [NAMES]   on https://127.0.0.1:18443, its certificate also valid for NAMES (10.0.2.2 for an emulator)
  fixtures.py write           saves its answers to mobile/fixtures, which both apps' unit tests read
"""

import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT, PASSWORD = 18443, "fan-control-demo"


def start(names, data):
    env = {**os.environ, "DATA_DIR": data, "PORT": str(PORT), "BIND": "127.0.0.1", "TLS": "auto", "TLS_NAMES": names, "WEB_PASSWORD": PASSWORD, "CHECK_INTERVAL": "5",
           "CONTROL_SOCKET": f"{data}/c.sock", "SERVER_1_HOST": "demo", "SERVER_1_DRIVER": "demo-floor", "SERVER_1_NAME": "Rack 1U",
           "SERVER_2_HOST": "demo", "SERVER_2_NAME": "Tower"}
    return subprocess.Popen([sys.executable, "app.py", "--smoke"], cwd=ROOT, env=env)


def write(data):
    context = ssl.create_default_context(cafile=f"{data}/tls/ca.crt")
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), urllib.request.HTTPCookieProcessor())

    def call(path, body=None):
        r = urllib.request.Request(f"https://127.0.0.1:{PORT}{path}", None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
        with opener.open(r, timeout=20) as a:
            return json.load(a)

    call("/api/login", {"password": PASSWORD})
    call("/api/floor/ask?server=rack-1u", {"key": "boost", "points": 10, "minutes": 60, "scope": "all"})
    time.sleep(6)
    out = ROOT / "mobile/fixtures"
    out.mkdir(exist_ok=True)
    for name, answer in {
        "overview": call("/api/overview"), "floor": call("/api/floor?server=rack-1u"), "history": call("/api/history?server=tower&seconds=21600"),
        "preview": call("/api/floor/preview?server=rack-1u", {"key": "target", "celsius": 60, "minutes": 30, "scope": "all"}),
    }.items():
        if name == "overview":
            answer["drivers"] = []  # long, and the apps do not read it
        (out / f"{name}.json").write_text(json.dumps(answer, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    folder = tempfile.mkdtemp(prefix="fan")
    server = start(sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1", folder)
    try:
        if sys.argv[1:2] == ["write"]:
            time.sleep(12)
            write(folder)
        else:
            server.wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.terminate()
        server.wait()
        shutil.rmtree(folder, ignore_errors=True)
