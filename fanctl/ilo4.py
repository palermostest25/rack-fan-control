"""HPE iLO 4 with the community fan patch, driven by its fan *minimums* only.

Everything that can reach the fans of such a server is in this file, and only one function sends a
command that changes something: `Channel.write_min`, reached through `WriteGate`. What it can send is
`fan p <index> min <raw>` and nothing else: there is no code here for maximums, locks, fixed speeds,
sensors or thresholds, so the iLO's own control always stays free to turn the fans faster.

Two facts about the patch shape the rest:
  - the overrides are runtime state: an iLO reset or a power cut clears them;
  - many builds show the output of `fan ...` only to the first SSH session after the iLO starts. Later
    sessions still run the commands, but see a blank. So one session is kept open for as long as it
    lasts, a blank answer is never taken for success, and a write can also be confirmed by the duty
    the fans report over an independent path (IPMI or Redfish)."""

import base64
import hashlib
import math
import os
import pty
import re
import select
import signal
import subprocess
import tempfile
import termios
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import DATA_DIR
from .drivers import DRIVERS, DriverError, RedfishDriver, bare_host

RAW_MAX = 255
ASKPASS = Path(__file__).parent.parent / "scripts" / "askpass.sh"
# exactly one algorithm of each kind, for this connection only: iLO 4 drops a client that offers a long list
ALGORITHMS = {"KexAlgorithms": "diffie-hellman-group14-sha1", "HostKeyAlgorithms": "ssh-rsa",
              "PubkeyAcceptedAlgorithms": "ssh-rsa", "Ciphers": "aes256-ctr", "MACs": "hmac-sha2-256"}
READS = ("fan info", "fan info p", "show -a /system1/fan1", "version", "fanctl-probe")
WRITE = re.compile(r"fan p (\d{1,2}) min (\d{1,3})")
PROMPT = re.compile(r"(?:</[^>\r\n]*>)?hpiLO->\s*\Z")


class TrustError(DriverError):
    """The other end is not who it was, or refused who we are: never worked around by another path."""


class Unverified(DriverError):
    """A command was sent and its result is unknown."""


class LayoutError(DriverError):
    """The PWM table is not one this program understands: no channel may be guessed."""


def raw_of(pct):
    """Percent to the 0-255 scale of the PWM registers, rounded up: 30 % is 77, 100 % is 255."""
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct) or not 0 <= pct <= 100:
        raise ValueError("a fan floor is a number from 0 to 100 %")
    return min(RAW_MAX, math.ceil(round(pct * RAW_MAX / 100, 6)))


def pct_of(raw):
    return round(raw * 100 / RAW_MAX, 1)


# ---------------------------------------------------------------- what the iLO's shell answers

def clean(text):
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text).replace("\r", "")
    return re.sub(r"[^\n\t\x20-\x7e]", "", text)


def cli_error(text):
    """The error an iLO command reports. SSH exits zero whatever happened, so the text is what counts."""
    m = re.search(r"error_tag\s*=\s*([^\n]+)", text)
    if m and m.group(1).strip().upper() not in ("", "COMMAND COMPLETED"):
        return m.group(1).strip()
    m = re.search(r"COMMAND NOT RECOGNIZED|COMMAND PROCESSING FAILED|INVALID COMMAND|UNKNOWN COMMAND|INSUFFICIENT PRIVILEGE",
                  text, re.I)
    if m:
        return m.group(0).upper()
    m = re.search(r"^\s*status\s*=\s*(\d+)", text, re.M)
    return f"status {m.group(1)}" if m and int(m.group(1)) != 0 else None


