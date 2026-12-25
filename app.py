"""Fan Control: run the dashboard and one control loop per server.

The code lives in the fanctl package: drivers (how each kind of BMC is read and driven),
control (decisions), server (the control loop and the registry), alerts (Discord) and web (HTTP).
"""

import logging
import os
import signal
import sys
import threading
import time

from fanctl import alerts, config, fleet, listen, logs, passwords, tls, updates, web
from fanctl.alerts import DISCORD_WEBHOOK, WEBHOOK_RE, reporter
from fanctl.server import SERVERS, load_registry, release_all, stalled


log = logging.getLogger("fanctl")


def data_dir_writable():
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe = config.DATA_DIR / ".write-test"
        probe.write_text("")
        probe.unlink()
        return True
    except OSError:
        return False


def shutdown(*_):
    """docker stop: every fan back to its BMC, all servers at once, well inside the grace period
    (stop_grace_period: 60s in the compose file; Docker's default is 10 s)."""
    for s in list(SERVERS.values()):
        s.log("Stopping: handing fans back to automatic control" if not hasattr(s, "cfg_floor") else "Stopping")
    failed = release_all(SERVERS.values(), deadline=40)
    if failed:
        log.error("could not hand the fans back for %s", ", ".join(failed))
    for s in list(SERVERS.values()):
        s.save_history()
    os._exit(0)


def watchdog():
    """A control loop that stops turning leaves the fans wherever it last set them, with nobody
    watching the temperature. Hand every fan back to its BMC and exit: Docker's restart policy
    starts a fresh process."""
    while True:
        time.sleep(30)
        stuck = stalled(SERVERS.values())
        if stuck:
            log.error("control loop stalled for %s; handing fans back and restarting", ", ".join(stuck))
            release_all(SERVERS.values(), deadline=20)  # a stuck loop's lock is not waited on for long
            os._exit(1)


def main():
    logs.setup()
    if not data_dir_writable():
        sys.exit(f"ERROR: cannot write to {config.DATA_DIR.resolve()}. The container runs as uid 1000; "
                 "fix the volume's owner with: chown -R 1000:1000 <host folder>")
    passwords.apply()
    load_registry()
    web.KEY = web.session_key() if config.WEB_PASSWORD else b""
    if DISCORD_WEBHOOK and not WEBHOOK_RE.fullmatch(DISCORD_WEBHOOK):
        log.warning("DISCORD_WEBHOOK_URL is not a Discord webhook URL; it is ignored")
    if not config.WEB_PASSWORD:
        log.warning("WEB_PASSWORD is not set; the dashboard is open to anyone who can reach it")
    elif config.WEB_PASSWORD == "change-me":  # noqa: S105 (the example file's placeholder, not a secret)
        log.error("WEB_PASSWORD is still the example's change-me: anyone who read the README can sign in as admin")
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    for srv in list(SERVERS.values()):
        srv.start()
    threading.Thread(target=reporter, args=(SERVERS,), daemon=True, name="reporter").start()
    threading.Thread(target=watchdog, daemon=True, name="watchdog").start()
    threading.Thread(target=updates.loop, daemon=True, name="updates").start()
    threading.Thread(target=alerts.retry_loop, daemon=True, name="alerts-retry").start()
    fleet.load()
    log.info("Fan Control %s for %d server(s), %d other system(s)", config.VERSION, len(SERVERS), len(fleet.AGENTS))
    if config.SOCKET:
        listen.serve_local(config.SOCKET, web.Handler)
    listen.serve(config.BIND, config.PORT, web.Handler, https())


def https():
    """The TLS setup, or None for plain HTTP. One that was asked for and does not work stops the web page, never the
    fans: it is tried again until it does."""
    while config.TLS_CERT or config.TLS == "auto":
        try:
            cert, key = config.TLS_CERT, config.TLS_KEY
            if not cert:
                cert, key, web.CA_FILE = tls.ensure(config.DATA_DIR / "tls", config.TLS_NAMES)
            web.CERT_PIN = tls.fingerprint(cert)
            return listen.tls_context(cert, key)
        except (OSError, RuntimeError, ValueError) as e:
            log.error("HTTPS cannot start (%s); the fans are looked after all the same, trying again", e)
            time.sleep(30)
    return None


if __name__ == "__main__":
    main()
