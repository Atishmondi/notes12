"""Daily journal abstraction for Note124.

Thin layer over :mod:`note124.store` daily grouping. No SQL here;
all persistence goes through ``list_days``, ``notes_for_day``,
and ``utc_today``.

Timezone policy: UTC only.
- ``calendar_date`` is the UTC calendar day (``YYYY-MM-DD``).
- Machine-local time is never used for grouping or navigation.
- Date string comparison is chronological because ``YYYY-MM-DD``
  sorts lexicographically.
"""

import sqlite3

from note124.store import list_days, notes_for_day, utc_today


def today_str() -> str:
    """Current UTC calendar date ``YYYY-MM-DD``."""
    return utc_today()


def get_day(conn: sqlite3.Connection, date: str, limit: int = 200) -> list[sqlite3.Row]:
    """Notes for one UTC day (``YYYY-MM-DD``), oldest first.

    Thin wrapper over :func:`note124.store.notes_for_day`.
    Returns an empty list when the day has no notes.
    """
    return notes_for_day(conn, date, limit=limit)


def get_day_notes(conn: sqlite3.Connection, date: str, limit: int = 200) -> list[sqlite3.Row]:
    """Explicit alias of :func:`get_day` for readability.

    Notes for one UTC day (``YYYY-MM-DD``), oldest first.
    Returns an empty list when the day has no notes.
    """
    return notes_for_day(conn, date, limit=limit)


def day_summary(conn: sqlite3.Connection, date: str, limit: int = 200) -> dict:
    """Summary for one UTC day.

    Returns ``{"calendar_date": str, "note_count": int, "titles": list[str]}``
    where ``titles`` follows day ordering (oldest first). Empty days
    yield ``note_count == 0`` and ``titles == []``.
    """
    notes = notes_for_day(conn, date, limit=limit)
    return {
        "calendar_date": date,
        "note_count": len(notes),
        "titles": [str(r["title"]) for r in notes],
    }


def prev_day(conn: sqlite3.Connection, date: str, limit: int = 365) -> str | None:
    """Greatest populated UTC day strictly before ``date``.

    Neighbor search over :func:`note124.store.list_days`.
    Returns ``None`` when there is no older day. Works for dates
    that themselves have no notes (nearest older day wins).
    """
    days = [d["calendar_date"] for d in list_days(conn, limit=limit)]
    older = [d for d in days if d < date]
    return max(older) if older else None


def next_day(conn: sqlite3.Connection, date: str, limit: int = 365) -> str | None:
    """Smallest populated UTC day strictly after ``date``.

    Neighbor search over :func:`note124.store.list_days`.
    Returns ``None`` when there is no newer day. Works for dates
    that themselves have no notes (nearest newer day wins).
    """
    days = [d["calendar_date"] for d in list_days(conn, limit=limit)]
    newer = [d for d in days if d > date]
    return min(newer) if newer else None
