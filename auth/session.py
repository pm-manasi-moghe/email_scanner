"""
Simple session-based authentication for the dashboard.
Sessions are stored in-memory with an 8-hour TTL.
Passwords are hashed with PBKDF2-HMAC-SHA256 + per-user salt.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

SESSION_COOKIE = "outlook_scanner_session"
_SESSION_TTL_HOURS = 8

# token -> {username, role, expires}
_sessions: dict = {}


# ---------------------------------------------------------------------------
# Password helpers
# ---------------------------------------------------------------------------

def hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 100_000
    ).hex()


def generate_salt() -> str:
    return secrets.token_hex(16)


# ---------------------------------------------------------------------------
# Credential verification
# ---------------------------------------------------------------------------

def verify_credentials(username: str, password: str):
    """Return {username, role, reclassification_access} if valid, else None."""
    from database import db
    user = db.get_user(username)
    if not user:
        return None
    expected = hash_password(password, user["salt"])
    if not secrets.compare_digest(expected, user["password_hash"]):
        return None
    return {
        "username": user["username"],
        "role": user["role"],
        "reclassification_access": bool(user.get("reclassification_access", 0)),
    }


# ---------------------------------------------------------------------------
# Session management
# ---------------------------------------------------------------------------

def create_session(username: str, role: str, reclassification_access: bool = False) -> str:
    token = secrets.token_hex(32)
    _sessions[token] = {
        "username": username,
        "role": role,
        "reclassification_access": reclassification_access,
        "expires": datetime.now(timezone.utc) + timedelta(hours=_SESSION_TTL_HOURS),
    }
    return token


def get_session(token: str | None):
    if not token:
        return None
    session = _sessions.get(token)
    if not session:
        return None
    if datetime.now(timezone.utc) > session["expires"]:
        del _sessions[token]
        return None
    return session


def delete_session(token: str | None):
    if token:
        _sessions.pop(token, None)
