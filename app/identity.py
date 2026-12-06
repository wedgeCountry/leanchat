"""Single-user identity without login.

There is no registration and no session cookies: the one local user identity
(uid + key of the encrypted SQLite DB) is derived deterministically from the
server secret (``single_user_identity``). The key is derived via Argon2id with
a fixed salt; ``legacy_key`` carries the old SHA-256 derivation for re-encrypting
existing DBs (see db/database.py).
"""

from __future__ import annotations

import base64
import hashlib

from argon2.low_level import Type, hash_secret_raw

from .types import UserIdentity

SINGLE_USER_EMAIL = "local@leanchat"
SINGLE_USER_NAME = "Local"


def _derive_key(secret: str) -> str:
    """Argon2id with fixed salt (derived deterministically from the secret)."""
    salt = hashlib.sha256(b"leanchat-single-user").digest()[:16]
    raw = hash_secret_raw(
        secret.encode("utf-8"), salt,
        time_cost=2, memory_cost=8192, parallelism=1, hash_len=32, type=Type.ID,
    )
    return base64.urlsafe_b64encode(raw).decode("ascii")


def legacy_key(secret: str) -> str:
    """Predecessor derivation (unsalted SHA-256) - only for migrating existing DBs."""
    digest = hashlib.sha256(f"{secret}:{SINGLE_USER_EMAIL}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")


def single_user_identity(secret: str) -> UserIdentity:
    """Derives the local user identity (uid + key of the per-user DB) from the
    server secret. Deterministic and stateless: same secret => same per-user DB.
    Computed once at app start and kept on ``app.state.user`` (Argon2id is expensive)."""
    uid = hashlib.sha256(SINGLE_USER_EMAIL.encode("utf-8")).hexdigest()[:16]
    return {
        "uid": uid,
        "email": SINGLE_USER_EMAIL,
        "username": SINGLE_USER_NAME,
        "key": _derive_key(secret),
        "legacy_key": legacy_key(secret),
    }
