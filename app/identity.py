"""Single-User-Identitaet ohne Login.

Es gibt keine Registrierung und keine Session-Cookies: Die eine lokale
User-Identitaet (uid + Schluessel der verschluesselten SQLite-DB) wird
deterministisch aus dem Server-Secret abgeleitet (``single_user_identity``).
Der Schluessel wird per Argon2id mit festem Salt abgeleitet; ``legacy_key``
traegt die alte SHA-256-Ableitung fuer die Re-Verschluesselung bestehender
DBs (siehe db/database.py).
"""

from __future__ import annotations

import base64
import hashlib

from argon2.low_level import Type, hash_secret_raw

from .types import UserIdentity

SINGLE_USER_EMAIL = "local@leanchat"
SINGLE_USER_NAME = "Local"


def _derive_key(secret: str) -> str:
    """Argon2id mit festem Salt (deterministisch aus dem Secret abgeleitet)."""
    salt = hashlib.sha256(b"leanchat-single-user").digest()[:16]
    raw = hash_secret_raw(
        secret.encode("utf-8"), salt,
        time_cost=2, memory_cost=8192, parallelism=1, hash_len=32, type=Type.ID,
    )
    return base64.urlsafe_b64encode(raw).decode("ascii")


def legacy_key(secret: str) -> str:
    """Vorgaenger-Ableitung (unsalted SHA-256) - nur fuer die Migration bestehender DBs."""
    digest = hashlib.sha256(f"{secret}:{SINGLE_USER_EMAIL}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")


def single_user_identity(secret: str) -> UserIdentity:
    """Leitet die lokale User-Identitaet (uid + Schluessel der per-user DB)
    aus dem Server-Secret ab. Deterministisch und stateless: gleiches Secret
    => gleiche per-user DB. Wird einmalig beim App-Start berechnet und auf
    ``app.state.user`` gehalten (Argon2id ist teuer)."""
    uid = hashlib.sha256(SINGLE_USER_EMAIL.encode("utf-8")).hexdigest()[:16]
    return {
        "uid": uid,
        "email": SINGLE_USER_EMAIL,
        "username": SINGLE_USER_NAME,
        "key": _derive_key(secret),
        "legacy_key": legacy_key(secret),
    }
