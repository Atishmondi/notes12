"""SQLite persistence for the new Note124 product.

One table for notes (no graph tables: no nodes/edges/relationships/concepts),
plus small tables for digest state and user settings.

Every note query is scoped by `user_id` -- cross-user access must be
impossible at this layer. Callers pass the authenticated Discord user id
as a string; empty user ids are rejected.

Timezone: UTC everywhere. `created_at`/`updated_at` are UTC ISO-8601
(`YYYY-MM-DDTHH:MM:SSZ`).
"""

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from note124.models import VALID_NOTE_TYPES, normalize_tag, normalize_tags

SCHEMA_VERSION = 2


def _utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


utcnow = _utcnow


def _require_user(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("user_id must be a non-empty string")
    return user_id.strip()


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _harden_path_best_effort(path: str | Path) -> None:
    try:
        p = Path(path)
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        return
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass


def _harden_file_best_effort(path: str | Path) -> None:
    try:
        s = str(path)
        if not s or s == ":memory:":
            return
        if Path(s).exists():
            os.chmod(s, 0o600)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = s + suffix
            try:
                if Path(sidecar).exists():
                    os.chmod(sidecar, 0o600)
            except OSError:
                pass
    except OSError:
        pass


def default_db_path() -> Path:
    from note124.config import default_db_path as _default

    return _default()


def init_db(path: str | Path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        _harden_path_best_effort(Path(path).parent)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    if str(path) != ":memory:":
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            original_content TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT 'text',
            source_url TEXT NOT NULL DEFAULT '',
            image_reference TEXT NOT NULL DEFAULT '',
            extracted_text TEXT NOT NULL DEFAULT '',
            note_type TEXT NOT NULL DEFAULT 'note',
            tags TEXT NOT NULL DEFAULT '[]',
            embedding TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS digest_state(
            user_id TEXT PRIMARY KEY,
            last_digest_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_settings(
            user_id TEXT PRIMARY KEY,
            digest_enabled INTEGER NOT NULL DEFAULT 1,
            digest_day INTEGER NOT NULL DEFAULT 0,
            digest_time TEXT NOT NULL DEFAULT '09:00',
            timezone TEXT NOT NULL DEFAULT 'UTC'
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_user_created ON notes(user_id, id DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_user_time ON notes(user_id, created_at)")
    cur = conn.execute("SELECT version FROM schema_version LIMIT 1")
    if cur.fetchone() is None:
        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
    else:
        conn.execute("UPDATE schema_version SET version = ?", (SCHEMA_VERSION,))
    conn.commit()
    if str(path) != ":memory:":
        _harden_file_best_effort(path)
    return conn


def save_note(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    title: str = "",
    summary: str = "",
    original_content: str = "",
    source_type: str = "text",
    source_url: str = "",
    image_reference: str = "",
    extracted_text: str = "",
    note_type: str = "note",
    tags: list[str] | None = None,
    embedding: list[float] | None = None,
    created_at: str | None = None,
) -> int:
    """Insert one note for a user. Returns the new row id.

    Raises ValueError on empty user_id / empty original_content.
    sqlite3 errors propagate (callers must NOT report success then).
    """
    uid = _require_user(user_id)
    if not isinstance(original_content, str) or not original_content.strip():
        raise ValueError("original_content must be a non-empty string")
    if source_type not in ("text", "image"):
        source_type = "text"
    ts = created_at or _utcnow()
    cur = conn.execute(
        """
        INSERT INTO notes(
            user_id, title, summary, original_content, source_type, source_url,
            image_reference, extracted_text, note_type, tags, embedding,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            uid,
            title or "",
            summary or "",
            original_content,
            source_type,
            source_url or "",
            image_reference or "",
            extracted_text or "",
            note_type or "note",
            json.dumps(normalize_tags(tags), ensure_ascii=False),
            json.dumps(list(embedding), ensure_ascii=False) if embedding else "",
            ts,
            ts,
        ),
    )
    conn.commit()
    assert cur.lastrowid is not None
    return int(cur.lastrowid)


def get_note(conn: sqlite3.Connection, note_id: int, user_id: str) -> sqlite3.Row | None:
    """Fetch one note scoped to the user. Returns None if missing or not owned."""
    uid = _require_user(user_id)
    cur = conn.execute("SELECT * FROM notes WHERE id = ? AND user_id = ?", (note_id, uid))
    return cur.fetchone()


def list_notes(
    conn: sqlite3.Connection, user_id: str, limit: int = 10, offset: int = 0
) -> list[sqlite3.Row]:
    uid = _require_user(user_id)
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    cur = conn.execute(
        "SELECT * FROM notes WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
        (uid, limit, offset),
    )
    return list(cur.fetchall())


def recent_notes(conn: sqlite3.Connection, user_id: str, limit: int = 5) -> list[sqlite3.Row]:
    return list_notes(conn, user_id, limit=limit, offset=0)


def delete_note(conn: sqlite3.Connection, note_id: int, user_id: str) -> bool:
    """Delete a user's own note. Returns True if a row was deleted."""
    uid = _require_user(user_id)
    cur = conn.execute("DELETE FROM notes WHERE id = ? AND user_id = ?", (note_id, uid))
    conn.commit()
    return cur.rowcount > 0


def update_note_embedding(
    conn: sqlite3.Connection, note_id: int, user_id: str, embedding: list[float] | None
) -> bool:
    uid = _require_user(user_id)
    cur = conn.execute(
        "UPDATE notes SET embedding = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (
            json.dumps(list(embedding), ensure_ascii=False) if embedding else "",
            _utcnow(),
            note_id,
            uid,
        ),
    )
    conn.commit()
    return cur.rowcount > 0


def update_note_image_reference(
    conn: sqlite3.Connection, note_id: int, user_id: str, image_reference: str
) -> bool:
    uid = _require_user(user_id)
    cur = conn.execute(
        "UPDATE notes SET image_reference = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (image_reference or "", _utcnow(), note_id, uid),
    )
    conn.commit()
    return cur.rowcount > 0


def list_notes_missing_embeddings(
    conn: sqlite3.Connection, user_id: str, limit: int = 20
) -> list[sqlite3.Row]:
    uid = _require_user(user_id)
    limit = max(1, min(int(limit), 200))
    cur = conn.execute(
        "SELECT * FROM notes WHERE user_id = ? AND embedding = '' ORDER BY id ASC LIMIT ?",
        (uid, limit),
    )
    return list(cur.fetchall())


def search_notes_like(
    conn: sqlite3.Connection, user_id: str, query: str, limit: int = 10
) -> list[sqlite3.Row]:
    """Case-insensitive LIKE fallback over title/summary/original/extracted/tags."""
    uid = _require_user(user_id)
    if not isinstance(query, str) or not query.strip():
        return []
    limit = max(1, min(int(limit), 100))
    pattern = f"%{_escape_like(query.strip())}%"
    cur = conn.execute(
        """
        SELECT * FROM notes
        WHERE user_id = ?
          AND (title LIKE ? ESCAPE '\\' COLLATE NOCASE
            OR summary LIKE ? ESCAPE '\\' COLLATE NOCASE
            OR original_content LIKE ? ESCAPE '\\' COLLATE NOCASE
            OR extracted_text LIKE ? ESCAPE '\\' COLLATE NOCASE
            OR tags LIKE ? ESCAPE '\\' COLLATE NOCASE)
        ORDER BY id DESC LIMIT ?
        """,
        (uid, pattern, pattern, pattern, pattern, pattern, limit),
    )
    return list(cur.fetchall())


def tag_counts(conn: sqlite3.Connection, user_id: str, limit: int = 20) -> list[tuple[str, int]]:
    """Exact per-tag counts for a user via JSON1, most frequent first.

    Counts each tag value stored in the JSON ``tags`` column. Ordering is
    count DESC then tag ASC. ``limit`` is clamped to 1..100.

    Malformed-tags risk: ``tags`` is always written by
    :func:`note124.models.normalize_tags` as valid JSON, so ``json_each``
    is not expected to hit invalid JSON. Any ``sqlite3`` error (including
    ``OperationalError`` from ``json_each`` on malformed JSON) propagates
    to the caller and is never swallowed.
    """
    uid = _require_user(user_id)
    limit = max(1, min(int(limit), 100))
    cur = conn.execute(
        "SELECT value AS tag, COUNT(*) AS n FROM notes, json_each(notes.tags)"
        " WHERE user_id = ? GROUP BY value ORDER BY n DESC, tag ASC LIMIT ?",
        (uid, limit),
    )
    return [(str(r["tag"]), int(r["n"])) for r in cur.fetchall()]


def notes_with_tag(
    conn: sqlite3.Connection, user_id: str, tag: str, limit: int = 10
) -> list[sqlite3.Row]:
    """Notes of a user carrying exactly ``tag`` (exact match, no LIKE)."""
    uid = _require_user(user_id)
    if not isinstance(tag, str):
        return []
    norm = normalize_tag(tag)
    if not norm:
        return []
    limit = max(1, min(int(limit), 100))
    cur = conn.execute(
        "SELECT * FROM notes WHERE user_id = ?"
        " AND EXISTS (SELECT 1 FROM json_each(notes.tags) WHERE value = ?)"
        " ORDER BY id DESC LIMIT ?",
        (uid, norm, limit),
    )
    return list(cur.fetchall())


def update_note_tags(
    conn: sqlite3.Connection,
    note_id: int,
    user_id: str,
    tags: list[str] | tuple[str, ...] | None,
) -> bool:
    """Replace a user's own note tags (normalized + capped)."""
    uid = _require_user(user_id)
    normalized = normalize_tags(tags)
    cur = conn.execute(
        "UPDATE notes SET tags = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (json.dumps(normalized, ensure_ascii=False), _utcnow(), note_id, uid),
    )
    conn.commit()
    return cur.rowcount > 0


def find_exact_duplicate(
    conn: sqlite3.Connection, user_id: str, original_content: str
) -> sqlite3.Row | None:
    """Oldest note of a user whose ``original_content`` equals exactly."""
    uid = _require_user(user_id)
    if not isinstance(original_content, str) or not original_content.strip():
        return None
    cur = conn.execute(
        "SELECT * FROM notes WHERE user_id = ? AND original_content = ? ORDER BY id ASC LIMIT 1",
        (uid, original_content),
    )
    return cur.fetchone()


def search_notes_filtered(
    conn: sqlite3.Connection,
    user_id: str,
    query: str,
    *,
    limit: int = 10,
    tag: str | None = None,
    note_type: str | None = None,
    since_iso: str | None = None,
    until_iso: str | None = None,
) -> list[sqlite3.Row]:
    """LIKE search over title/summary/original/extracted/tags plus filters.

    Optional ANDs: ``tag`` (exact ``json_each`` match; blank tag ignored),
    ``note_type`` (must be in ``VALID_NOTE_TYPES`` else ``ValueError``),
    ``since_iso`` (``created_at >= ?``) and ``until_iso``
    (``created_at < ?``, half-open so consecutive windows do not overlap).
    Empty query returns []. ``limit`` is clamped to 1..100.
    """
    uid = _require_user(user_id)
    if not isinstance(query, str) or not query.strip():
        return []
    if note_type is not None and note_type not in VALID_NOTE_TYPES:
        raise ValueError(f"invalid note_type: {note_type!r}")
    norm_tag: str | None = None
    if tag is not None and isinstance(tag, str):
        norm_tag = normalize_tag(tag) or None
    limit = max(1, min(int(limit), 100))
    pattern = f"%{_escape_like(query.strip())}%"
    sql = (
        "SELECT * FROM notes WHERE user_id = ?"
        " AND (title LIKE ? ESCAPE '\\' COLLATE NOCASE"
        " OR summary LIKE ? ESCAPE '\\' COLLATE NOCASE"
        " OR original_content LIKE ? ESCAPE '\\' COLLATE NOCASE"
        " OR extracted_text LIKE ? ESCAPE '\\' COLLATE NOCASE"
        " OR tags LIKE ? ESCAPE '\\' COLLATE NOCASE)"
    )
    params: list[object] = [uid, pattern, pattern, pattern, pattern, pattern]
    if norm_tag is not None:
        sql += " AND EXISTS (SELECT 1 FROM json_each(notes.tags) WHERE value = ?)"
        params.append(norm_tag)
    if note_type is not None:
        sql += " AND note_type = ?"
        params.append(note_type)
    if since_iso is not None:
        sql += " AND created_at >= ?"
        params.append(since_iso)
    if until_iso is not None:
        sql += " AND created_at < ?"
        params.append(until_iso)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    cur = conn.execute(sql, tuple(params))
    return list(cur.fetchall())


def notes_since(
    conn: sqlite3.Connection, user_id: str, since_iso: str, limit: int = 500
) -> list[sqlite3.Row]:
    """Notes created at/after `since_iso` (UTC ISO-8601), oldest first."""
    uid = _require_user(user_id)
    limit = max(1, min(int(limit), 2000))
    cur = conn.execute(
        "SELECT * FROM notes WHERE user_id = ? AND created_at >= ? ORDER BY id ASC LIMIT ?",
        (uid, since_iso, limit),
    )
    return list(cur.fetchall())


def notes_in_range(
    conn: sqlite3.Connection, user_id: str, start_iso: str, end_iso: str, limit: int = 500
) -> list[sqlite3.Row]:
    uid = _require_user(user_id)
    limit = max(1, min(int(limit), 2000))
    # Closed end bound: a digest for "everything up to now" must include notes
    # saved in the same second the window was computed (timestamps have
    # 1-second resolution). Dedup across digests is handled by digest_state,
    # not by window non-overlap, so this cannot double-send.
    cur = conn.execute(
        "SELECT * FROM notes WHERE user_id = ? AND created_at >= ? AND created_at <= ? "
        "ORDER BY id ASC LIMIT ?",
        (uid, start_iso, end_iso, limit),
    )
    return list(cur.fetchall())


def count_notes_since(conn: sqlite3.Connection, user_id: str, since_iso: str) -> int:
    uid = _require_user(user_id)
    cur = conn.execute(
        "SELECT COUNT(*) AS n FROM notes WHERE user_id = ? AND created_at >= ?",
        (uid, since_iso),
    )
    row = cur.fetchone()
    return int(row["n"]) if row else 0


def get_all_embeddings(conn: sqlite3.Connection, user_id: str) -> list[tuple[int, list[float]]]:
    """All (note_id, embedding) pairs for a user that have a stored embedding."""
    uid = _require_user(user_id)
    cur = conn.execute(
        "SELECT id, embedding FROM notes WHERE user_id = ? AND embedding <> ''", (uid,)
    )
    out: list[tuple[int, list[float]]] = []
    for row in cur.fetchall():
        try:
            vec = json.loads(row["embedding"])
            if isinstance(vec, list) and vec and all(isinstance(x, (int, float)) for x in vec):
                out.append((int(row["id"]), [float(x) for x in vec]))
        except (ValueError, TypeError):
            continue
    return out


def get_user_tags(conn: sqlite3.Connection, user_id: str, limit: int = 100) -> list[str]:
    """Distinct tags already used by this user (for AI tag reuse), most recent first."""
    uid = _require_user(user_id)
    cur = conn.execute(
        "SELECT tags FROM notes WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (uid, min(max(int(limit), 1), 2000)),
    )
    seen: set[str] = set()
    ordered: list[str] = []
    for row in cur.fetchall():
        try:
            tags = json.loads(row["tags"] or "[]")
        except (ValueError, TypeError):
            continue
        if not isinstance(tags, list):
            continue
        for t in tags:
            if isinstance(t, str) and t and t not in seen:
                seen.add(t)
                ordered.append(t)
                if len(ordered) >= max(int(limit), 1):
                    return ordered
    return ordered


# --- Digest state (prevents duplicate weekly digests) ---


def get_digest_state(conn: sqlite3.Connection, user_id: str) -> str:
    uid = _require_user(user_id)
    cur = conn.execute("SELECT last_digest_at FROM digest_state WHERE user_id = ?", (uid,))
    row = cur.fetchone()
    return str(row["last_digest_at"] or "") if row else ""


def set_digest_state(conn: sqlite3.Connection, user_id: str, last_digest_at: str) -> None:
    uid = _require_user(user_id)
    conn.execute(
        "INSERT INTO digest_state(user_id, last_digest_at) VALUES (?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET last_digest_at = excluded.last_digest_at",
        (uid, last_digest_at),
    )
    conn.commit()


# --- User settings ---


DEFAULT_SETTINGS: dict[str, object] = {
    "digest_enabled": 1,
    "digest_day": 0,  # 0=Monday .. 6=Sunday
    "digest_time": "09:00",
    "timezone": "UTC",
}


def get_settings(conn: sqlite3.Connection, user_id: str) -> dict[str, object]:
    uid = _require_user(user_id)
    cur = conn.execute("SELECT * FROM user_settings WHERE user_id = ?", (uid,))
    row = cur.fetchone()
    if row is None:
        return {"user_id": uid, **DEFAULT_SETTINGS}
    return {
        "user_id": uid,
        "digest_enabled": int(row["digest_enabled"]),
        "digest_day": int(row["digest_day"]),
        "digest_time": str(row["digest_time"] or "09:00"),
        "timezone": str(row["timezone"] or "UTC"),
    }


def update_settings(conn: sqlite3.Connection, user_id: str, **fields: object) -> dict[str, object]:
    uid = _require_user(user_id)
    current = get_settings(conn, uid)
    merged = {
        "digest_enabled": int(fields.get("digest_enabled", current["digest_enabled"])),
        "digest_day": max(0, min(6, int(fields.get("digest_day", current["digest_day"])))),  # type: ignore[arg-type]
        "digest_time": str(fields.get("digest_time", current["digest_time"])),
        "timezone": str(fields.get("timezone", current["timezone"])),
    }
    if merged["digest_enabled"] not in (0, 1):
        merged["digest_enabled"] = 1
    import re

    if not re.fullmatch(r"\d{2}:\d{2}", merged["digest_time"]):  # type: ignore[arg-type]
        merged["digest_time"] = "09:00"
    conn.execute(
        "INSERT INTO user_settings(user_id, digest_enabled, digest_day, digest_time, timezone)"
        " VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET digest_enabled = excluded.digest_enabled,"
        " digest_day = excluded.digest_day, digest_time = excluded.digest_time,"
        " timezone = excluded.timezone",
        (
            uid,
            merged["digest_enabled"],
            merged["digest_day"],
            merged["digest_time"],
            merged["timezone"],
        ),
    )
    conn.commit()
    return {"user_id": uid, **merged}


def list_digest_users(conn: sqlite3.Connection) -> list[str]:
    """Distinct user ids that have at least one note (digest candidates)."""
    cur = conn.execute("SELECT DISTINCT user_id FROM notes")
    return [str(r["user_id"]) for r in cur.fetchall() if r["user_id"]]