def parse_channels(text):
    """The "PWMs" table of `fan info`: {index: {pwm, min, max, lock, ...}}. An empty dict means the iLO
    showed nothing; a table that is not fully understood raises, since a wrong channel map is worse
    than none. Columns are found by their header, not their place."""
    lines = clean(text).split("\n")
    try:
        at = next(i for i, ln in enumerate(lines) if re.match(r"\s*PWMs:\s*$", ln))
    except StopIteration:
        return {}
    heads = next((ln.split() for ln in lines[at + 1:at + 3] if re.match(r"\s*No\.?\s", ln)), None)
    if not heads:
        raise LayoutError("the PWM table has no header row")
    names = [h.strip(".").lower() for h in heads]
    if not {"no", "pwm", "min", "max", "lock"} <= set(names[:9]) or len(set(names[:7])) != 7:
        raise LayoutError("the PWM table has columns this version does not know: " + " ".join(heads)[:80])
    out = {}
    for ln in lines[at + 1:]:
        if re.match(r"\s*No\.?\s", ln):
            continue
        cells = ln.split()
        if not cells or not cells[0].isdigit():
            if out:
                break  # the end of the table; "Global PWMs" below it are not fans
            continue
        width = names.index("lock") + 1
        if len(cells) < width or not all(re.fullmatch(r"-?\d+", c) for c in cells[:width]):
            raise LayoutError(f"unreadable PWM row: {ln.strip()[:80]}")
        row = {n: int(c) for n, c in zip(names[:width], cells, strict=False)}
        i = row.pop("no")
        if i in out:
            raise LayoutError(f"PWM {i} is listed twice")
        if not (0 <= row["min"] <= RAW_MAX and 0 <= row["max"] <= RAW_MAX and 0 <= row["pwm"] <= RAW_MAX):
            raise LayoutError(f"PWM {i} has values outside 0 to 255")
        out[i] = row
    if out and sorted(out) != list(range(len(out))):
        raise LayoutError(f"PWM indexes are not 0 to {len(out) - 1}: {sorted(out)}")
    return out


def parse_duty(text):
    """`show -a /system1/fan1` prints every fan target in turn: [percent, ...] in fan order."""
    return [int(v) for v in re.findall(r"DesiredSpeed\s*=\s*(\d{1,3})\s*percent", clean(text))]


# ---------------------------------------------------------------- the SSH session

def fingerprint(line):
    """The SHA256 fingerprint, as ssh shows it, of a known_hosts line."""
    key = base64.b64decode(line.split()[2])
    return "SHA256:" + base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip("=")


def host_key(host, timeout=20):
    """(fingerprint, known_hosts line) the iLO shows now. No user name's password is sent: the
    connection ends before signing in. Nothing is trusted by asking."""
    # in a container only the data folder can be written to
    with tempfile.TemporaryDirectory(dir=DATA_DIR if os.access(DATA_DIR, os.W_OK) else None) as d:
        known = os.path.join(d, "known")
        cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "PreferredAuthentications=none", "-o", "StrictHostKeyChecking=accept-new",
               "-o", "HashKnownHosts=no", *base_options(known), "-l", "probe", bare_host(host), "exit"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            raise DriverError("SSH: the iLO did not answer in time") from e
        except OSError as e:
            raise DriverError(f"SSH: {e.strerror or e}") from e
        try:
            line = Path(known).read_text().strip().splitlines()[0]
            return fingerprint(line), line
        except (OSError, IndexError, ValueError) as e:
            raise DriverError("SSH: no host key: " + (r.stderr.strip().splitlines() or ["no answer"])[-1][:160]) from e


