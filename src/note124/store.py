"""SQLite persistence layer for Note124.

Timezone policy (explicit, tested):
- All timestamps are UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`).
- `calendar_date` is the UTC calendar day (`YYYY-MM-DD`) derived from
  `created_at`. A note always belongs to the same UTC day when viewed later.
- Machine-local time is never used for grouping.

Lightweight versioning: `schema_version(version INTEGER)` holds a single row.
Current version = 1. `init_db` creates tables if missing and never destroys
existing data. No destructive reset runs automatically.
"""

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from note124.schema import Note124Document

SCHEMA_VERSION = 1


def _utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


utcnow = _utcnow


def utc_today() -> str:
    """Current UTC calendar date YYYY-MM-DD."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def calendar_date_for_timestamp(created_at: str) -> str:
    """Derive YYYY-MM-DD from a UTC ISO timestamp. Explicit, no local time."""
    # Accepts `%Y-%m-%dT%H:%M:%SZ`; falls back to first 10 chars for safety.
    try:
        dt = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return created_at[:10]


def _escape_like(term: str) -> str:
    """Escape LIKE wildcards so user input matches literally.

    Order matters: backslash first, then % and _.
    Query already declares ESCAPE '\\'.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _harden_path_permissions_best_effort(path: str | Path) -> None:
    """Best-effort directory hardening. Never raises."""
    try:
        p = Path(path)
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        return
    try:
        os.chmod(Path(path), 0o700)
    except OSError:
        pass


def _harden_db_file_permissions_best_effort(path: str | Path) -> None:
    """Best-effort chmod 0o600 on the DB file (plus WAL sidecars). Never raises."""
    try:
        s = str(path)
        if not s or s == ":memory:":
            return
        if Path(s).exists():
            os.chmod(s, 0o600)
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                sidecar = s + suffix
                if Path(sidecar).exists():
                    os.chmod(sidecar, 0o600)
            except OSError:
                pass
    except OSError:
        pass


def default_db_path() -> Path:
    repo = Path(__file__).resolve().parents[2]
    return Path(os.environ.get("NOTE124_DB_PATH", str(repo / "data" / "note124.db")))


