"""Dashboard passwords changed from the dashboard or the command line: kept as scrypt hashes in the data
folder, where they win over WEB_PASSWORD and VIEW_PASSWORD. Without the file those two count."""

import hashlib
import hmac
import secrets

from . import config
from .config import DATA_DIR, read_json, write_json

FILE = DATA_DIR / "passwords.json"
LEAST = 10


def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def _load():
    d = read_json(FILE, {}, "passwords.json")
    return d if isinstance(d, dict) else {}


def apply():
    """Called at the start: the hash stands in for the password everywhere something only asks whether there is one,
    and in the key sessions are signed with, so a change signs everyone out."""
    saved = _load()
    for role, name in (("admin", "WEB_PASSWORD"), ("viewer", "VIEW_PASSWORD")):
        if saved.get(role):
            setattr(config, name, "\0" + saved[role])


def role_of(given):
    given, saved = str(given), _load()
    for role, env in (("admin", config.WEB_PASSWORD), ("viewer", config.VIEW_PASSWORD)):
        if saved.get(role):
            salt, digest = saved[role].split(":")
            ok = hmac.compare_digest(_hash(given, bytes.fromhex(salt)).hex(), digest)
        else:
            ok = bool(env) and hmac.compare_digest(given.encode(), env.encode())
        if ok:
            return role
    return None


def change(role, password):
    password = str(password or "")
    if role not in ("admin", "viewer"):
        raise ValueError("choose the admin or the read-only password")
    saved = _load()
    if role == "viewer" and not password:
        saved["viewer"] = ""
    else:
        if not LEAST <= len(password) <= 200:
            raise ValueError(f"use at least {LEAST} characters")
        other = "viewer" if role == "admin" else "admin"
        if role_of(password) == other:
            raise ValueError("the two passwords must differ")
        salt = secrets.token_bytes(16)
        saved[role] = f"{salt.hex()}:{_hash(password, salt).hex()}"
    write_json(FILE, saved, private=True)
    if role == "viewer" and not password:
        config.VIEW_PASSWORD = ""
    apply()
