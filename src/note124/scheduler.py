"""Digest scheduling: due-checks, sent-markers, and due collection.

No Discord imports, no AI calls, no graph logic.

Due (honor) rule: :func:`is_digest_due` honors the user's
``digest_day`` / ``digest_time`` / ``timezone`` settings. It computes the
most recent scheduled occurrence at or before ``now`` in the user's
timezone and reports due when the last sent instant is older than that
occurrence (or when no digest was ever sent). Unknown/empty timezones
fall back to UTC. Occurrence rule: start from today's date at
``digest_time`` in the user's timezone and step back one day at a time
until the weekday matches ``digest_day``; if that slot still lies in the
future (today's slot hasn't happened yet) step back a full week so the
occurrence is always ``<= now``.

Empty-digest policy (documented choice): :func:`collect_due_digests`
does NOT mark digest state when the built digest has ``note_count == 0``.
Rationale: an empty week carries no signal, so a later non-empty week
should still trigger as due instead of being suppressed for 7 days by
an empty send. The empty digest is still returned so the caller can
decide (e.g. skip sending, or send an encouragement nudge) without
affecting the due schedule.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from note124 import store as _store

WEEK_SECONDS = 7 * 24 * 3600


def _parse_iso(s: str) -> datetime:
    text = s.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt


def is_digest_due(conn: sqlite3.Connection, user_id: str, *, now_iso: str | None = None) -> bool:
    """Return True if a weekly digest is due for ``user_id``.

    Honor rule: due when the last sent instant (``store.get_digest_state``,
    a UTC ISO timestamp) is strictly older than the most recent scheduled
    occurrence at or before ``now`` in the user's timezone, where the
    schedule comes from ``digest_day`` (0=Monday..6=Sunday),
    ``digest_time`` ("HH:MM") and ``timezone`` settings.

    - ``digest_enabled == 0`` -> False.
    - No ``last_digest_at`` -> True (never sent).
    - Unknown/empty ``timezone`` falls back to UTC.
    - Garbage ``digest_day`` coerces to 0 (Monday); garbage
      ``digest_time`` falls back to "09:00".
    Never raises: any error maps to False.
    """
    try:
        settings = _store.get_settings(conn, user_id)
        try:
            enabled = int(settings.get("digest_enabled", 1))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        if enabled == 0:
            return False
        try:
            tz = ZoneInfo(str(settings.get("timezone", "UTC")))
        except Exception:  # noqa: BLE001 - spec: ANY tz error falls back to UTC
            tz = ZoneInfo("UTC")
        try:
            digest_day = int(settings.get("digest_day", 0))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            digest_day = 0
        if digest_day < 0 or digest_day > 6:
            digest_day = 0
        try:
            parts = str(settings.get("digest_time", "09:00")).split(":")
            digest_hour, digest_minute = int(parts[0]), int(parts[1])
            if len(parts) != 2 or not (0 <= digest_hour <= 23 and 0 <= digest_minute <= 59):
                raise ValueError("bad digest_time")
        except (TypeError, ValueError, AttributeError, IndexError):
            digest_hour, digest_minute = 9, 0
        now_s = now_iso if now_iso is not None else _store.utcnow()
        now_user = _parse_iso(now_s).astimezone(tz)
        occurrence = now_user.replace(
            hour=digest_hour, minute=digest_minute, second=0, microsecond=0
        )
        # Step back to the most recent digest_day slot. The extra
        # ``occurrence > now_user`` guard covers the same-day case: when
        # today's slot hasn't happened yet, the weekday already matches
        # but the slot is still in the future, so keep stepping back to
        # last week's slot (occurrence stays <= now).
        while occurrence.weekday() != digest_day or occurrence > now_user:
            occurrence -= timedelta(days=1)
        last = _store.get_digest_state(conn, user_id)
        if not last:
            return True
        last_dt = _parse_iso(last)
        return last_dt < occurrence.astimezone(UTC)
    except Exception:  # noqa: BLE001 - spec: never raises, any error maps to False
        return False


def mark_digest_sent(conn: sqlite3.Connection, user_id: str, *, now_iso: str | None = None) -> str:
    """Record a digest send; return the timestamp used."""
    ts = now_iso if now_iso is not None else _store.utcnow()
    _store.set_digest_state(conn, user_id, ts)
    return ts


def collect_due_digests(
    conn: sqlite3.Connection,
    *,
    now_iso: str | None = None,
    build_fn: Callable[[sqlite3.Connection, str], dict] | None = None,
) -> list[dict]:
    """Collect digests due as of ``now_iso``.

    For each :func:`store.list_digest_users` user: if
    :func:`is_digest_due`, build via ``build_fn(conn, user_id)``
    (defaulting to :func:`digest.build_digest` over the 7-day window
    ending at ``now_iso``) and return ``{"user_id", "digest"}``.

    Mark-sent policy: mark sent ONLY when ``digest["note_count"] > 0``;
    empty digests are returned unmarked so a later non-empty week still
    triggers. Per-user errors are caught and skipped.
    """
    from note124 import digest as _digest

    effective_now = now_iso if now_iso is not None else _store.utcnow()
    try:
        user_ids = _store.list_digest_users(conn)
    except Exception:  # noqa: BLE001 - per-user pipeline must never crash collection
        return []
    out: list[dict] = []
    for uid in user_ids:
        try:
            if not is_digest_due(conn, uid, now_iso=effective_now):
                continue
            if build_fn is not None:
                built = build_fn(conn, uid)
            else:
                start_iso, end_iso = _digest.week_window(now_iso=effective_now)
                built = _digest.build_digest(conn, uid, start_iso=start_iso, end_iso=end_iso)
            if not isinstance(built, dict):
                continue
            try:
                count = int(built.get("note_count", 0))
            except (TypeError, ValueError):
                count = 0
            if count > 0:
                try:
                    mark_digest_sent(conn, uid, now_iso=effective_now)
                except Exception:  # noqa: BLE001, S110 - a mark failure must not drop the digest
                    pass
            # count == 0: intentionally NOT marked (see module docstring).
            out.append({"user_id": uid, "digest": built})
        except Exception:  # noqa: BLE001, S112 - isolate per-user failures, keep collecting
            continue
    return out