def base_options(known_hosts):
    opts = ["-F", "/dev/null", "-o", f"UserKnownHostsFile={known_hosts}", "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=10", "-o", "UpdateHostKeys=no", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes"]
    for k, v in ALGORITHMS.items():
        opts += ["-o", f"{k}={v}"]
    return opts


class Session:
    """One interactive SSH session. Reads are limited to READS; the one write goes through `write`."""
    PACE = 0.6        # s between commands: the shell drops one that follows too fast
    LOGIN = 30
    ANSWER = 15

    def __init__(self, host, username, password, known_hosts, key_file=None):
        self.host, self.username, self.password = host, username, password
        self.known_hosts, self.key_file = str(known_hosts), key_file
        self.pid = self.fd = None
        self.last = 0.0

    def open(self):
        opts = [*base_options(self.known_hosts), "-o", "StrictHostKeyChecking=yes", "-o", "NumberOfPasswordPrompts=1",
                "-o", "ServerAliveInterval=0"]
        if self.key_file:
            opts += ["-o", "IdentitiesOnly=yes", "-i", str(self.key_file), "-o", "PreferredAuthentications=publickey"]
        else:
            opts += ["-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password,keyboard-interactive"]
        argv = ["ssh", "-tt", *opts, "-l", self.username, bare_host(self.host)]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TERM": "dumb", "LC_ALL": "C"}
        if not self.key_file:
            env.update(SSH_ASKPASS=str(ASKPASS), SSH_ASKPASS_REQUIRE="force", DISPLAY="none", FANCTL_ASKPASS=self.password)
        master, slave = pty.openpty()
        try:
            attrs = termios.tcgetattr(slave)
            attrs[3] &= ~termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
            # a session of its own, so its terminal is not ours and a signal to the service is not one to ssh
            proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True,
                                    close_fds=True)
        except OSError as e:
            os.close(master)
            raise DriverError(f"SSH: {e.strerror or e}") from e
        finally:
            os.close(slave)
        self.proc, self.pid, self.fd = proc, proc.pid, master
        try:
            text = self.until_prompt(self.LOGIN)
        except DriverError:
            self.close()
            raise
        self.last = time.monotonic()
        return text

    def until_prompt(self, timeout):
        end, buf = time.monotonic() + timeout, b""
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise Unverified("SSH: no answer from the iLO in time")
            ready, _, _ = select.select([self.fd], [], [], min(left, 0.5))
            if ready:
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    raise self.ended(buf)
                buf = (buf + chunk)[-200_000:]
                if PROMPT.search(clean(buf.decode("latin-1"))[-200:]):
                    return clean(buf.decode("latin-1"))
            elif self.proc.poll() is not None:
                raise self.ended(buf)

    def ended(self, buf):
        text = clean(buf.decode("latin-1")).strip()
        last = " ".join(text.split("\n")[-2:])[:200]
        if "HOST IDENTIFICATION HAS CHANGED" in text or "Host key verification failed" in text:
            return TrustError("SSH: the iLO's host key is not the one that was accepted")
        if "Permission denied" in text:
            return TrustError("SSH: the iLO refused the user name or password")
        return Unverified("SSH: the connection ended" + (f" ({last})" if last else ""))

    def _send(self, command):
        if self.fd is None:
            raise DriverError("SSH: not connected")
        wait = self.PACE - (time.monotonic() - self.last)
        if wait > 0:
            time.sleep(wait)
        while select.select([self.fd], [], [], 0)[0]:  # what is left of an earlier answer is not this one's
            if not os.read(self.fd, 65536):
                raise self.ended(b"")
        try:
            os.write(self.fd, command.encode("ascii") + b"\r")
            return self.until_prompt(self.ANSWER)
        except OSError as e:
            raise Unverified(f"SSH: {e.strerror or e}") from e
        finally:
            self.last = time.monotonic()

    def read(self, command):
        if command not in READS:
            raise DriverError("not a command this program may send")
        out = self._send(command)
        return out.replace(command, "", 1)

    def write(self, index, raw):
        command = f"fan p {int(index)} min {int(raw)}"
        m = WRITE.fullmatch(command)
        if not m or int(m.group(2)) > RAW_MAX:
            raise DriverError("not a command this program may send")
        error = cli_error(self._send(command))
        if error:
            raise DriverError(f"the iLO refused `{command}`: {error}")

    def close(self):
        if self.fd is None:
            return
        try:
            os.write(self.fd, b"exit\r")
        except OSError:
            pass
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        os.close(self.fd)
        self.fd = None


# ---------------------------------------------------------------- transports

class Transport:
    """One way to reach the fan registers of one chassis."""
    name = ""
    label = ""

    def connect(self):
        """Ready to take commands, or raises. TrustError stops every transport."""

    def patched(self):
        """True when the BMC has the fan command, False when it does not."""

    def channels(self):
        """{index: row}, or {} when this session shows no output."""

    def write_min(self, index, raw):
        """Send one minimum. Raises Unverified when it may or may not have arrived."""

    def close(self):
        pass


class DirectTransport(Transport):
    """In-band, without the network. iLO 4 has no documented host interface that carries the patched fan
    command: its host channel (CHIF) serves Redfish only, and local IPMI only reads sensors. So this
    says so, and never tries raw commands to find out."""
    name, label = "direct", "Direct (inside the host)"

    def connect(self):
        raise DriverError("this iLO 4 has no documented host interface that carries the fan command")


