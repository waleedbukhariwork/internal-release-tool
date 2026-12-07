"""Local accounts and sessions for the dashboard.

- Passwords: scrypt (stdlib), per-user random salt, constant-time comparison.
- Sessions: random 256-bit tokens. Only their SHA-256 hash is stored, so a leaked
  state DB does not leak usable sessions. Absolute expiry (8h).
- Login: same error and similar timing for "no such user" and "wrong password"
  (no user enumeration), plus a simple lockout after repeated failures.
- Identity only. WHAT a user may do is decided by policy.yaml (shipctl.policy).

Production: replace with SSO/OIDC behind the same `authenticate`/`session_user` interface.
"""
import base64
import hashlib
import hmac
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from . import state

SESSION_TTL = timedelta(hours=8)
MIN_PASSWORD_LEN = 12
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
MAX_FAILURES, LOCKOUT_SECONDS = 5, 300
_N, _R, _P = 2**14, 8, 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    disabled      INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    username    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);
"""

_failures: dict[str, list[float]] = {}   # username -> recent failure times (per process)


class AuthError(Exception):
    pass


def ensure_schema(conn) -> None:
    conn.executescript(SCHEMA)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=64)
    b64 = lambda b: base64.b64encode(b).decode()
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, dk = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt),
                             n=int(n), r=int(r), p=int(p), dklen=64)
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))   # equalizes timing for unknown users


def add_user(conn, username: str, password: str) -> None:
    if not USERNAME_RE.fullmatch(username):
        raise AuthError("username: 1-32 chars, lowercase letters, digits, - or _")
    if len(password) < MIN_PASSWORD_LEN:
        raise AuthError(f"password must be at least {MIN_PASSWORD_LEN} characters")
    ensure_schema(conn)
    conn.execute(
        "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?) "
        "ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash, disabled=0",
        (username, hash_password(password), state.now()))
    conn.execute("DELETE FROM sessions WHERE username=?", (username,))  # password change = sign out
    conn.commit()


def disable_user(conn, username: str) -> None:
    ensure_schema(conn)
    conn.execute("UPDATE users SET disabled=1 WHERE username=?", (username,))
    conn.execute("DELETE FROM sessions WHERE username=?", (username,))
    conn.commit()


def _locked(username: str) -> bool:
    now = time.monotonic()
    recent = [t for t in _failures.get(username, []) if now - t < LOCKOUT_SECONDS]
    _failures[username] = recent
    return len(recent) >= MAX_FAILURES


def authenticate(conn, username: str, password: str) -> dict:
    """Return a new session {token, username, expires_at} or raise AuthError."""
    ensure_schema(conn)
    if _locked(username):
        raise AuthError("too many failed attempts; try again in a few minutes")
    row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    ok = verify_password(password, row["password_hash"] if row else _DUMMY_HASH)
    if not row or not ok or row["disabled"]:
        _failures.setdefault(username, []).append(time.monotonic())
        raise AuthError("invalid username or password")
    _failures.pop(username, None)
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + SESSION_TTL
    conn.execute("INSERT INTO sessions (token_hash, username, created_at, expires_at) "
                 "VALUES (?, ?, ?, ?)",
                 (_hash_token(token), username, state.now(), expires.isoformat(timespec="seconds")))
    conn.commit()
    return {"token": token, "username": username, "expires_at": expires.isoformat(timespec="seconds")}


def session_user(conn, token: str | None) -> str | None:
    """Username for a valid, unexpired session token, else None."""
    if not token:
        return None
    ensure_schema(conn)
    row = conn.execute(
        "SELECT s.username, s.expires_at, u.disabled FROM sessions s "
        "JOIN users u ON u.username = s.username WHERE s.token_hash=?",
        (_hash_token(token),)).fetchone()
    if not row or row["disabled"] or row["expires_at"] < state.now():
        return None
    return row["username"]


def logout(conn, token: str) -> None:
    ensure_schema(conn)
    conn.execute("DELETE FROM sessions WHERE token_hash=?", (_hash_token(token),))
    conn.commit()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
