"""Capture orchestrator: Capture -> Understand -> Tag -> Store.

Personal Discord capture bot (no graph logic). Each capture runs one AI
Understand+Tag call, one embedding call, then persists via
:mod:`note124.store` (always user-scoped). AI/embedding callables are
injected; defaults import lazily from ``note124.ai`` / ``note124.embeddings``
inside the functions so offline tests never need API keys.

Graceful degradation: AI or embedding failures still save the note with the
original content preserved (LIKE-searchable). Only DB errors propagate --
success is never reported without a real row id. No Discord imports here.

Duplicate handling is conservative: exact ``original_content`` matches only
warn via ``result["duplicate_of"]`` -- never block, merge, or delete.

Filesystem image persistence (``images_dir`` contract for ``capture_image``):
- ``images_dir=None`` (default) preserves legacy behavior exactly: the note's
  ``image_reference`` stays the ``"mime;Nbytes"`` string and no file is
  written. ``result["image_ok"]`` is True when the note row itself is saved.
- When ``images_dir`` is set, after ``save_note`` returns ``note_id`` the raw
  bytes are written to ``<images_dir>/<safe_user>/<note_id>.<ext>`` where
  ``ext`` maps mime -> ext (png/jpg/webp/gif), the parent dir is created with
  mode 0o700 and the file is chmodded 0o600 best-effort (never raises). The
  DB ``image_reference`` is then updated to the portable path relative to
  ``images_dir``: ``"<safe_user>/<note_id>.<ext>"`` (portable if the base
  moves). File-write + ref-update failures never lose the note: the legacy
  reference is kept and ``result["image_ok"]`` is False (True on success).

Path safety: the ``<safe_user>`` component keeps only ``[A-Za-z0-9_-]``
(all other chars, including ``/``, ``\\\\``, ``os.sep`` and ``.``, become
``"_"``), so ``"../"`` traversal can never escape ``images_dir``.
``note_id`` is an int and is always safe.
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from note124.models import (
    MAX_IMAGE_BYTES,
    MAX_TEXT_CHARS,
    SUPPORTED_IMAGE_MIMETYPES,
    AIResult,
    note_to_dict,
)
from note124.store import (
    find_exact_duplicate,
    get_user_tags,
    list_notes_missing_embeddings,
    save_note,
    update_note_embedding,
    update_note_image_reference,
)

# process_fn(text, existing_tags=...) -> AIResult (image: also mime/text_hint)
ProcessFn = Callable[..., AIResult]
EmbedFn = Callable[[str], list[float]]

AI_UNAVAILABLE_NOTE = "_(AI summary unavailable — original saved.)_"


def _default_process_text(text: str, existing_tags: list[str] | None = None) -> AIResult:
    """Default Understand+Tag call for text (lazy import: needs API key)."""
    from note124.ai import process_text

    result = process_text(text, existing_tags=existing_tags or [])
    return result if isinstance(result, AIResult) else AIResult.model_validate(result or {})


def _default_process_image(
    image_bytes: bytes,
    *,
    mime_type: str,
    text_hint: str = "",
    existing_tags: list[str] | None = None,
) -> AIResult:
    """Default Understand+Tag call for images (lazy import: needs API key)."""
    from note124.ai import process_image

    result = process_image(
        image_bytes,
        mime_type=mime_type,
        text_hint=text_hint,
        existing_tags=existing_tags or [],
    )
    return result if isinstance(result, AIResult) else AIResult.model_validate(result or {})


def _default_embed(text: str) -> list[float]:
    """Default embedding call (lazy import: needs API key)."""
    from note124 import embeddings

    searchable = embeddings.searchable_text("", "", text)
    embed = getattr(embeddings, "embed_text", None) or getattr(embeddings, "embed", None)
    if embed is None:
        raise RuntimeError("note124.embeddings has no embed_text/embed function")
    return [float(x) for x in embed(searchable)]


def _best_effort_tags(conn: sqlite3.Connection, user_id: str) -> list[str]:
    """Existing user tags for AI reuse; [] on any error."""
    try:
        return list(get_user_tags(conn, user_id) or [])
    except Exception:  # noqa: BLE001
        return []


def _degraded_title(text: str, fallback: str) -> str:
    stripped = text.strip() if isinstance(text, str) else ""
    return stripped[:60] if stripped else fallback


_IMAGE_EXT_BY_MIME: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}


def _sanitize_user_dir(user_id: str) -> str:
    """Sanitize ``user_id`` for use as a single filesystem path component.

    Rule: keep only ``[A-Za-z0-9_-]``; replace every other char (including
    ``/``, ``\\\\``, ``os.sep`` and ``.``) with ``"_"``. The result never
    contains path separators or ``".."``, so ``"../"`` traversal can never
    escape ``images_dir``. ``note_id`` is an int and is always safe.
    """
    s = user_id.strip() if isinstance(user_id, str) else str(user_id)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", s)
    return safe or "_"


def capture_text(
    conn: sqlite3.Connection,
    user_id: str,
    text: str,
    *,
    process_fn: ProcessFn | None = None,
    embed_fn: EmbedFn | None = None,
    source_url: str = "",
) -> dict[str, Any]:
    """Capture a text note. Returns note_id/title/tags/note_type/ai_ok/embed_ok."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"text is {len(text)} chars; limit is {MAX_TEXT_CHARS}")
    existing_tags = _best_effort_tags(conn, user_id)

    ai_ok = True
    try:
        ai = (process_fn or _default_process_text)(text, existing_tags=existing_tags)
        if not isinstance(ai, AIResult):
            ai = AIResult.model_validate(ai or {})
    except Exception:  # noqa: BLE001
        ai = AIResult(title=text.strip()[:60], summary="", tags=[], note_type="note")
        ai_ok = False

    embed_ok = True
    embedding: list[float] | None
    try:
        embedding = [float(x) for x in (embed_fn or _default_embed)(text)]
    except Exception:  # noqa: BLE001
        embedding = None
        embed_ok = False

    # DB errors propagate: never report success without a real row id.
    # Conservative duplicate check (warn-only): failures never break capture.
    duplicate_of: int | None = None
    try:
        dup = find_exact_duplicate(conn, user_id, text)
        if dup is not None:
            duplicate_of = int(dup["id"])
    except Exception:  # noqa: BLE001
        duplicate_of = None
    note_id = save_note(
        conn,
        user_id=user_id,
        title=ai.title,
        summary=ai.summary,
        original_content=text,
        source_type="text",
        source_url=source_url or "",
        note_type=ai.note_type,
        tags=list(ai.tags),
        embedding=embedding,
    )
    return {
        "note_id": note_id,
        "title": ai.title,
        "tags": list(ai.tags),
        "note_type": ai.note_type,
        "ai_ok": ai_ok,
        "embed_ok": embed_ok,
        "duplicate_of": duplicate_of,
    }


