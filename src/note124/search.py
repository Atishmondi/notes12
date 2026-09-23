"""User-scoped semantic + LIKE search for the rebuilt Note124 product.

No knowledge-graph concepts. No cross-user reads: every store call is
scoped with the caller's ``user_id``. No embedding-provider imports here — callers
inject an ``embed_fn`` (e.g. ``functools.partial`` over
``note124.embeddings.embed_text``) so this module stays offline-testable.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from note124 import store
from note124.embeddings import cosine_similarity
from note124.models import VALID_NOTE_TYPES, normalize_tag, note_to_dict

VECTOR_SCORE_THRESHOLD = 0.15


def _coerce_limit(limit: object, default: int = 5) -> int:
    try:
        value = int(limit)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, 25))


def _is_valid_vector(value: object) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) == 0:
        return False
    try:
        for item in value:
            float(item)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return True


def _normalize_filter_tag(tag: object) -> str | None:
    if not isinstance(tag, str):
        return None
    return normalize_tag(tag) or None


def _passes_filters(
    note: dict,
    *,
    norm_tag: str | None,
    note_type: str | None,
    since_iso: str | None,
    until_iso: str | None,
) -> bool:
    if norm_tag is not None:
        tags = note.get("tags")
        if not isinstance(tags, list) or norm_tag not in tags:
            return False
    if note_type is not None and note.get("note_type") != note_type:
        return False
    created = note.get("created_at")
    if not isinstance(created, str):
        created = ""
    if since_iso is not None and created < since_iso:
        return False
    return not (until_iso is not None and created >= until_iso)


def _parse_now_iso(now_iso: str | datetime | None) -> datetime:
    if now_iso is None:
        return datetime.now(UTC)
    if isinstance(now_iso, datetime):
        if now_iso.tzinfo is None:
            return now_iso.replace(tzinfo=UTC)
        return now_iso.astimezone(UTC)
    if not isinstance(now_iso, str) or not now_iso.strip():
        raise ValueError(f"invalid now_iso: {now_iso!r}")
    text = now_iso.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f"invalid now_iso: {now_iso!r}") from None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _format_utc_z(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def date_range_for_preset(
    preset: str | None, now_iso: str | None = None
) -> tuple[str | None, str | None]:
    """Map a date preset to a half-open ``(since_iso, until_iso)`` UTC window.

    - ``None`` / ``""`` / ``"anytime"`` → ``(None, None)`` (no date filter).
    - ``"today"`` → UTC midnight of ``now`` through +1 day.
    - ``"this_week"`` → Monday 00:00Z of ``now``'s week through +7 days.
    - ``"this_month"`` → 1st of month 00:00Z through 1st of next month.
    - Anything else raises ``ValueError``.

    ``now_iso`` accepts ``Z`` / ``+00:00`` / naive-as-UTC ISO-8601 strings;
    ``None`` means current UTC time. Returned bounds are ``YYYY-MM-DDTHH:MM:SSZ``
    strings for direct use as ``search_notes`` ``since_iso``/``until_iso``
    (half-open: ``>= since``, ``< until``).

    All windows are pure UTC. User-timezone presets (e.g. "today" in the
    caller's locale) are future work.
    """
    if preset is None:
        return (None, None)
    if not isinstance(preset, str):
        raise ValueError(f"invalid preset: {preset!r}")  # noqa: TRY004 - spec: garbage → ValueError
    key = preset.strip().lower()
    if key in ("", "anytime"):
        return (None, None)
    if key not in ("today", "this_week", "this_month"):
        raise ValueError(f"invalid preset: {preset!r}")
    now = _parse_now_iso(now_iso)
    if key == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
    elif key == "this_week":
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start = midnight - timedelta(days=midnight.weekday())
        end = start + timedelta(days=7)
    else:  # this_month
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if start.month == 12:
            end = start.replace(year=start.year + 1, month=1)
        else:
            end = start.replace(month=start.month + 1)
    return (_format_utc_z(start), _format_utc_z(end))


def search_notes(
    conn: sqlite3.Connection,
    user_id: str,
    query: str,
    *,
    limit: int = 5,
    embed_fn: Callable[[str], list[float]] | None = None,
    tag: str | None = None,
    note_type: str | None = None,
    since_iso: str | None = None,
    until_iso: str | None = None,
) -> list[dict]:
    """User-scoped semantic search with LIKE fallback plus optional filters.

    Ranking (§23): ``score = cosine_similarity(query_vec, note_vec)``; a note
    is a vector candidate iff ``score > 0.15`` (``VECTOR_SCORE_THRESHOLD``),
    sorted descending, top ``limit * 3`` hydrated via scoped
    ``store.get_note``. No title/tag boosts are applied: the offline baseline
    in ``tests/test_search_eval.py`` shows all 7 queries already rank top-1,
    so the allowed ``+0.10`` title-substring / ``+0.05`` exact-tag bonuses
    were NOT added (adding them would change nothing on the baseline and
    would risk reordering without evidence).

    Filters (ANDed):

    - ``tag``: hydrated vector hits must contain the normalized tag
      (``models.normalize_tag``; blank tag ignored). The LIKE path applies
      the same filter in SQL via ``store.search_notes_filtered`` (exact
      ``json_each`` match, no substring).
    - ``note_type``: equality; invalid values raise ``ValueError`` (same as
      ``store.search_notes_filtered``).
    - ``since_iso``/``until_iso``: string compare on ``created_at``
      (``>= since``, ``< until``; half-open so consecutive windows never
      overlap).

    - Empty/blank query returns ``[]`` without touching the DB or ``embed_fn``.
    - When ``embed_fn`` is provided, the query is embedded and cosine-ranked
      against ``store.get_all_embeddings(conn, user_id)`` as above, then
      filters are applied in Python to the hydrated dicts.
    - LIKE results from ``store.search_notes_filtered`` (same filter args)
      are merged in afterwards (deduplicated by note id, vector hits first)
      and the merged list is capped at ``limit``.
    - When ``embed_fn`` is ``None``, raises, or returns an unusable vector,
      this falls back to LIKE-only. Embedding failures never raise.
    - Hard DB errors (``sqlite3.Error`` and friends raised by ``store``)
      propagate to the caller.

    Returns:
        A list of :func:`note124.models.note_to_dict` dicts.
    """
    if not isinstance(query, str) or not query.strip():
        return []
    if note_type is not None and note_type not in VALID_NOTE_TYPES:
        raise ValueError(f"invalid note_type: {note_type!r}")
    capped = _coerce_limit(limit)
    q = query.strip()
    norm_tag = _normalize_filter_tag(tag)

    vector_hits: list[dict] = []
    if embed_fn is not None and callable(embed_fn):
        query_vector: Any = None
        try:
            query_vector = embed_fn(q)
        except Exception:  # noqa: BLE001 - embedding failures fall back to LIKE
            query_vector = None
        if _is_valid_vector(query_vector):
            # DB errors below propagate (hard errors); embedding scoring
            # itself cannot raise (cosine_similarity is total).
            pairs = store.get_all_embeddings(conn, user_id)
            scored: list[tuple[float, int]] = []
            for note_id, vec in pairs:
                try:
                    score = cosine_similarity(query_vector, vec)
                except Exception:  # noqa: BLE001 - scoring never raises, fallback 0.0
                    score = 0.0
                if score > VECTOR_SCORE_THRESHOLD:
                    try:
                        nid = int(note_id)
                    except (TypeError, ValueError):
                        continue
                    scored.append((score, nid))
            scored.sort(key=lambda item: item[0], reverse=True)
            seen_ids: set[Any] = set()
            for _, nid in scored[: capped * 3]:
                if nid in seen_ids:
                    continue
                seen_ids.add(nid)
                row = store.get_note(conn, nid, user_id)
                if row is None:
                    continue
                note = note_to_dict(row)
                if not _passes_filters(
                    note,
                    norm_tag=norm_tag,
                    note_type=note_type,
                    since_iso=since_iso,
                    until_iso=until_iso,
                ):
                    continue
                vector_hits.append(note)

    like_rows = store.search_notes_filtered(
        conn,
        user_id,
        q,
        limit=capped,
        tag=tag,
        note_type=note_type,
        since_iso=since_iso,
        until_iso=until_iso,
    )
    like_dicts = [note_to_dict(row) for row in like_rows]
    if not vector_hits:
        return like_dicts[:capped]
    seen: set[Any] = set()
    for item in vector_hits:
        try:
            seen.add(item.get("id"))
        except Exception:  # noqa: BLE001, S112 - skip malformed hits
            continue
    merged = list(vector_hits)
    for item in like_dicts:
        try:
            item_id = item.get("id")
        except Exception:  # noqa: BLE001, S112 - skip malformed hits
            continue
        if item_id not in seen:
            merged.append(item)
            seen.add(item_id)
    return merged[:capped]


def format_search_answer(notes: list[dict], query: str) -> str:
    """Format a grounded, user-facing answer from retrieved notes.

    - Zero notes: ``"I couldn't find anything about '<query>' in your saved
      notes."``
    - Otherwise: a header ``"I found N note(s) related to '<query>':"``,
      numbered ``**title**`` + summary lines with ``/note view <id>``
      references, plus exactly one synthesis sentence starting with
      ``"These notes mention "`` built strictly from retrieved summaries
      (no invented facts).
    """
    q = query.strip() if isinstance(query, str) else str(query)
    if not notes:
        return f"I couldn't find anything about '{q}' in your saved notes."

    lines: list[str] = [f"I found {len(notes)} note(s) related to '{q}':"]
    for index, note in enumerate(notes, 1):
        if isinstance(note, dict):
            raw_title = note.get("title")
            raw_summary = note.get("summary")
            raw_id = note.get("id")
        else:
            raw_title = ""
            raw_summary = ""
            raw_id = "?"
        if isinstance(raw_title, str):
            title = raw_title.strip() or "Untitled"
        elif raw_title is None or raw_title == "":
            title = "Untitled"
        else:
            title = str(raw_title).strip() or "Untitled"
        if isinstance(raw_summary, str):
            summary = raw_summary.strip()
        elif raw_summary is None:
            summary = ""
        else:
            summary = str(raw_summary).strip()
        if summary:
            lines.append(f"{index}. **{title}** — {summary}")
        else:
            lines.append(f"{index}. **{title}**")
        raw_tags = note.get("tags") if isinstance(note, dict) else None
        if isinstance(raw_tags, list):
            cleaned_tags = [t.strip() for t in raw_tags if isinstance(t, str) and t.strip()]
            if cleaned_tags:
                lines.append(f"   Tags: {', '.join(cleaned_tags)}")
        raw_created = note.get("created_at") if isinstance(note, dict) else None
        if isinstance(raw_created, str) and raw_created:
            date = raw_created[:10]
        else:
            date = "unknown"
        lines.append(f"   Saved: {date} · `/note view {raw_id}`")

    summaries: list[str] = []
    for note in notes:
        try:
            s = note.get("summary") if isinstance(note, dict) else ""
        except Exception:  # noqa: BLE001, S112 - skip malformed notes
            continue
        if isinstance(s, str) and s.strip():
            cleaned = " ".join(s.strip().split())
            if cleaned:
                summaries.append(cleaned)

    synthesis: str
    if summaries:
        fragments: list[str] = []
        for s in summaries[:3]:
            frag = s[:200].rstrip()
            frag = frag.rstrip(". ").strip()
            if frag:
                fragments.append(frag)
        if fragments:
            joined = " ; ".join(fragments).replace(". ", "; ")
            synthesis = f"These notes mention {joined}."
        else:
            synthesis = f"These notes mention topics related to '{q}'."
    else:
        titles: list[str] = []
        for note in notes:
            try:
                t = note.get("title") if isinstance(note, dict) else ""
            except Exception:  # noqa: BLE001, S112 - skip malformed notes
                continue
            if isinstance(t, str) and t.strip():
                titles.append(" ".join(t.strip().split()))
        if titles:
            frags = [t[:120].rstrip(". ").strip() for t in titles[:3]]
            frags = [f for f in frags if f]
            if frags:
                synthesis = f"These notes mention {'; '.join(frags)}."
            else:
                synthesis = f"These notes mention topics related to '{q}'."
        else:
            synthesis = f"These notes mention topics related to '{q}'."
    lines.append("")
    lines.append(synthesis)
    return "\n".join(lines)
