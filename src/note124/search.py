"""User-scoped semantic + LIKE search for the rebuilt Note124 product.

No knowledge-graph concepts. No cross-user reads: every store call is
scoped with the caller's ``user_id``. No embedding-provider imports here — callers
inject an ``embed_fn`` (e.g. ``functools.partial`` over
``note124.embeddings.embed_text``) so this module stays offline-testable.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from note124 import store
from note124.embeddings import cosine_similarity
from note124.models import note_to_dict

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


def search_notes(
    conn: sqlite3.Connection,
    user_id: str,
    query: str,
    *,
    limit: int = 5,
    embed_fn: Callable[[str], list[float]] | None = None,
) -> list[dict]:
    """User-scoped semantic search with LIKE fallback.

    - Empty/blank query returns ``[]`` without touching the DB or ``embed_fn``.
    - When ``embed_fn`` is provided, the query is embedded and cosine-ranked
      against ``store.get_all_embeddings(conn, user_id)``. The top
      ``limit * 3`` candidates scoring above 0.15 are hydrated via
      ``store.get_note`` (ranked order preserved).
    - LIKE results from ``store.search_notes_like`` are merged in afterwards
      (deduplicated by note id, vector hits first) and the merged list is
      capped at ``limit``.
    - When ``embed_fn`` is ``None``, raises, or returns an unusable vector,
      this falls back to LIKE-only. Embedding failures never raise.
    - Hard DB errors (``sqlite3.Error`` and friends raised by ``store``)
      propagate to the caller.

    Returns:
        A list of :func:`note124.models.note_to_dict` dicts.
    """
    if not isinstance(query, str) or not query.strip():
        return []
    capped = _coerce_limit(limit)
    q = query.strip()

    vector_hits: list[dict] = []
    if embed_fn is not None and callable(embed_fn):
        query_vector: Any = None
        try:
            query_vector = embed_fn(q)
        except Exception:
            query_vector = None
        if _is_valid_vector(query_vector):
            # DB errors below propagate (hard errors); embedding scoring
            # itself cannot raise (cosine_similarity is total).
            pairs = store.get_all_embeddings(conn, user_id)
            scored: list[tuple[float, int]] = []
            for note_id, vec in pairs:
                try:
                    score = cosine_similarity(query_vector, vec)
                except Exception:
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
                vector_hits.append(note_to_dict(row))

    like_rows = store.search_notes_like(conn, user_id, q, limit=capped)
    like_dicts = [note_to_dict(row) for row in like_rows]
    if not vector_hits:
        return like_dicts[:capped]
    seen: set[Any] = set()
    for item in vector_hits:
        try:
            seen.add(item.get("id"))
        except Exception:
            continue
    merged = list(vector_hits)
    for item in like_dicts:
        try:
            item_id = item.get("id")
        except Exception:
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
        except Exception:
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
            except Exception:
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