def capture_image(
    conn: sqlite3.Connection,
    user_id: str,
    image_bytes: bytes | bytearray,
    *,
    mime_type: str = "image/png",
    text_hint: str = "",
    process_fn: ProcessFn | None = None,
    embed_fn: EmbedFn | None = None,
    images_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Capture an image note. Same shape as capture_text plus extracted_text/image_ok.

    ``images_dir`` contract (filesystem persistence, user chose filesystem
    over BLOB):

    - ``None`` (default): legacy behavior exactly -- ``image_reference`` stays
      the ``"mime;Nbytes"`` string, no file is written, ``image_ok`` is True.
    - Set: after ``save_note`` returns ``note_id``, write bytes to
      ``<images_dir>/<safe_user>/<note_id>.<ext>`` (ext from mime), mkdir
      parents with mode 0o700, chmod file 0o600 best-effort (never raises),
      then update the DB ``image_reference`` to the portable relative path
      ``"<safe_user>/<note_id>.<ext>"``. File-write + ref-update failures
      keep the legacy reference and set ``image_ok`` to False (True on
      success). ``<safe_user>`` is ``user_id`` sanitized to ``[A-Za-z0-9_-]``.
    """
    if not isinstance(image_bytes, (bytes, bytearray)) or len(image_bytes) == 0:
        raise ValueError("image_bytes must be non-empty bytes")
    mime = mime_type.strip().lower() if isinstance(mime_type, str) else ""
    if mime not in SUPPORTED_IMAGE_MIMETYPES:
        raise ValueError(f"unsupported image mime type: {mime_type!r}")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError(f"image is {len(image_bytes)} bytes; limit is {MAX_IMAGE_BYTES}")
    hint = text_hint if isinstance(text_hint, str) else ""
    original_content = hint if hint.strip() else f"[image: {mime}]"
    image_reference = f"{mime};{len(image_bytes)}bytes"
    existing_tags = _best_effort_tags(conn, user_id)

    ai_ok = True
    try:
        ai = (process_fn or _default_process_image)(
            bytes(image_bytes),
            mime_type=mime,
            text_hint=hint,
            existing_tags=existing_tags,
        )
        if not isinstance(ai, AIResult):
            ai = AIResult.model_validate(ai or {})
    except Exception:  # noqa: BLE001
        ai = AIResult(
            title=_degraded_title(hint, f"Image ({mime})"),
            summary="",
            tags=[],
            note_type="note",
        )
        ai_ok = False

    embed_source = "\n".join(p for p in (ai.extracted_text, hint) if p and p.strip())
    embed_ok = True
    embedding: list[float] | None
    try:
        embedding = [
            float(x) for x in (embed_fn or _default_embed)(embed_source or original_content)
        ]
    except Exception:  # noqa: BLE001
        embedding = None
        embed_ok = False

    # DB errors propagate: never report success without a real row id.
    # Conservative duplicate check (warn-only): only real user-text hints are
    # checked -- "[image: mime]" placeholders would false-positive every
    # hint-less image. Failures never break capture.
    duplicate_of: int | None = None
    if hint.strip():
        try:
            dup = find_exact_duplicate(conn, user_id, original_content)
            if dup is not None:
                duplicate_of = int(dup["id"])
        except Exception:  # noqa: BLE001
            duplicate_of = None
    note_id = save_note(
        conn,
        user_id=user_id,
        title=ai.title,
        summary=ai.summary,
        original_content=original_content,
        source_type="image",
        image_reference=image_reference,
        extracted_text=ai.extracted_text or "",
        note_type=ai.note_type,
        tags=list(ai.tags),
        embedding=embedding,
    )
    image_ok = True
    if images_dir is not None:
        try:
            ext = _IMAGE_EXT_BY_MIME[mime]
            safe_user = _sanitize_user_dir(user_id)
            user_dir = Path(images_dir) / safe_user
            # Mkdir failure must surface as persistence failure (image_ok=False).
            user_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                os.chmod(user_dir, 0o700)
            except OSError:
                pass
            dest = user_dir / f"{note_id}.{ext}"
            dest.write_bytes(bytes(image_bytes))
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
            rel = f"{safe_user}/{note_id}.{ext}"
            update_note_image_reference(conn, note_id, user_id, rel)
        except Exception:  # noqa: BLE001
            image_ok = False
    return {
        "note_id": note_id,
        "title": ai.title,
        "tags": list(ai.tags),
        "note_type": ai.note_type,
        "ai_ok": ai_ok,
        "embed_ok": embed_ok,
        "extracted_text": ai.extracted_text or "",
        "image_ok": image_ok,
        "duplicate_of": duplicate_of,
    }


def backfill_missing_embeddings(
    conn: sqlite3.Connection,
    user_id: str,
    embed_fn: EmbedFn,
    *,
    limit: int = 20,
) -> int:
    """Embed notes missing embeddings for one user. Returns count newly stored.

    For each row from ``store.list_notes_missing_embeddings`` (limit clamped
    1..200): build text via ``embeddings.searchable_text`` (imported lazily so
    offline tests need no keys), skip blank text, embed via ``embed_fn``
    (failures skipped, never raise), then ``store.update_note_embedding``.
    ``sqlite3.Error`` (and invalid user/limit) propagates; embed failures
    never raise.
    """
    limit_int = max(1, min(int(limit), 200))
    from note124 import embeddings as _embeddings

    rows = list_notes_missing_embeddings(conn, user_id, limit_int)
    count = 0
    for row in rows:
        d = note_to_dict(row)
        tags_raw = d.get("tags") or ()
        tags_arg = tuple(tags_raw) if isinstance(tags_raw, (list, tuple)) else ()
        try:
            text = _embeddings.searchable_text(
                d.get("title") or "",
                d.get("summary") or "",
                d.get("original_content") or "",
                d.get("extracted_text") or "",
                tags=tags_arg,
            )
        except Exception:  # noqa: BLE001, S112
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            vec = [float(x) for x in embed_fn(text)]
        except Exception:  # noqa: BLE001, S112
            continue
        if update_note_embedding(conn, int(row["id"]), user_id, vec):
            count += 1
    return count


def format_confirmation(result: dict) -> str:
    """Format a capture result dict as a short Discord-ready confirmation."""
    title = result.get("title", "")
    tags = result.get("tags") or []
    lines = ["✅ Saved", "", f"**{title}**"]
    if tags:
        lines += ["", " ".join(f"#{t}" for t in tags)]
    lines += ["", f"`/note view {result.get('note_id')}`"]
    if not result.get("ai_ok", True):
        lines.append(AI_UNAVAILABLE_NOTE)
    dup = result.get("duplicate_of")
    if isinstance(dup, int) and not isinstance(dup, bool) and dup > 0:
        lines.append(f"Possible duplicate of #{dup} — delete one if it was accidental.")
    return "\n".join(lines)
