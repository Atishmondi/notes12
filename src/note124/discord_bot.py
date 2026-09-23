"""Note124 personal capture bot: DM/mention capture + `/note` slash group + `!note` alias.

Old knowledge-graph code and prefix commands (!notes/!recent/!search/!day/!show) are deleted.
Every DB call is scoped to the invoking Discord user id. Slash replies are ephemeral.
"""

import asyncio
import logging
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

from note124 import capture, digest, errors, scheduler, search, startup, store
from note124.config import default_db_path, resolve_discord_token
from note124.models import (
    MAX_IMAGE_BYTES,
    MAX_SEARCH_QUERY_CHARS,
    MAX_TEXT_CHARS,
    VALID_NOTE_TYPES,
    normalize_tags,
    note_to_dict,
)

logger = logging.getLogger(__name__)
USAGE_MESSAGE = (
    "Send me a note as a DM, mention me with some text, or use `/note` commands. "
    "You can also attach one image (png/jpg/jpeg/webp/gif, up to 20 MB)."
)
SAVE_ERROR_MESSAGE = "⚠️ I couldn't save that — please try again in a moment."
READ_ERROR_MESSAGE = "⚠️ I couldn't load that — please try again."
SETTINGS_ERROR_MESSAGE = "⚠️ I couldn't update settings — please try again."
HISTORY_DISABLED_MESSAGE = "History is not enabled (no database configured)."
SEARCH_USAGE_MESSAGE = "Usage: /note search <query>"
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
_MENTION_RE = re.compile(r"<@!?\d+>\s*")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


@contextmanager
def _db(path: str):
    conn = store.init_db(str(path))
    try:
        yield conn
    finally:
        conn.close()


def _db_call(db_path: str, op: str, *args):
    with _db(db_path) as conn:
        return getattr(store, op)(conn, *args)