class SSHTransport(Transport):
    name, label = "lan", "iLO SSH over the LAN"

    def __init__(self, host, username, password, known_hosts, key_file=None, session=Session):
        self.make = lambda: session(host, username, password, known_hosts, key_file)
        self.session = None

    def connect(self):
        if self.session is None:
            s = self.make()
            s.open()
            self.session = s

    def _use(self, fn):
        if self.session is None:
            raise DriverError("SSH: not connected")
        try:
            return fn(self.session)
        except (Unverified, TrustError, OSError):
            self.close()
            raise

    def patched(self):
        # a made-up command must be refused and `fan info p` must not be: that is the patch
        if not cli_error(self._use(lambda s: s.read("fanctl-probe"))):
            raise DriverError("the iLO's shell did not refuse a made-up command: its answers cannot be told apart")
        return cli_error(self._use(lambda s: s.read("fan info p"))) is None

    def channels(self):
        out = self._use(lambda s: s.read("fan info p"))
        error = cli_error(out)
        if error:
            raise DriverError(f"the iLO refused `fan info p`: {error}")
        rows = parse_channels(out)
        if not rows:
            rows = parse_channels(self._use(lambda s: s.read("fan info")))
        return rows

    def write_min(self, index, raw):
        self._use(lambda s: s.write(index, raw))

    def close(self):
        s, self.session = self.session, None
        if s:
            s.close()


class WriteGate:
    """The only way to a fan register. `permit()` is asked before every single write and returns why it
    may not happen, or None; `lowest` is the verified native minimum of each channel, which no request
    may go under. One lock: one write at a time for this BMC, whoever asks."""

    def __init__(self, permit):
        self.permit = permit
        self.lock = threading.RLock()
        self.lowest = {}
        self.count = 0

    def write(self, transport, index, raw):
        with self.lock:
            why = self.permit()
            if why:
                raise DriverError(f"no fan command sent: {why}")
            if index not in self.lowest:
                raise DriverError(f"no fan command sent: PWM {index} is not a channel of this server")
            if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= RAW_MAX:
                raise DriverError("no fan command sent: the value is not from 0 to 255")
            if raw < self.lowest[index]:
                raise DriverError(f"no fan command sent: {raw} is under the native minimum {self.lowest[index]} of PWM {index}")
            self.count += 1
            transport.write_min(index, raw)


# ---------------------------------------------------------------- the driver: readings and identity

RESET = re.compile(r"power restored to ilo|ilo (?:was )?reset|management processor.*reset|firmware (?:upgrade|update|reset)|"
                   r"ilo 4? ?firmware|ilo.*restart|diagnostic mode reset|user initiated.*reset", re.I)


