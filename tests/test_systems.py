"""Two real instances, started as programs: an agent with HTTPS and a simulated floor server, and the page that
shows every machine. No hardware: the agent's server is the demo."""

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SID = "agent~rack-1u"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("openssl") and hasattr(socket, "AF_UNIX"), "needs openssl")
class Systems(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="fc"))
        cls.procs, cls.agent_port, cls.hub_port = [], free_port(), free_port()
        cls.sock = str(cls.dir / "c.sock")
        (cls.dir / "pw").write_text("agent-password\n")
        cls.addClassCleanup(cls.stop)
        cls.start("agent", PORT=cls.agent_port, TLS="auto", WEB_PASSWORD_FILE=cls.dir / "pw", CONTROL_SOCKET=cls.sock,
                  SERVER_1_HOST="demo", SERVER_1_DRIVER="demo-floor", SERVER_1_NAME="Rack 1U")
        cls.start("hub", PORT=cls.hub_port, WEB_PASSWORD="hub-password", VIEW_PASSWORD="hub-viewer")  # noqa: S106
        cls.wait(lambda: "CPU" in cls.cli("status").stdout)
        cls.wait(lambda: cls.hub("GET", "/livez")[0] == 200)
        cls.admin, cls.viewer = cls.sign_in("hub-password"), cls.sign_in("hub-viewer")
        cls.pin = cls.cli("fingerprint").stdout.strip().replace(":", "").lower()
        cls.token = cls.cli("token", "create", "hub", "page").stdout.strip()

    @classmethod
    def start(cls, name, **env):
        (cls.dir / name).mkdir()
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("SERVER_", "IDRAC_", "WEB_", "VIEW_", "DISCORD_"))}
        cls.procs.append(subprocess.Popen([sys.executable, str(ROOT / "app.py")], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          env={**clean, "BIND": "127.0.0.1", "CHECK_INTERVAL": "5", "DATA_DIR": str(cls.dir / name), **{k: str(v) for k, v in env.items()}}))

    @classmethod
    def stop(cls):
        for p in cls.procs:
            p.terminate()
        for p in cls.procs:
            try:
                p.wait(30)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        shutil.rmtree(cls.dir, ignore_errors=True)

    @staticmethod
    def wait(what, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            try:
                if what():
                    return
            except (OSError, ValueError, KeyError, http.client.HTTPException):
                pass
            time.sleep(0.3)
        raise AssertionError("it did not happen in time")

    @classmethod
    def cli(cls, *args, stdin=""):
        return subprocess.run([sys.executable, str(ROOT / "fanctl" / "cli.py"), *args], capture_output=True, text=True, timeout=90, input=stdin,
                              env={**os.environ, "CONTROL_SOCKET": cls.sock})

    @classmethod
    def hub(cls, method, path, body=None, cookie=None, port=None):
        c = http.client.HTTPConnection("127.0.0.1", port or cls.hub_port, timeout=20)
        c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})})
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data), dict(r.getheaders())
        except ValueError:
            return r.status, data, dict(r.getheaders())

    @classmethod
    def sign_in(cls, password):
        return cls.hub("POST", "/api/login", {"password": password})[2]["Set-Cookie"].split(";")[0]

    def test_1_nothing_is_sent_to_a_stranger(self):
        url = f"https://127.0.0.1:{self.agent_port}"
        st, seen, _ = self.hub("POST", "/api/systems/look", {"url": url}, self.admin)
        self.assertEqual((st, seen["pin"]), (200, self.pin))
        self.assertGreaterEqual(self.hub("POST", "/api/systems", {"url": url, "token": self.token, "pin": "00" * 32, "name": "Agent"}, self.admin)[0], 400)
        self.assertEqual(self.hub("POST", "/api/systems", {"url": url, "token": self.token, "pin": self.pin, "name": "Agent"}, self.viewer)[0], 403)
        self.assertEqual(self.hub("POST", "/api/systems", {"url": url, "token": self.token, "pin": self.pin, "name": "Agent"}, self.admin)[0], 201)

    def test_2_one_page_for_both(self):
        self.wait(lambda: [s["id"] for s in self.hub("GET", "/api/overview", cookie=self.admin)[1]["servers"]] == [SID])
        st, v, _ = self.hub("GET", f"/api/floor?server={SID}", cookie=self.viewer)
        self.assertEqual((st, v["mode"]), (200, "monitor"))
        ask = f"/api/floor/ask?server={SID}"
        self.assertEqual(self.hub("POST", ask, {"key": "boost", "points": 10, "minutes": 5}, self.viewer)[0], 403)
        st, v, _ = self.hub("POST", ask, {"key": "boost", "points": 10, "minutes": 5}, self.admin)
        self.assertEqual((st, v["runtime"]["boost"]["points"]), (200, 10))
        self.assertIn("In force", self.cli("status").stdout)   # the same on the machine itself
        self.assertEqual(self.hub("POST", ask, {"key": "boost", "points": 900}, self.admin)[0], 400)
        thermal = self.hub("GET", "/api/v1/thermal", cookie=self.admin)[1]
        self.assertEqual((thermal["schema"], [s["id"] for s in thermal["servers"]]), ("fan-control.thermal/v1", [SID]))
        self.assertNotIn(self.token, json.dumps(self.hub("GET", "/api/systems", cookie=self.admin)[1]))

    def test_2b_an_automation_through_the_page(self):
        """A control token of the page may pick a profile and ask for cooling on an agent, and no more. The page speaks to
        the agent with its own, stronger token, so what a control token may not do has to be refused here."""
        st, row, _ = self.hub("POST", "/api/tokens", {"name": "HA", "kind": "control"}, self.admin)
        self.assertEqual(st, 200)

        def as_token(method, path, body=None):
            c = http.client.HTTPConnection("127.0.0.1", self.hub_port, timeout=20)
            c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json", "Authorization": "Bearer " + row["token"]})
            r = c.getresponse()
            out = r.status, json.loads(r.read())
            c.close()
            return out
        st, v = as_token("POST", f"/api/floor/ask?server={SID}", {"key": "override", "profile": "night", "minutes": 5})
        self.assertEqual((st, v["runtime"]["override"]["profile"]), (200, "night"))
        self.assertIn('token "HA"', v["runtime"]["override"]["by"])
        self.wait(lambda: as_token("GET", "/api/overview")[1]["servers"][0]["runtime"]["override"]["profile"] == "night")
        self.assertIn({"id": "night", "name": "Night"}, as_token("GET", "/api/overview")[1]["servers"][0]["profiles"])
        self.assertEqual(as_token("POST", f"/api/floor/extend?server={SID}", {"key": "override", "minutes": 5})[0], 200)
        self.assertEqual(as_token("POST", f"/api/floor/cancel?server={SID}", {"keys": ["override"]})[1]["runtime"].get("override"), None)
        for path in ("mode", "config", "undo", "pins", "accept-baseline", "reset-ilo", "test"):
            with self.subTest(path=path):
                self.assertEqual(as_token("POST", f"/api/floor/{path}?server={SID}", {})[0], 401)
        st, v = as_token("POST", f"/api/settings?server={SID}", {"mode": "fixed", "failsafe_temp": 90})
        self.assertEqual((st, "failsafe_temp" in v["error"]), (403, True))
        self.hub("POST", "/api/tokens/revoke", {"id": row["id"]}, self.admin)

    def test_3_the_command(self):
        out = self.cli("target", "60", "--minutes", "30")
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        self.assertIn("Nothing is sent to the fans in this mode", out.stdout)
        self.assertEqual(self.cli("target", "500").returncode, 2)
        self.assertNotEqual(self.cli("reset-ilo").returncode, 0)          # nobody typed the words
        self.assertIn("not confirmed", self.cli("say", "full cooling for 5 minutes").stderr)
        self.assertEqual(self.cli("mode").stdout.strip(), "monitor")
        self.assertEqual(self.cli("cancel").returncode, 0)
        self.assertNotIn("In force", self.cli("status").stdout)
        self.assertEqual(os.stat(self.sock).st_mode & 0o007, 0)            # not for everyone on the machine

    def test_4_plain_http_goes_to_https(self):
        st, body, _ = self.hub("GET", "/livez", port=self.agent_port)      # the container's own liveness check
        self.assertEqual((st, body), (200, b"ok\n"))
        st, _, h = self.hub("GET", "/login", port=self.agent_port)
        self.assertEqual((st, h["Location"][:8]), (307, "https://"))

    def test_5_a_renewed_certificate(self):
        """Another certificate by the same authority is accepted; one by another authority is not."""
        crt = self.dir / "agent" / "tls" / "server.crt"
        rows = self.dir / "hub" / "agents.json"
        self.assertIn("BEGIN CERTIFICATE", json.loads(rows.read_text())[0]["ca"])
        code = ("import sys,json,ssl,http.client;from fanctl import tls,fleet;from pathlib import Path;d=Path(sys.argv[1]);tls.ensure(d,'one.example');a=(d/'server.crt').read_bytes();"
                "tls.ensure(d,'two.example');assert a!=(d/'server.crt').read_bytes();fleet.authority((d/'ca.crt').read_text())")
        folder = self.dir / "copy"
        shutil.copytree(crt.parent, folder)
        subprocess.run([sys.executable, "-c", code, str(folder)], cwd=ROOT, check=True, env={**os.environ, "DATA_DIR": str(self.dir)})
        self.assertEqual((folder / "ca.crt").read_bytes(), (crt.parent / "ca.crt").read_bytes())
        checked = subprocess.run(["openssl", "verify", "-CAfile", str(crt.parent / "ca.crt"), str(folder / "server.crt")], capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_6_an_agent_that_is_gone(self):
        self.procs[0].terminate()
        self.procs[0].wait(60)
        self.wait(lambda: self.hub("GET", "/api/overview", cookie=self.admin)[1]["agents"][0]["ok"] is False)
        self.assertGreaterEqual(self.hub("POST", f"/api/floor/ask?server={SID}", {"key": "full", "minutes": 5}, self.admin)[0], 500)
        self.assertEqual(self.hub("GET", "/livez")[0], 200)


if __name__ == "__main__":
    unittest.main()