def clamp_limit(n: Any, default: int = 5, minimum: int = 1, maximum: int = 10) -> int:
    """Coerce n to int and clamp into [minimum, maximum]; garbage -> default."""
    try:
        return max(minimum, min(maximum, int(n)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


VALID_WHEN_VALUES = ("anytime", "today", "this_week", "this_month")


def validate_note_type_filter(note_type: str | None) -> str | None:
    """Pure validation for `/note search -- type`. Returns error string or None."""
    if note_type is None:
        return None
    if not isinstance(note_type, str):
        valid = ", ".join(sorted(VALID_NOTE_TYPES))
        return f"Invalid type '{note_type}'. Valid types: {valid}."
    stripped = note_type.strip()
    if not stripped:
        return None
    if stripped.lower() not in VALID_NOTE_TYPES:
        valid = ", ".join(sorted(VALID_NOTE_TYPES))
        return f"Invalid type '{note_type}'. Valid types: {valid}."
    return None


def normalize_note_type_filter(note_type: str | None) -> str | None:
    """Normalize a validated type filter to lowercase, or None for no filter."""
    if note_type is None:
        return None
    if not isinstance(note_type, str):
        return None
    stripped = note_type.strip()
    if not stripped:
        return None
    return stripped.lower()


def validate_when_filter(when: str | None) -> str | None:
    """Pure validation for `/note search -- when`. Returns error string or None."""
    if when is None:
        return None
    if not isinstance(when, str):
        return f"Invalid when '{when}'. Valid values: anytime, today, this_week, this_month."
    key = when.strip().lower()
    if key in ("", "anytime"):
        return None
    if key not in ("today", "this_week", "this_month"):
        return f"Invalid when '{when}'. Valid values: anytime, today, this_week, this_month."
    return None


def resolve_when_range(when: str | None) -> tuple[str | None, str | None]:
    """Resolve a `when` preset to (since_iso, until_iso). Raises ValueError on garbage."""
    return search.date_range_for_preset(when, now_iso=None)


def format_tags_list(counts: list[tuple[str, int]]) -> str:
    """Pure render for `/note tags`."""
    if not counts:
        return "No tags yet."
    lines = ["Your tags:"]
    for tag, count in counts:
        try:
            n = int(count)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            n = 0
        lines.append(f"#{tag} — {n} notes")
    return "\n".join(lines)


def format_tag_notes(tag: str, notes: list[dict]) -> str:
    """Pure render for `/note tag`. Header + `#id title (date)` lines."""
    clean = (tag or "").strip()
    if clean.startswith("#"):
        clean = clean[1:].strip()
    if not notes:
        return f"No notes tagged #{clean}."
    lines = [f"Notes tagged #{clean}:"]
    for r in notes:
        if not isinstance(r, dict):
            continue
        nid = r.get("id", "?")
        title_raw = r.get("title")
        if isinstance(title_raw, str):
            title = title_raw.strip() or "Untitled"
        elif title_raw is None or title_raw == "":
            title = "Untitled"
        else:
            title = str(title_raw).strip() or "Untitled"
        created = r.get("created_at")
        date = str(created)[:10] if isinstance(created, str) and created.strip() else "unknown"
        if not date.strip():
            date = "unknown"
        lines.append(f"#{nid} {title} ({date})")
    return "\n".join(lines)


def parse_retag_input(tags: str | None) -> list[str]:
    """Split on commas AND whitespace, then normalize. Pure helper for `/note retag`."""
    if not isinstance(tags, str):
        return []
    parts = re.split(r"[,\s]+", tags.strip())
    cleaned = [p for p in parts if p and p.strip()]
    return normalize_tags(cleaned)


def format_note_view(note: dict) -> str:
    """Clearly sectioned plain-text render for `/note view`. No discord imports."""
    import json

    if not isinstance(note, dict):
        note = {}
    raw_id = note.get("id", "?")
    try:
        nid = str(int(raw_id))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        nid = str(raw_id) if raw_id not in (None, "") else "?"
    title_raw = note.get("title")
    if isinstance(title_raw, str):
        title = title_raw.strip() or "Untitled"
    elif title_raw is None or title_raw == "":
        title = "Untitled"
    else:
        title = str(title_raw).strip() or "Untitled"
    type_raw = note.get("note_type")
    if isinstance(type_raw, str) and type_raw.strip():
        note_type = type_raw.strip()
    elif type_raw is None or type_raw == "":
        note_type = "note"
    else:
        note_type = str(type_raw).strip() or "note"
    created_raw = note.get("created_at")
    if isinstance(created_raw, str) and created_raw.strip():
        date = created_raw.strip()[:10] or "unknown"
    else:
        date = "unknown"
    tags_raw = note.get("tags", [])
    tags_list: list[str] = []
    if isinstance(tags_raw, str):
        try:
            parsed = json.loads(tags_raw) if tags_raw.strip() else []
            if isinstance(parsed, list):
                tags_list = [str(t).strip() for t in parsed if str(t).strip()]
            elif parsed:
                single = str(parsed).strip()
                tags_list = [single] if single else []
        except (ValueError, TypeError):
            single = tags_raw.strip()
            tags_list = [single] if single and "," not in single else []
    elif isinstance(tags_raw, (list, tuple)):
        tags_list = [str(t).strip() for t in tags_raw if str(t).strip()]
    summary_raw = note.get("summary")
    if isinstance(summary_raw, str) and summary_raw.strip():
        summary_text = summary_raw.strip()
    elif summary_raw is None or summary_raw == "":
        summary_text = "_(none)_"
    else:
        try:
            s = str(summary_raw).strip()
            summary_text = s if s else "_(none)_"
        except Exception:  # noqa: BLE001 - never crash on legacy rows
            summary_text = "_(none)_"
    orig_raw = note.get("original_content")
    if isinstance(orig_raw, str):
        orig_text = orig_raw if orig_raw.strip() else "_(empty)_"
    elif orig_raw is None or orig_raw == "":
        orig_text = "_(empty)_"
    else:
        try:
            s = str(orig_raw)
            orig_text = s if s.strip() else "_(empty)_"
        except Exception:  # noqa: BLE001 - never crash on legacy rows
            orig_text = "_(empty)_"
    lines = [
        f"**{title}** _(#{nid})_",
        f"Type: {note_type} · Saved: {date}",
    ]
    if tags_list:
        lines.append(f"Tags: {', '.join(tags_list)}")
    lines.append("")
    lines.append(f"Summary (AI-generated): {summary_text}")
    lines.append("")
    lines.append(f"Original: {orig_text}")
    extracted_raw = note.get("extracted_text")
    if isinstance(extracted_raw, str) and extracted_raw.strip():
        lines.append("")
        lines.append("Transcribed text (AI-generated, not original):")
        lines.append(extracted_raw.strip())
    return "\n".join(lines)


def delete_image_file(images_dir: str | Path | None, image_reference: str | None) -> bool:
    """Best-effort delete of a stored image file. Never raises. True if removed."""
    if images_dir is None:
        return False
    try:
        resolved = resolve_image_path(images_dir, image_reference)
    except Exception:  # noqa: BLE001 - cleanup never breaks replies
        return False
    if resolved is None:
        return False
    try:
        resolved.unlink(missing_ok=True)
        return True
    except Exception:  # noqa: BLE001 - cleanup never breaks replies
        return False


def strip_mention_content(content: str, bot_user: Any = None) -> str:
    text = content or ""
    if bot_user is not None:
        for pat in (f"<@{bot_user.id}>", f"<@!{bot_user.id}>"):
            text = text.replace(pat, "")
    else:
        text = _MENTION_RE.sub("", text)
    return text.strip()


def _first_image_attachment(attachments: Any) -> Any | None:
    for a in attachments or []:
        ct, fn = (
            (getattr(a, "content_type", "") or "").lower(),
            (getattr(a, "filename", "") or "").lower(),
        )
        if ct.startswith("image/") or fn.endswith(_IMAGE_EXTENSIONS):
            return a
    return None


def _guess_mime_type(attachment: Any) -> str:
    ct = (getattr(attachment, "content_type", "") or "").lower().split(";")[0].strip()
    if ct.startswith("image/"):
        return ct
    fn = (getattr(attachment, "filename", "") or "").lower()
    return (
        "image/jpeg"
        if fn.endswith((".jpg", ".jpeg"))
        else "image/webp"
        if fn.endswith(".webp")
        else "image/gif"
        if fn.endswith(".gif")
        else "image/png"
    )


async def _read_image(attachments: Any) -> tuple[bytes | None, str, str | None]:
    att = _first_image_attachment(attachments)
    if att is None:
        return None, "image/png", None
    err = f"Image is too large (limit is {MAX_IMAGE_BYTES} bytes)."
    if int(getattr(att, "size", 0) or 0) > MAX_IMAGE_BYTES:
        return None, "image/png", err
    data = bytes(await att.read())
    return (
        (None, "image/png", err)
        if len(data) > MAX_IMAGE_BYTES
        else (data, _guess_mime_type(att), None)
    )


def _capture_text_blocking(
    *, db_path: str, user_id: str, text: str, process_fn: Any = None, embed_fn: Any = None
) -> dict:
    with _db(db_path) as conn:
        return capture.capture_text(conn, user_id, text, process_fn=process_fn, embed_fn=embed_fn)


def _capture_image_blocking(
    *,
    db_path: str,
    user_id: str,
    image_bytes: bytes,
    text: str = "",
    mime_type: str = "image/png",
    process_fn: Any = None,
    embed_fn: Any = None,
    images_dir: str | Path | None = None,
) -> dict:
    with _db(db_path) as conn:
        return capture.capture_image(
            conn,
            user_id,
            bytes(image_bytes),
            mime_type=mime_type,
            text_hint=text,
            process_fn=process_fn,
            embed_fn=embed_fn,
            images_dir=images_dir,
        )


async def perform_capture(
    *,
    db_path: str | None,
    user_id: str,
    text: str = "",
    image_bytes: bytes | None = None,
    mime_type: str = "image/png",
    process_fn: Any = None,
    embed_fn: Any = None,
    images_dir: str | Path | None = None,
) -> str:
    """Shared capture path for on_message and !note. Returns the reply string."""
    content, has_image = (text or "").strip(), bool(image_bytes)
    if not content and not has_image:
        return USAGE_MESSAGE
    if content and len(content) > MAX_TEXT_CHARS:
        return f"Text is too long ({len(content)} chars; limit is {MAX_TEXT_CHARS}). Please shorten it."
    if has_image and len(image_bytes or b"") > MAX_IMAGE_BYTES:
        return (
            f"Image is too large (limit is {MAX_IMAGE_BYTES} bytes). Please send a smaller image."
        )
    if db_path is None:
        return HISTORY_DISABLED_MESSAGE
    try:
        kw: dict[str, Any] = {
            "db_path": str(db_path),
            "user_id": user_id,
            "process_fn": process_fn,
            "embed_fn": embed_fn,
        }
        if has_image:
            result = await asyncio.to_thread(
                _capture_image_blocking,
                image_bytes=bytes(image_bytes or b""),
                text=content,
                mime_type=mime_type,
                images_dir=images_dir,
                **kw,
            )
        else:
            result = await asyncio.to_thread(_capture_text_blocking, text=content, **kw)
    except Exception:
        logger.exception("capture failed code=%s", errors.ErrorCode.DATABASE_ERROR.value)
        return SAVE_ERROR_MESSAGE
    nid = result.get("note_id") if isinstance(result, dict) else None
    if (
        not isinstance(nid, int) or isinstance(nid, bool) or nid <= 0
    ):  # never claim saved w/o a real id
        return SAVE_ERROR_MESSAGE
    return capture.format_confirmation(result)


def _default_search_embed(text: str) -> list[float]:
    """Production embedding fn for search (lazy import; failures fall back to LIKE)."""
    from note124.embeddings import embed_text

    return embed_text(text)


def _search_blocking(
    db_path: str,
    user_id: str,
    query: str,
    embed_fn: Any,
    *,
    limit: int = 5,
    tag: str | None = None,
    note_type: str | None = None,
    since_iso: str | None = None,
    until_iso: str | None = None,
) -> list:
    """Search notes; best-effort backfills up to 3 missing embeddings as a side effect only."""
    with _db(db_path) as conn:
        results = search.search_notes(
            conn,
            user_id,
            query,
            limit=limit,
            embed_fn=embed_fn or _default_search_embed,
            tag=tag,
            note_type=note_type,
            since_iso=since_iso,
            until_iso=until_iso,
        )
        # Search-triggered backfill runs only as a side effect: never breaks search.
        try:
            capture.backfill_missing_embeddings(
                conn, user_id, embed_fn or _default_search_embed, limit=3
            )
        except Exception:  # noqa: BLE001, S110 - backfill never breaks search
            pass
        return results


def _tags_blocking(db_path: str, user_id: str, limit: int = 20) -> list[tuple[str, int]]:
    with _db(db_path) as conn:
        return list(store.tag_counts(conn, user_id, limit))


def _tag_notes_blocking(db_path: str, user_id: str, tag: str, limit: int = 10) -> list[dict]:
    with _db(db_path) as conn:
        return [note_to_dict(r) for r in store.notes_with_tag(conn, user_id, tag, limit)]


def _retag_blocking(db_path: str, user_id: str, note_id: int, normalized_tags: list[str]) -> str:
    with _db(db_path) as conn:
        row = store.get_note(conn, note_id, user_id)
        if row is None:
            return f"No note #{note_id}."
        ok = store.update_note_tags(conn, note_id, user_id, list(normalized_tags))
        if ok:
            return f"Retagged #{note_id}: " + " ".join(f"#{t}" for t in normalized_tags)
        return READ_ERROR_MESSAGE


def _delete_note_blocking(
    db_path: str,
    user_id: str,
    note_id: int,
    images_dir: str | Path | None = None,
) -> bool:
    with _db(db_path) as conn:
        ref: Any = None
        try:
            row = store.get_note(conn, note_id, user_id)
            if row is not None:
                try:
                    ref = row["image_reference"]
                except (KeyError, IndexError, TypeError):
                    ref = getattr(row, "image_reference", None)
                if isinstance(row, dict):
                    ref = row.get("image_reference")
        except Exception:  # noqa: BLE001 - ref lookup never breaks delete
            ref = None
        ok = bool(store.delete_note(conn, note_id, user_id))
        if ok and images_dir is not None and ref:
            try:
                delete_image_file(images_dir, ref)
            except Exception:  # noqa: BLE001, S110 - cleanup never breaks reply
                pass
        return ok


def _digest_text_blocking(db_path: str, user_id: str) -> str:
    with _db(db_path) as conn:
        return str(digest.build_digest(conn, user_id).get("text") or "")


def _view_row(db_path: str, uid: str, nid: int) -> dict | None:
    row = _db_call(db_path, "get_note", nid, uid)
    return note_to_dict(row) if row is not None else None


def resolve_image_path(images_dir: str | Path | None, image_reference: str | None) -> Path | None:
    """Return the filesystem path for a stored image_reference, or None.

    Returns None unless image_reference is a safe relative path (no leading
    "/", no ".." components, no legacy "mime;Nbytes" marker) that resolves
    to an existing file under images_dir. Traversal is guarded with
    resolve()/is_relative_to().
    """
    if images_dir is None or image_reference is None:
        return None
    ref = str(image_reference or "").strip()
    if not ref:
        return None
    if ";" in ref:
        # Legacy "mime;Nbytes" refs are never files.
        return None
    if ref.startswith(("/", "\\")):
        return None
    try:
        p = Path(ref)
        if p.is_absolute():
            return None
        if ".." in p.parts:
            return None
        base = Path(images_dir).expanduser().resolve()
        candidate = (base / p).resolve()
        try:
            if not candidate.is_relative_to(base):
                return None
        except AttributeError:  # pragma: no cover - Python <3.9 fallback
            try:
                candidate.relative_to(base)
            except ValueError:
                return None
        if not candidate.is_file():
            return None
        return candidate
    except Exception:  # noqa: BLE001 - safe fallback returns None
        return None


def validate_timezone(value: str | None) -> str | None:
    """Return an error string if *value* is not a valid IANA timezone, else None.

    None means "no change requested" and is valid. Pure helper for offline tests.
    """
    if value is None:
        return None
    tz = (value or "").strip()
    if not tz:
        return f"Unknown timezone '{value}'. Use an IANA name like America/New_York, or UTC."
    try:
        ZoneInfo(tz)
    except Exception:  # noqa: BLE001 - any ZoneInfo error means unknown tz
        return f"Unknown timezone '{tz}'. Use an IANA name like America/New_York, or UTC."
    return None


def _format_settings(s: dict) -> str:
    day = int(s.get("digest_day", 0) or 0)
    tz = str(s.get("timezone", "UTC") or "UTC")
    return (
        f"Digest: {'on' if int(s.get('digest_enabled', 1) or 0) else 'off'}\n"
        f"Day: {_DAY_NAMES[day] if 0 <= day <= 6 else day}\nTime: {s.get('digest_time', '09:00')} (UTC)\n"
        f"Timezone: {tz}"
    )


def _settings_error(
    digest_day: int | None, digest_time: str | None, timezone: str | None = None
) -> str | None:
    if digest_day is not None and not 0 <= digest_day <= 6:
        return "digest_day must be 0 (Monday) to 6 (Sunday)."
    if digest_time is not None:
        t = digest_time.strip()
        if not (_TIME_RE.match(t) and int(t[:2]) < 24 and int(t[3:]) < 60):
            return "digest_time must be HH:MM (00:00-23:59)."
    if timezone is not None and (err := validate_timezone(timezone)) is not None:
        return err
    return None


def _due_blocking(db_path: str) -> list[dict]:
    with _db(db_path) as conn:
        return list(scheduler.collect_due_digests(conn))


async def _run_due_digests(bot: commands.Bot, db_path: str | None) -> None:
    if db_path is None:
        return
    try:
        due = await asyncio.to_thread(_due_blocking, str(db_path))
    except Exception:
        logger.exception(
            "digest scheduler query failed code=%s", errors.ErrorCode.SCHEDULER_ERROR.value
        )
        return
    for item in due:  # per-user errors log and continue; never crash the bot
        try:
            uid = str((item or {}).get("user_id") or "")
            built = (item or {}).get("digest") or {}
            if not uid or int(built.get("note_count", 0) or 0) <= 0:
                continue  # empty digests stay unmarked; skip rather than spam nudges hourly
            user = bot.get_user(int(uid)) if uid.isdigit() else None
            if user is None:
                try:
                    user = await bot.fetch_user(int(uid))
                except Exception:  # noqa: BLE001 - lookup failure skips DM
                    user = None
            if user is None:
                logger.warning(
                    "digest: user lookup failed; skipping DM code=%s",
                    errors.ErrorCode.SCHEDULER_ERROR.value,
                )
                continue
            for chunk in digest.split_discord_message(str(built.get("text") or "")):
                if chunk.strip():
                    await user.send(chunk)
        except Exception:
            logger.exception(
                "digest DM failed; continuing code=%s", errors.ErrorCode.SCHEDULER_ERROR.value
            )


async def _digest_loop(bot: commands.Bot, db_path: str | None) -> None:
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            await _run_due_digests(bot, db_path)
        except Exception:
            logger.exception(
                "digest loop iteration failed code=%s", errors.ErrorCode.SCHEDULER_ERROR.value
            )
        await asyncio.sleep(3600)


def create_bot(
    *,
    db_path: str | None = None,
    process_fn: Any = None,
    embed_fn: Any = None,
    images_dir: str | Path | None = None,
) -> commands.Bot:
    """Create the Note124 bot. No network I/O until run. db_path=None disables persistence."""
    if images_dir is None and db_path is not None:
        images_dir = Path(str(db_path)).parent / "images"
    intents = discord.Intents.default()
    intents.message_content = True
    bot = commands.Bot(command_prefix="!", intents=intents)
    note_group = app_commands.Group(name="note", description="Your personal notes")

    async def _answer(interaction: discord.Interaction, fn: Any, render: Any) -> None:
        await interaction.response.defer(ephemeral=True)
        if db_path is None:
            await interaction.followup.send(HISTORY_DISABLED_MESSAGE, ephemeral=True)
            return
        try:
            result = await asyncio.to_thread(fn, str(interaction.user.id))
        except Exception:
            logger.exception("slash command failed code=%s", errors.ErrorCode.DATABASE_ERROR.value)
            await interaction.followup.send(READ_ERROR_MESSAGE, ephemeral=True)
            return
        for chunk in digest.split_discord_message(render(result)):
            if chunk.strip():
                await interaction.followup.send(chunk, ephemeral=True)

    @note_group.command(name="search", description="Search your notes")
    async def note_search(
        interaction: discord.Interaction,
        query: str,
        limit: int = 5,
        tag: str | None = None,
        type: str | None = None,
        when: str | None = None,
    ) -> None:
        q = (query or "").strip()
        if not q:
            await interaction.response.send_message(SEARCH_USAGE_MESSAGE, ephemeral=True)
            return
        if len(q) > MAX_SEARCH_QUERY_CHARS:
            await interaction.response.send_message(
                f"Query is too long ({len(q)} chars; limit is {MAX_SEARCH_QUERY_CHARS}).",
                ephemeral=True,
            )
            return
        if (err := validate_note_type_filter(type)) is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        if (err := validate_when_filter(when)) is not None:
            await interaction.response.send_message(err, ephemeral=True)
            return
        n = clamp_limit(limit)
        note_type_norm = normalize_note_type_filter(type)
        tag_arg = tag.strip() if isinstance(tag, str) and tag.strip() else None
        try:
            since_iso, until_iso = resolve_when_range(when)
        except ValueError:
            await interaction.response.send_message(
                f"Invalid when '{when}'. Valid values: anytime, today, this_week, this_month.",
                ephemeral=True,
            )
            return
        await _answer(
            interaction,
            lambda uid: _search_blocking(
                str(db_path),
                uid,
                q,
                embed_fn,
                limit=n,
                tag=tag_arg,
                note_type=note_type_norm,
                since_iso=since_iso,
                until_iso=until_iso,
            ),
            lambda rows: search.format_search_answer(rows, q),
        )

    @note_group.command(name="tags", description="Show your top tags")
    async def note_tags(interaction: discord.Interaction) -> None:
        await _answer(
            interaction,
            lambda uid: _tags_blocking(str(db_path), uid, 20),
            format_tags_list,
        )

    @note_group.command(name="tag", description="Show notes with a tag")
    async def note_tag(interaction: discord.Interaction, tag: str) -> None:
        t = (tag or "").strip()
        if not t:
            await interaction.response.send_message("Usage: /note tag <tag>", ephemeral=True)
            return
        await _answer(
            interaction,
            lambda uid: _tag_notes_blocking(str(db_path), uid, t, 10),
            lambda rows: format_tag_notes(t, rows),
        )

    @note_group.command(name="recent", description="Show your recent notes")
    async def note_recent(interaction: discord.Interaction, limit: int = 5) -> None:
        n = clamp_limit(limit)
        rows_fn = lambda uid: [
            note_to_dict(r) for r in _db_call(str(db_path), "recent_notes", uid, n)
        ]

        def _render(rows: list) -> str:
            return (
                "No notes yet."
                if not rows
                else "Recent notes:\n"
                + "\n".join(
                    f"#{r.get('id', '?')} {r.get('title') or 'Untitled'} ({str(r.get('created_at', ''))[:10]})"
                    for r in rows
                )
            )

        await _answer(interaction, rows_fn, _render)

    @note_group.command(name="view", description="View one note by id")
    async def note_view(interaction: discord.Interaction, note_id: int) -> None:
        def _render(note: dict | None) -> str:
            if note is None:
                return f"No note #{note_id}."
            return format_note_view(note)

        await interaction.response.defer(ephemeral=True)
        if db_path is None:
            await interaction.followup.send(HISTORY_DISABLED_MESSAGE, ephemeral=True)
            return
        try:
            note = await asyncio.to_thread(
                lambda uid: _view_row(str(db_path), uid, note_id),
                str(interaction.user.id),
            )
        except Exception:
            logger.exception("view failed code=%s", errors.ErrorCode.DATABASE_ERROR.value)
            await interaction.followup.send(READ_ERROR_MESSAGE, ephemeral=True)
            return
        text = _render(note)
        img_path: Path | None = None
        if isinstance(note, dict) and images_dir is not None:
            try:
                img_path = resolve_image_path(images_dir, note.get("image_reference"))  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001 - image is best-effort, text-only fallback
                img_path = None
        chunks = [c for c in digest.split_discord_message(text) if c.strip()]
        if img_path is not None:
            try:
                first, rest = (chunks[0], chunks[1:]) if chunks else (text, [])
                await interaction.followup.send(
                    first, ephemeral=True, file=discord.File(str(img_path))
                )
                for chunk in rest:
                    if chunk.strip():
                        await interaction.followup.send(chunk, ephemeral=True)
                return
            except Exception:
                logger.exception(
                    "view send with image failed code=%s", errors.ErrorCode.DISCORD_ERROR.value
                )
                # Fall through to text-only send.
        for chunk in chunks:
            if chunk.strip():
                await interaction.followup.send(chunk, ephemeral=True)

    @note_group.command(name="delete", description="Delete one note by id")
    async def note_delete(interaction: discord.Interaction, note_id: int) -> None:
        await _answer(
            interaction,
            lambda uid: _delete_note_blocking(str(db_path), uid, note_id, images_dir),
            lambda ok: f"Deleted note #{note_id}." if ok else f"No note #{note_id}.",
        )

    @note_group.command(name="retag", description="Replace a note's tags")
    async def note_retag(interaction: discord.Interaction, note_id: int, tags: str) -> None:
        parsed = parse_retag_input(tags)
        if not parsed:
            await interaction.response.send_message("Provide at least one tag.", ephemeral=True)
            return
        await _answer(
            interaction,
            lambda uid: _retag_blocking(str(db_path), uid, note_id, parsed),
            lambda text: text,
        )

    @note_group.command(name="digest", description="Show this week's digest")
    async def note_digest(interaction: discord.Interaction) -> None:
        await _answer(
            interaction, lambda uid: _digest_text_blocking(str(db_path), uid), lambda t: t
        )

    @note_group.command(name="settings", description="Show or update digest settings")
    async def note_settings(
        interaction: discord.Interaction,
        digest_enabled: bool | None = None,
        digest_day: int | None = None,
        digest_time: str | None = None,
        timezone: str | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        if db_path is None:
            await interaction.followup.send(HISTORY_DISABLED_MESSAGE, ephemeral=True)
            return
        uid = str(interaction.user.id)
        try:
            current = dict(await asyncio.to_thread(_db_call, str(db_path), "get_settings", uid))
        except Exception:
            logger.exception("settings read failed code=%s", errors.ErrorCode.DATABASE_ERROR.value)
            await interaction.followup.send(SETTINGS_ERROR_MESSAGE, ephemeral=True)
            return
        if (
            digest_enabled is None
            and digest_day is None
            and digest_time is None
            and timezone is None
        ):
            await interaction.followup.send(_format_settings(current), ephemeral=True)
            return
        if (err := _settings_error(digest_day, digest_time, timezone)) is not None:
            await interaction.followup.send(err, ephemeral=True)
            return
        fields: dict[str, Any] = {}
        if digest_enabled is not None:
            fields["digest_enabled"] = 1 if digest_enabled else 0
        if digest_day is not None:
            fields["digest_day"] = digest_day
        if digest_time is not None:
            fields["digest_time"] = digest_time.strip()
        if timezone is not None:
            fields["timezone"] = timezone.strip()
        try:
            updated = dict(
                await asyncio.to_thread(_db_call, str(db_path), "update_settings", uid, **fields)
            )
        except Exception:
            logger.exception(
                "settings update failed code=%s", errors.ErrorCode.DATABASE_ERROR.value
            )
            await interaction.followup.send(SETTINGS_ERROR_MESSAGE, ephemeral=True)
            return
        await interaction.followup.send(
            "Updated settings:\n" + _format_settings(updated), ephemeral=True
        )

    bot.tree.add_command(note_group)

    @bot.command(name="note")
    async def note_command(ctx: commands.Context, *, text: str = "") -> None:
        image_bytes, mime, err = await _read_image(getattr(ctx.message, "attachments", None))
        if err:
            await ctx.send(err, allowed_mentions=discord.AllowedMentions.none())
            return
        reply = await perform_capture(
            db_path=db_path,
            user_id=str(ctx.author.id),
            text=text or "",
            image_bytes=image_bytes,
            mime_type=mime,
            process_fn=process_fn,
            embed_fn=embed_fn,
            images_dir=images_dir,
        )
        await ctx.send(reply, allowed_mentions=discord.AllowedMentions.none())

    @bot.event
    async def on_message(message: discord.Message) -> None:
        if getattr(message.author, "bot", False):
            return
        try:
            me, content = bot.user, getattr(message, "content", "") or ""
            mentions = getattr(message, "mentions", None) or []
            mentioned = me is not None and (
                me in mentions or f"<@{me.id}>" in content or f"<@!{me.id}>" in content
            )
            if message.guild is None or mentioned:
                image_bytes, mime, err = await _read_image(getattr(message, "attachments", None))
                if err:
                    await message.channel.send(err)
                    return
                reply = await perform_capture(
                    db_path=db_path,
                    user_id=str(message.author.id),
                    text=strip_mention_content(content, me),
                    image_bytes=image_bytes,
                    mime_type=mime,
                    process_fn=process_fn,
                    embed_fn=embed_fn,
                    images_dir=images_dir,
                )
                try:
                    await message.reply(
                        reply, mention_author=False, allowed_mentions=discord.AllowedMentions.none()
                    )
                except discord.HTTPException:
                    await message.channel.send(reply)
        except Exception:
            logger.exception(
                "on_message handler failed code=%s", errors.ErrorCode.DISCORD_ERROR.value
            )
        finally:
            try:
                await bot.process_commands(message)
            except Exception:
                logger.exception(
                    "process_commands failed code=%s", errors.ErrorCode.DISCORD_ERROR.value
                )

    @bot.event
    async def on_ready() -> None:
        try:
            await bot.tree.sync()
            logger.info("slash commands synced")
        except Exception:
            logger.exception(
                "slash command sync failed code=%s", errors.ErrorCode.DISCORD_ERROR.value
            )
        if not getattr(bot, "_note124_digest_started", False):
            bot._note124_digest_started = True  # type: ignore[attr-defined]
            asyncio.create_task(_digest_loop(bot, db_path))

    return bot


def main() -> None:
    """Entry point: `uv run python -m note124.discord_bot`. Never logs secrets."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    resolved_db = str(default_db_path())  # honors NOTE124_DB_PATH
    resolved_images = Path(resolved_db).parent / "images"
    errors_list, warnings = startup.validate_startup(
        db_path=resolved_db, images_dir=resolved_images
    )
    for w in warnings:
        logging.warning(w)  # noqa: LOG015 - spec requires logging.warning
    for e in errors_list:
        print(e, file=sys.stderr)
    if errors_list:
        sys.exit(2)
    bot = create_bot(db_path=resolved_db, images_dir=resolved_images)
    bot.run(resolve_discord_token())


if __name__ == "__main__":
    main()