class ILO4FloorDriver(RedfishDriver):
    kind = "ilo4-floor"
    label = "HPE iLO 4 unlocked: minimum fan speed"
    vendor = "HPE"
    description = ("ProLiant Gen8 / Gen9 with the community-patched iLO 4. Raises the fans' minimum over SSH; the iLO "
                   "keeps control and can always go faster. Recommended for unlocked iLO 4.")
    control = True
    experimental = True
    monitor_reason = ""
    semantics = "minimum_floor"
    timeout = 15

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.token = self.token_at = None  # one Redfish session, so a reading is not a sign-in in the iLO's log
        self.session_lock = threading.Lock()

    def sign_in(self):
        return {"X-Auth-Token": self.token} if self.token else {}

    def _get(self, path, method="GET", body=None):
        with self.session_lock:
            for attempt in (0, 1):
                if self.token is None:
                    super()._get("/redfish/v1/Sessions/", "POST", {"UserName": self.username, "Password": self.password})
                    self.token = self.answer_headers.get("X-Auth-Token")
                    self.token_at = urlsplit(self.answer_headers.get("Location") or "").path
                    if not self.token:
                        raise DriverError("Redfish: the iLO gave no session")
                try:
                    return super()._get(path, method, body)
                except DriverError as e:
                    if attempt or "HTTP 401" not in str(e):
                        raise
                    self.token = None  # expired, or the iLO restarted: sign in again, once
        return None

    def sign_out(self):
        if self.token and self.token_at:
            try:
                self._get(self.token_at, "DELETE")
            except DriverError:
                pass
        self.token = None

    # nothing in the code for other drivers may move these fans: every such path ends here
    def set_auto(self):
        raise DriverError("this server is driven by minimums only; there is no automatic-mode command to send")

    def set_speed(self, pct):
        raise DriverError("this server is driven by minimums only; a fixed speed is never sent")

    def retake(self, pct):
        self.set_speed(pct)

    def security(self):
        """What the iLO says about itself: identity, firmware and the security override switch."""
        root = self.get("/redfish/v1/")
        manager = self.get(self.get("/redfish/v1/Managers/")["Members"][0]["@odata.id"])
        if self.paths is None:
            self.discover()
        system = self.get(self.paths["system"])
        self.model = system.get("Model") or self.model
        return {"override": security_override(root), "firmware": manager.get("FirmwareVersion") or "",
                "model": system.get("Model"), "uuid": str(system.get("UUID") or "").lower(),
                "serial": str(system.get("SerialNumber") or "").strip(),
                "cpu_model": ((system.get("ProcessorSummary") or {}).get("Model") or "").strip()}

    PAGE = 30

    def boots(self, since=0, pages=40):
        """The iLO's own event log, read backwards from its end to the iLO's last start or to record
        `since`, whichever comes first (see boot_of). The log is small and a client that signs in every
        minute pushes the start out of it within hours, so the caller keeps what it learnt."""
        path = "/redfish/v1/Managers/1/LogServices/IEL/Entries/"
        first = self.get(path)
        total = int(first.get("Total") or first.get("Members@odata.count") or 0)
        last = max(1, math.ceil(total / self.PAGE))
        rows = []
        for page in range(last, max(0, last - pages), -1):
            try:
                answer = first if page == 1 else self.get(f"{path}?page={page}")
            except DriverError as e:
                if page == last and "HTTP 40" in str(e):
                    continue  # the total counts records the last page does not always have yet
                raise
            rows += answer.get("Items") or [m for m in answer.get("Members") or [] if "Message" in m]
            found = boot_of(rows, since)
            if found["epoch"] or found["complete"]:
                return found
        return boot_of(rows, since)


def security_override(root):
    """Oem.Hp(e).Sessions.SecurityOverride of the service root: True, False, or None when not said."""
    for vendor in (root.get("Oem") or {}).values():
        sessions = vendor.get("Sessions") if isinstance(vendor, dict) else None
        if isinstance(sessions, dict):
            for key in ("SecurityOverride", "SecurityOverrideEnabled"):
                if isinstance(sessions.get(key), bool):
                    return sessions[key]
    return None


def boot_of(rows, since=0):
    """What a stretch of the iLO's event log tells: {"epoch": the iLO's last start in it, or None, "logins":
    the SSH sign-ins after that, "newest": its last record, "complete": it reaches back to record `since`}.
    Records are ordered by their number: the clock of an iLO that just started reads 1970."""
    def number(r):
        m = re.search(r"\d+", str(r.get("RecordId") or r.get("Id") or ""))
        return int(m.group()) if m else 0
    rows = {number(r): r for r in rows if isinstance(r, dict)}
    out = {"epoch": None, "at": None, "event": None, "logins": [], "newest": max(rows, default=0),
           "complete": bool(since and rows and min(rows) <= since + 1)}
    for n in sorted(rows, reverse=True):
        if since and n <= since:
            break
        text, at = str(rows[n].get("Message") or ""), rows[n].get("Created")
        if RESET.search(text):
            out.update(epoch=n, at=at, event=text)
            break
        m = re.match(r"SSH login:?\s*(.*?)\s*-\s*([0-9a-fA-F.:]+)", text)
        if m:
            out["logins"].append({"n": n, "t": at, "user": m.group(1), "from": m.group(2)})
    out["logins"].reverse()
    return out


# in the list of server types, right before the legacy one for the same firmware
_later = {k: DRIVERS.pop(k) for k in list(DRIVERS)[list(DRIVERS).index("ilo4-unlocked"):]}
DRIVERS.update({ILO4FloorDriver.kind: ILO4FloorDriver, **_later})
