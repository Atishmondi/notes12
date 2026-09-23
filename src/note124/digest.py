"""Weekly digest: honest compression of the last 7 days of notes.

Grouping rule (rebuilt Note124): group ONLY by shared primary tag
(first tag, or "untagged") and by note_type for the questions section.
NEVER infer connections between notes — counts and titles only, no
invented insights or links.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from note124 import store as _store
from note124.models import note_to_dict

WEEK_SECONDS = 7 * 24 * 3600

MAX_GROUPS = 10
MAX_TITLES_PER_GROUP = 8
MAX_QUESTIONS = 5


def _parse_iso(s: str) -> datetime:
    """Parse a UTC ISO-8601 string (``...Z`` or ``+00:00``) to aware UTC."""
    text = s.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt


def _format_iso(dt: datetime) -> str:
    """Format as UTC ISO-8601 ``YYYY-MM-DDTHH:MM:SSZ`` (store convention)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def week_window(now_iso: str | None = None) -> tuple[str, str]:
    """Return (start_iso, end_iso) for the 7-day window ending at ``now``.

    ``end`` is the given ``now_iso`` (default :func:`store.utcnow`),
    ``start`` is end minus 7 days. Pure; never raises on valid input.
    """
    if now_iso is None:
        end_dt = _parse_iso(_store.utcnow())
    else:
        end_dt = _parse_iso(now_iso)
    start_dt = end_dt - timedelta(seconds=WEEK_SECONDS)
    return _format_iso(start_dt), _format_iso(end_dt)


def build_digest(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    start_iso: str | None = None,
    end_iso: str | None = None,
) -> dict:
    """Build an honest weekly digest for ``user_id``.

    Fetches :func:`store.notes_in_range` and buckets notes by primary tag
    (first tag or ``"untagged"``). Groups are ordered by size desc then
    name. No connections between notes are inferred.
    """
    if start_iso is None and end_iso is None:
        start_iso, end_iso = week_window()
    elif start_iso is None:
        # end given: start = end - 7d
        assert end_iso is not None
        start_iso, _ = week_window(now_iso=end_iso)
    elif end_iso is None:
        # start given: end = now
        _, end_iso = week_window(now_iso=None)

    assert start_iso is not None and end_iso is not None
    rows = _store.notes_in_range(conn, user_id, start_iso, end_iso)
    notes = [note_to_dict(r) for r in rows]
    note_count = len(notes)

    # Bucket by primary tag.
    buckets: dict[str, list[dict]] = {}
    for n in notes:
        tags = n.get("tags") or []
        primary = tags[0] if isinstance(tags, list) and tags else "untagged"
        if not isinstance(primary, str) or not primary:
            primary = "untagged"
        buckets.setdefault(primary, []).append(n)

    ordered = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    total_topics = len(ordered)

    groups: list[dict] = []
    for tag, tagged in ordered[:MAX_GROUPS]:
        count = len(tagged)
        shown = tagged[:MAX_TITLES_PER_GROUP]
        groups.append(
            {
                "tag": tag,
                "count": count,
                "notes": [
                    {"id": int(m.get("id")), "title": str(m.get("title") or "")} for m in shown
                ],
            }
        )

    questions: list[dict] = [
        {"id": int(n.get("id")), "title": str(n.get("title") or "")}
        for n in notes
        if n.get("note_type") == "question"
    ][:MAX_QUESTIONS]

    if note_count == 0:
        text = (
            "📚 NOTE124 — WEEKLY DIGEST\n"
            "You didn't save any notes this week. "
            "Capture something and I'll include it here next time.\n"
            "0 notes · 0 topics"
        )
    else:
        lines: list[str] = [
            "📚 NOTE124 — WEEKLY DIGEST",
            f"You saved {note_count} notes this week.",
            "",
        ]
        for g in groups:
            lines.append(f"🏷️ #{g['tag']} — {g['count']} notes")
            for item in g["notes"]:
                title = item["title"] or "(untitled)"
                lines.append(f"• {title} (#{item['id']})")
            overflow = int(g["count"]) - len(g["notes"])
            if overflow > 0:
                lines.append(f"• +{overflow} more")
            lines.append("")
        if total_topics - len(groups) > 0:
            lines.append(f"+{total_topics - len(groups)} more topics")
            lines.append("")
        if questions:
            lines.append("📌 QUESTIONS TO REVISIT")
            for q in questions:
                q_title = q["title"] or "(untitled)"
                lines.append(f"• {q_title} (#{q['id']})")
            lines.append("")
        lines.append(f"{note_count} notes · {total_topics} topics")
        text = "\n".join(lines).rstrip("\n")

    return {
        "user_id": user_id,
        "start_iso": start_iso,
        "end_iso": end_iso,
        "note_count": note_count,
        "groups": groups,
        "questions": questions,
        "text": text,
    }


def split_discord_message(text: str, limit: int = 2000) -> list[str]:
    """Split ``text`` into chunks of at most ``limit`` chars.

    Splits on newline boundaries where possible; a single line longer
    than ``limit`` is hard-split. Never returns an empty list.
    """
    text = str(text)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 2000
    limit = max(limit, 1)
    if len(text) <= limit:
        return [text]
    lines = text.split("\n")
    chunks: list[str] = []
    cur = ""
    for line in lines:
        # Hard-split an overlong single line first.
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = line if not cur else cur + "\n" + line
        if len(candidate) <= limit:
            cur = candidate
        else:
            chunks.append(cur)
            cur = line
    if cur or not chunks:
        chunks.append(cur)
    return chunks