def init_db(path: str | Path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        _harden_path_permissions_best_effort(Path(path).parent)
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
            created_at TEXT NOT NULL,
            calendar_date TEXT NOT NULL,
            author_id TEXT NOT NULL DEFAULT '',
            guild_id TEXT NOT NULL DEFAULT '',
            channel_id TEXT NOT NULL DEFAULT '',
            message_id TEXT NOT NULL DEFAULT '',
            original_text TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            map_type TEXT NOT NULL DEFAULT 'graph',
            full_json TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'text'
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS concepts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_name TEXT NOT NULL,
            normalized_name TEXT NOT NULL UNIQUE,
            type TEXT NOT NULL DEFAULT 'concept',
            aliases TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS note_concepts(
            note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            concept_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
            relationship_type TEXT NOT NULL DEFAULT 'mentions',
            PRIMARY KEY (note_id, concept_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS concept_relationships(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_concept_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
            target_concept_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
            relationship_type TEXT NOT NULL DEFAULT 'related_to',
            directed INTEGER NOT NULL DEFAULT 1,
            source_note_id INTEGER REFERENCES notes(id) ON DELETE SET NULL
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "uq_concept_rel ON concept_relationships"
        "(source_concept_id, target_concept_id, relationship_type, source_note_id)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_calendar ON notes(calendar_date, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at DESC)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notes_message ON notes(guild_id, channel_id, message_id)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_notes_message "
        "ON notes(guild_id, channel_id, message_id) "
        "WHERE guild_id<>'' AND channel_id<>'' AND message_id<>''"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_concepts_norm ON concepts(normalized_name)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_note_concepts_note ON note_concepts(note_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_note_concepts_concept ON note_concepts(concept_id)"
    )
    cur = conn.execute("SELECT version FROM schema_version LIMIT 1")
    if cur.fetchone() is None:
        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
    conn.commit()
    if str(path) != ":memory:":
        _harden_db_file_permissions_best_effort(path)
    return conn


def save_note(
    conn: sqlite3.Connection,
    *,
    document: Note124Document,
    original_text: str = "",
    guild_id: str = "",
    channel_id: str = "",
    message_id: str = "",
    author_id: str = "",
    kind: str = "text",
    created_at: str | None = None,
) -> int:
    """Persist one immutable source note. Returns note id.

    Duplicate-message behavior: when guild+channel+message are all non-empty
    and already exist, the existing id is returned without inserting.
    A partial UNIQUE index backs this for race safety; an IntegrityError
    falls back to returning the existing row.
    """
    if guild_id and channel_id and message_id:
        cur = conn.execute(
            "SELECT id FROM notes WHERE guild_id=? AND channel_id=? AND message_id=?",
            (guild_id, channel_id, message_id),
        )
        row = cur.fetchone()
        if row is not None:
            return int(row["id"])
    ts = created_at or _utcnow()
    cal = calendar_date_for_timestamp(ts)
    try:
        cur = conn.execute(
            """
            INSERT INTO notes(
                created_at, calendar_date, author_id, guild_id, channel_id,
                message_id, original_text, title, summary, map_type, full_json, kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                cal,
                author_id,
                guild_id,
                channel_id,
                message_id,
                original_text,
                document.title,
                document.summary,
                document.map_type,
                document.model_dump_json(),
                kind,
            ),
        )
    except sqlite3.IntegrityError:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        if guild_id and channel_id and message_id:
            cur = conn.execute(
                "SELECT id FROM notes WHERE guild_id=? AND channel_id=? AND message_id=?",
                (guild_id, channel_id, message_id),
            )
            row = cur.fetchone()
            if row is not None:
                return int(row["id"])
        raise
    conn.commit()
    assert cur.lastrowid is not None
    return int(cur.lastrowid)


def get_note(conn: sqlite3.Connection, note_id: int) -> sqlite3.Row | None:
    cur = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,))
    return cur.fetchone()


def list_notes(conn: sqlite3.Connection, limit: int = 10, offset: int = 0) -> list[sqlite3.Row]:
    cur = conn.execute("SELECT * FROM notes ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))
    return list(cur.fetchall())


def recent_notes(conn: sqlite3.Connection, limit: int = 10) -> list[sqlite3.Row]:
    return list_notes(conn, limit=limit, offset=0)


def notes_for_day(
    conn: sqlite3.Connection, calendar_date: str, limit: int = 200
) -> list[sqlite3.Row]:
    """All notes for one UTC calendar day (YYYY-MM-DD), oldest first."""
    cur = conn.execute(
        "SELECT * FROM notes WHERE calendar_date = ? ORDER BY id ASC LIMIT ?",
        (calendar_date, limit),
    )
    return list(cur.fetchall())


def list_days(conn: sqlite3.Connection, limit: int = 365) -> list[dict]:
    """Daily containers: date + note count, newest day first."""
    cur = conn.execute(
        "SELECT calendar_date, COUNT(*) AS n FROM notes "
        "GROUP BY calendar_date ORDER BY calendar_date DESC LIMIT ?",
        (limit,),
    )
    return [
        {"calendar_date": r["calendar_date"], "note_count": int(r["n"])} for r in cur.fetchall()
    ]


def search_notes(conn: sqlite3.Connection, query: str, limit: int = 10) -> list[sqlite3.Row]:
    if not query or not query.strip():
        return []
    pattern = f"%{_escape_like(query.strip())}%"
    cur = conn.execute(
        """
        SELECT * FROM notes
        WHERE original_text LIKE ? ESCAPE '\\' COLLATE NOCASE
           OR title LIKE ? ESCAPE '\\' COLLATE NOCASE
           OR summary LIKE ? ESCAPE '\\' COLLATE NOCASE
        ORDER BY id DESC LIMIT ?
        """,
        (pattern, pattern, pattern, limit),
    )
    return list(cur.fetchall())
