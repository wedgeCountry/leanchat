"""The only place with access to the SQLite databases.

The encrypted single-user database (``<data_dir>/users/<uid>.db.enc``):
sessions, messages, ``user_settings``, ``session_settings`` and ``llm_models``
(schema: ``schema.sql``), encrypted with a key derived from the server secret
(``app/identity.py:single_user_identity``) - there is no local user table and
no login credentials.

To access a per-user DB, the respective file is decrypted, loaded into an
in-memory database and persisted encrypted again after writing.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
import weakref
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..types import AttachmentRow, LlmModelRow, MessageRow, SessionRow, UserIdentity
from . import crypto

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
_SCHEMA_SQL = SCHEMA_PATH.read_text(encoding="utf-8")


class _UserLock:
    """Weakref-capable wrapper (RLock itself is not)."""

    def __init__(self) -> None:
        self.lock = threading.RLock()


def now_ms() -> int:
    return int(time.time() * 1000)


def _new_uid() -> str:
    return secrets.token_hex(8)


def _row_to_message(row: sqlite3.Row) -> MessageRow:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "role": row["role"],
        "type": row["type"],
        "text": row["text"],
        "in_context": bool(row["in_context"]),
        "attachments": json.loads(row["attachments"] or "[]"),
        # created_at is ms since epoch (per message; each stream block carries its completion timestamp)
        "ts": row["created_at"],
    }


def _row_to_session(row: sqlite3.Row) -> SessionRow:
    return {"id": row["id"], "name": row["name"], "ts": row["ts"], "generating": bool(row["generating"])}


def _row_to_llm_model(row: sqlite3.Row) -> LlmModelRow:
    return {
        "id": row["id"],
        "provider": row["provider"],
        "host": row["host"],
        "port": row["port"],
        "base": row["base"],
        "api_key": row["api_key"],
        "model": row["model"],
    }


class Database:
    """The encrypted single-user database.

    The user identity (uid + DB key) is derived from the server secret
    abgeleitet (app/identity.py).
    """

    def __init__(
        self,
        data_dir: Path,
        users_dir: Path | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.users_dir = Path(users_dir) if users_dir else self.data_dir / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self._locks_guard = threading.Lock()
        self._locks: weakref.WeakValueDictionary[str, _UserLock] = weakref.WeakValueDictionary()

    def _lock_for(self, user: UserIdentity) -> _UserLock:
        """Lock at DB-file level (concurrent accesses do not block each other)."""
        key = str(self._db_path(user))
        with self._locks_guard:
            entry = self._locks.get(key)
            if entry is None:
                entry = _UserLock()
                self._locks[key] = entry
            return entry

    def _db_path(self, user: UserIdentity) -> Path:
        return self.users_dir / f"{user['uid']}.db.enc"

    def _write_encrypted(self, user: UserIdentity, plain: bytes) -> None:
        key = crypto.normalize_key(user["key"])
        token = crypto.encrypt(key, plain)
        path = self._db_path(user)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(token)
        tmp.replace(path)

    @contextmanager
    def user_db(self, user: UserIdentity) -> Iterator[sqlite3.Connection]:
        """Decrypted in-memory view of a user's SQLite file.

        Written back (persisted encrypted) only if something actually changed
        (``total_changes``); pure reads cause no file I/O.
        """
        entry = self._lock_for(user)  # keep local, otherwise the WeakValue entry disappears before the block ends
        with entry.lock:
            path = self._db_path(user)
            con = sqlite3.connect(":memory:")
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys = ON")
            try:
                if path.exists():
                    token = path.read_bytes()
                    plain = None
                    last_error: ValueError | None = None
                    # Try the primary (Argon2id) key first, fall back to the
                    # legacy key (old SHA-256 derivation): a successful migration
                    # is persisted with the new key on the next write.
                    for key_b64 in (user.get("key"), user.get("legacy_key")):
                        if not key_b64:
                            continue
                        try:
                            plain = crypto.decrypt(crypto.normalize_key(key_b64), token)
                            break
                        except ValueError as exc:
                            last_error = exc
                    if plain is None:
                        raise last_error or ValueError("decryption failed")
                    con.deserialize(plain)
                con.executescript(_SCHEMA_SQL)
                q_migrate_legacy_llm_settings(con)
                # Migration for existing DBs: add the generating column
                cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)").fetchall()}
                if "generating" not in cols:
                    con.execute("ALTER TABLE sessions ADD COLUMN generating INTEGER NOT NULL DEFAULT 0")
                # Migration for existing DBs: extend messages.type with 'toolresult'
                # (CHECK constraint cannot be changed in SQLite -> table rebuild)
                msg_sql = con.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='messages'"
                ).fetchone()
                if msg_sql and "'toolresult'" not in (msg_sql[0] or ""):
                    con.executescript(
                        """
                        CREATE TABLE messages_migrated (
                            id          INTEGER PRIMARY KEY AUTOINCREMENT,
                            session_id  TEXT NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
                            role        TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
                            type        TEXT NOT NULL DEFAULT 'message' CHECK (type IN ('message', 'toolcall', 'reasoning', 'toolresult')),
                            text        TEXT NOT NULL DEFAULT '',
                            in_context  INTEGER NOT NULL DEFAULT 1,
                            attachments TEXT NOT NULL DEFAULT '[]',
                            created_at  INTEGER NOT NULL DEFAULT (CAST(strftime('%s', 'now') AS INTEGER) * 1000)
                        );
                        INSERT INTO messages_migrated
                            SELECT id, session_id, role, type, text, in_context, attachments, created_at FROM messages;
                        DROP TABLE messages;
                        ALTER TABLE messages_migrated RENAME TO messages;
                        CREATE INDEX IF NOT EXISTS idx_messages_session ON messages (session_id, id);
                        """
                    )
                changes_before = con.total_changes
                yield con
                if con.total_changes > changes_before:
                    con.commit()
                    self._write_encrypted(user, con.serialize())
            finally:
                con.close()


# --- Sessions ---


def q_list_sessions(con: sqlite3.Connection) -> list[SessionRow]:
    rows = con.execute("SELECT id, name, ts, generating FROM sessions ORDER BY ts DESC").fetchall()
    return [_row_to_session(r) for r in rows]


def q_create_session(con: sqlite3.Connection, name: str) -> SessionRow:
    sid = _new_uid()
    ts = now_ms()
    con.execute("INSERT INTO sessions (id, name, ts) VALUES (?, ?, ?)", (sid, name, ts))
    return {"id": sid, "name": name, "ts": ts, "generating": False}


def q_get_session(con: sqlite3.Connection, sid: str) -> SessionRow | None:
    row = con.execute("SELECT id, name, ts, generating FROM sessions WHERE id = ?", (sid,)).fetchone()
    return _row_to_session(row) if row else None


def q_rename_session(con: sqlite3.Connection, sid: str, name: str) -> None:
    con.execute("UPDATE sessions SET name = ? WHERE id = ?", (name, sid))


def q_delete_session(con: sqlite3.Connection, sid: str) -> None:
    con.execute("DELETE FROM sessions WHERE id = ?", (sid,))


def q_set_generating(con: sqlite3.Connection, sid: str, on: bool) -> None:
    con.execute("UPDATE sessions SET generating = ? WHERE id = ?", (1 if on else 0, sid))


def q_try_start_generating(con: sqlite3.Connection, sid: str) -> str:
    """Atomares Check-and-Set von generating: 'ok' | 'busy' | 'missing'."""
    cur = con.execute("UPDATE sessions SET generating = 1 WHERE id = ? AND generating = 0", (sid,))
    if cur.rowcount:
        return "ok"
    if q_get_session(con, sid):
        return "busy"
    return "missing"


# --- Messages ---


def q_get_messages(con: sqlite3.Connection, sid: str) -> list[MessageRow]:
    # System prompts always at the very top, then chronologically by timestamp
    # (id as tiebreaker, created_at only has second resolution).
    rows = con.execute(
        "SELECT * FROM messages WHERE session_id = ? "
        "ORDER BY (role = 'system') DESC, created_at ASC, id ASC",
        (sid,),
    ).fetchall()
    return [_row_to_message(r) for r in rows]


def q_get_message(con: sqlite3.Connection, mid: int) -> MessageRow | None:
    row = con.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
    return _row_to_message(row) if row else None


def q_get_message_in_session(con: sqlite3.Connection, sid: str, mid: int) -> MessageRow | None:
    row = con.execute("SELECT * FROM messages WHERE id = ? AND session_id = ?", (mid, sid)).fetchone()
    return _row_to_message(row) if row else None


def q_list_message_meta(con: sqlite3.Connection, sid: str) -> list[tuple[int, int]]:
    """Lightweight manifest (id, created_at) of all messages of a session - without text/attachments."""
    rows = con.execute(
        "SELECT id, created_at FROM messages WHERE session_id = ? "
        "ORDER BY (role = 'system') DESC, created_at ASC, id ASC",
        (sid,),
    ).fetchall()
    return [(r["id"], r["created_at"]) for r in rows]


# msg/patch come partly as model_dump() (dict[str, Any]) from the routers, partly as
# MessageInput from the MessageService - the Mapping covers both.
def q_add_message(con: sqlite3.Connection, sid: str, msg: Mapping[str, Any]) -> MessageRow:
    cur = con.execute(
        "INSERT INTO messages (session_id, role, type, text, in_context, attachments, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            sid,
            msg["role"],
            msg.get("type", "message"),
            msg.get("text", ""),
            1 if msg.get("in_context", True) else 0,
            json.dumps(msg.get("attachments", [])),
            msg.get("created_at") or now_ms(),
        ),
    )
    con.execute("UPDATE sessions SET ts = ? WHERE id = ?", (now_ms(), sid))
    mid = cur.lastrowid
    stored = q_get_message(con, mid) if mid is not None else None
    if stored is None:
        raise sqlite3.OperationalError("INSERT in messages hat keine Zeile geliefert")
    return stored


def q_update_message(con: sqlite3.Connection, mid: int, patch: Mapping[str, Any]) -> MessageRow | None:
    msg = q_get_message(con, mid)
    if not msg:
        return None
    if patch.get("in_context") is not None:
        con.execute("UPDATE messages SET in_context = ? WHERE id = ?", (1 if patch["in_context"] else 0, mid))
    if patch.get("text") is not None:
        con.execute("UPDATE messages SET text = ? WHERE id = ?", (patch["text"], mid))
    if patch.get("attachments") is not None:
        con.execute("UPDATE messages SET attachments = ? WHERE id = ?", (json.dumps(patch["attachments"]), mid))
    if patch.get("created_at") is not None:
        con.execute("UPDATE messages SET created_at = ? WHERE id = ?", (patch["created_at"], mid))
    return q_get_message(con, mid)


def q_delete_message(con: sqlite3.Connection, mid: int) -> None:
    con.execute("DELETE FROM messages WHERE id = ?", (mid,))


def q_delete_messages_after(con: sqlite3.Connection, sid: str, mid: int) -> int:
    # ids are autoincrement -> id > mid is the chronological order of the session
    cur = con.execute("DELETE FROM messages WHERE session_id = ? AND id > ?", (sid, mid))
    return cur.rowcount


# --- Attachments ---


def _row_to_attachment(row: sqlite3.Row) -> AttachmentRow:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "name": row["name"],
        "mime": row["mime"],
        "kind": row["kind"],
        "size": row["size"],
        "content": row["content"],
    }


def q_add_attachment(con: sqlite3.Connection, sid: str, att: Mapping[str, Any]) -> AttachmentRow:
    cur = con.execute(
        "INSERT INTO attachments (session_id, name, mime, kind, size, content) VALUES (?, ?, ?, ?, ?, ?)",
        (sid, att["name"], att["mime"], att["kind"], att["size"], att["content"]),
    )
    row = con.execute("SELECT * FROM attachments WHERE id = ?", (cur.lastrowid,)).fetchone()
    if row is None:
        raise sqlite3.OperationalError("INSERT in attachments hat keine Zeile geliefert")
    return _row_to_attachment(row)


def q_get_session_attachments(con: sqlite3.Connection, sid: str) -> list[AttachmentRow]:
    rows = con.execute("SELECT * FROM attachments WHERE session_id = ? ORDER BY id ASC", (sid,)).fetchall()
    return [_row_to_attachment(r) for r in rows]


def q_total_attachment_bytes(con: sqlite3.Connection) -> int:
    row = con.execute("SELECT COALESCE(SUM(size), 0) FROM attachments").fetchone()
    return int(row[0])


# --- User Settings ---


def q_get_user_settings(con: sqlite3.Connection) -> dict[str, str]:
    rows = con.execute("SELECT key, value FROM user_settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def q_set_user_setting(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO user_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# --- Session Settings ---


def q_get_session_settings(con: sqlite3.Connection, sid: str) -> dict[str, str]:
    rows = con.execute("SELECT key, value FROM session_settings WHERE session_id = ?", (sid,)).fetchall()
    return {r["key"]: r["value"] for r in rows}


def q_set_session_setting(con: sqlite3.Connection, sid: str, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO session_settings (session_id, key, value) VALUES (?, ?, ?) "
        "ON CONFLICT(session_id, key) DO UPDATE SET value = excluded.value",
        (sid, key, value),
    )


# --- LLM Models ---


def q_list_llm_models(con: sqlite3.Connection) -> list[LlmModelRow]:
    rows = con.execute("SELECT * FROM llm_models ORDER BY id ASC").fetchall()
    return [_row_to_llm_model(r) for r in rows]


def q_get_llm_model(con: sqlite3.Connection, model_id: int) -> LlmModelRow | None:
    row = con.execute("SELECT * FROM llm_models WHERE id = ?", (model_id,)).fetchone()
    return _row_to_llm_model(row) if row else None


def q_insert_llm_model(con: sqlite3.Connection, values: Mapping[str, str]) -> LlmModelRow:
    cols = ("provider", "host", "port", "base", "api_key", "model")
    con.execute(
        f"INSERT INTO llm_models ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        tuple(values.get(c, "") for c in cols),
    )
    row = con.execute("SELECT * FROM llm_models WHERE id = last_insert_rowid()").fetchone()
    assert row is not None
    return _row_to_llm_model(row)


def q_update_llm_model(con: sqlite3.Connection, model_id: int, values: Mapping[str, str]) -> LlmModelRow | None:
    if not q_get_llm_model(con, model_id):
        return None
    cols = ("provider", "host", "port", "base", "api_key", "model")
    set_cols = [c for c in cols if c in values]
    if set_cols:
        con.execute(
            f"UPDATE llm_models SET {', '.join(c + ' = ?' for c in set_cols)} WHERE id = ?",
            tuple(values[c] for c in set_cols) + (model_id,),
        )
    return q_get_llm_model(con, model_id)


def q_delete_llm_model(con: sqlite3.Connection, model_id: int) -> None:
    con.execute("DELETE FROM llm_models WHERE id = ?", (model_id,))


# Old flat LLM settings (user_settings keys) that the migration moves into a tile
LEGACY_LLM_SETTING_KEYS: tuple[str, ...] = ("base", "host", "port", "model", "api_key")


def q_migrate_legacy_llm_settings(con: sqlite3.Connection) -> None:
    """One-time migration: flat LLM settings (base/host/port/model/api_key) are moved into
    an llm_models tile, set as default_model_id and then removed - afterwards the tile
    table is the only source of LLM connection data."""
    if con.execute("SELECT COUNT(*) FROM llm_models").fetchone()[0]:
        return
    stored = q_get_user_settings(con)
    if not any(stored.get(k) for k in LEGACY_LLM_SETTING_KEYS):
        return
    row = q_insert_llm_model(con, {k: stored.get(k, "") for k in ("host", "port", "base", "api_key", "model")})
    q_set_user_setting(con, "default_model_id", str(row["id"]))
    for key in LEGACY_LLM_SETTING_KEYS:
        con.execute("DELETE FROM user_settings WHERE key = ?", (key,))
