"""HTTPS without a public certificate: a small certificate authority of this installation's own, made once
with openssl, and a certificate it signs for the names and addresses this machine answers to. Trusting
the authority on a phone or computer once (Fan Control serves it at /ca.crt) removes the warning for good."""

import hashlib
import ipaddress
import logging
import os
import socket
import ssl
import subprocess
import tempfile
import time
from pathlib import Path

log = logging.getLogger("fanctl.tls")
DAYS = 800  # browsers refuse longer ones
RENEW = 45 * 86400


def _openssl(*args):
    try:
        r = subprocess.run(["openssl", *map(str, args)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"openssl: {e}") from e
    if r.returncode:
        raise RuntimeError("openssl: " + (r.stderr.strip().splitlines() or ["failed"])[-1][:200])
    return r.stdout


def names(extra=""):
    """What the certificate must be valid for."""
    out = [n.strip() for n in extra.split(",") if n.strip()]
    if out and os.path.exists("/.dockerenv"):  # the container's own name and address are nobody's way in, and change
        return list(dict.fromkeys([*out, "localhost", "127.0.0.1"]))
    host = socket.gethostname()
    out += [host, host.split(".")[0] + ".local", "localhost", "127.0.0.1"]
    try:  # the address used towards the network; nothing is sent
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            out.append(s.getsockname()[0])
    except OSError:
        pass
    return list(dict.fromkeys(out))


def _san(name):
    try:
        ipaddress.ip_address(name)
        return f"IP:{name}"
    except ValueError:
        return f"DNS:{name}"


def fingerprint(cert):
    """SHA-256 of a PEM file's first certificate, as another dashboard sees it."""
    pem = Path(cert).read_text(encoding="ascii", errors="replace")
    end = "-----END CERTIFICATE-----"
    der = ssl.PEM_cert_to_DER_cert(pem[pem.index("-----BEGIN CERTIFICATE-----"):pem.index(end) + len(end)])
    return hashlib.sha256(der).hexdigest()


def ensure(folder, extra=""):
    """(certificate, key, authority) files, made or renewed when needed."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    ca, ca_key, crt, key = (folder / n for n in ("ca.crt", "ca.key", "server.crt", "server.key"))
    want = sorted(_san(n) for n in names(extra))
    listed = folder / "names"
    umask = os.umask(0o077)
    try:
        if not (ca.exists() and ca_key.exists()):
            with tempfile.TemporaryDirectory(dir=folder) as d:
                # a whole configuration: with -addext some versions of openssl repeat their own defaults, and iOS refuses that
                conf = Path(d) / "conf"
                conf.write_text(f"[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=v3\n[dn]\nCN=Fan Control on {socket.gethostname()[:40]}\n"
                                "[v3]\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\nbasicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n")
                _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-sha256", "-config", conf,
                         "-keyout", Path(d) / "key", "-out", Path(d) / "crt", "-days", 3650)
                os.replace(Path(d) / "key", ca_key)
                os.replace(Path(d) / "crt", ca)
        fresh = crt.exists() and time.time() - crt.stat().st_mtime < DAYS * 86400 - RENEW
        # an address that went away (a container's changes at every start) is no reason for a new certificate
        if not fresh or not set(want) <= set(listed.read_text().split() if listed.exists() else []):
            with tempfile.TemporaryDirectory(dir=folder) as d:
                csr, ext = Path(d) / "csr", Path(d) / "ext"
                ext.write_text(f"basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\nsubjectAltName={','.join(want)}\n")
                _openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", Path(d) / "key", "-out", csr, "-subj", "/CN=Fan Control")
                _openssl("x509", "-req", "-in", csr, "-CA", ca, "-CAkey", ca_key, "-CAcreateserial", "-days", DAYS, "-extfile", ext, "-out", Path(d) / "crt")
                os.replace(Path(d) / "key", key)
                os.replace(Path(d) / "crt", crt)
            listed.write_text("\n".join(want))
            log.info("new HTTPS certificate for %s", ", ".join(want))
    finally:
        os.umask(umask)
    return crt, key, ca
