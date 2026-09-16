"""Discord bot (V1 text + V2 image + memory persistence).

Flow:
    Discord !note/!notes <text> -> extract_notes(text) [to_thread]
      -> persist source note (SQLite, UTC day) -> memory ingest
      -> Discord embed reply.

    Image attachment present -> image is primary source, text is text_hint.

No Gemini internals, retry logic, JSON parsing, or schema validation here.
Persistence errors never break the user reply: extraction success still
replies even if DB write fails (error is logged server-side only).
"""

import asyncio
import datetime
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands

from note124 import GeminiExtractionError, Note124Document, extract_notes
from note124.extractor import MAX_IMAGE_BYTES, MAX_TEXT_CHARS, extract_notes_from_image

logger = logging.getLogger(__name__)

MAX_SEARCH_QUERY_CHARS = 500

USAGE_MESSAGE = (
    "Please provide some text or attach an image. Usage: !note <text> "
    "(you can also attach an image, optionally with a caption)"
)
FAILURE_MESSAGE = "Sorry, I couldn't extract notes from that text. Please try again later."
SEARCH_USAGE_MESSAGE = "Usage: !search <query>"
DAY_USAGE_MESSAGE = "Usage: !day YYYY-MM-DD"
SHOW_USAGE_MESSAGE = "Usage: !show <note-id>"
HISTORY_DISABLED_MESSAGE = "History is not enabled (no database configured)."
SEARCH_DISABLED_MESSAGE = "Search is not enabled (no database configured)."


def _oversize_note_message(n_chars: int) -> str:
    return (
        f"Text is too long ({n_chars} chars; limit is {MAX_TEXT_CHARS} chars). "
        "Please shorten it. Usage: !note <text>"
    )


def _oversize_search_message(n_chars: int) -> str:
    return (
        f"Query is too long ({n_chars} chars; limit is {MAX_SEARCH_QUERY_CHARS} chars). "
        f"{SEARCH_USAGE_MESSAGE}"
    )


ExtractFn = Callable[[str], Note124Document]
ImageExtractFn = Callable[..., Note124Document]

_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def format_notes_reply(document: Note124Document) -> str:
    """Format a validated document as a compact Discord reply."""
    return f"Title: {document.title}\nSummary: {document.summary}\nMap type: {document.map_type}"


def build_notes_embed(document: Note124Document, note_id: int | None = None) -> discord.Embed:
    """Build a Discord embed for a validated document (title/summary/map type)."""
    embed = discord.Embed(title=document.title, description=document.summary)
    embed.add_field(name="Map type", value=document.map_type, inline=False)
    if note_id is not None:
        embed.add_field(name="Note ID", value=str(note_id), inline=False)
    return embed


def handle_notes_text(text: object, *, extract_fn: ExtractFn = extract_notes) -> str:
    """Offline-testable !note handler: validate input, extract, format.

    Returns a user-facing reply string. Never raises: any extraction failure
    maps to FAILURE_MESSAGE (details stay in server-side logs only).
    """
    if not isinstance(text, str) or not text.strip():
        return USAGE_MESSAGE
    if len(text) > MAX_TEXT_CHARS:
        return _oversize_note_message(len(text))
    try:
        document = extract_fn(text)
    except Exception:
        logger.exception("notes text extraction failed")
        return FAILURE_MESSAGE
    return format_notes_reply(document)


def handle_notes_image(
    image_bytes: object,
    mime_type: str = "image/png",
    text_hint: object = "",
    *,
    extract_fn: ImageExtractFn = extract_notes_from_image,
) -> str:
    """Offline-testable image handler: validate input, extract, format.

    Returns a user-facing reply string. Never raises.
    """
    if not isinstance(image_bytes, (bytes, bytearray)) or len(image_bytes) == 0:
        return USAGE_MESSAGE
    hint = text_hint if isinstance(text_hint, str) else ""
    try:
        document = extract_fn(image_bytes, mime_type=mime_type, text_hint=hint)
    except Exception:
        logger.exception("notes image extraction failed")
        return FAILURE_MESSAGE
    return format_notes_reply(document)


def _first_image_attachment(attachments: Any) -> Any | None:
    """Return the first image attachment, or None.

    Anything without an image content-type/extension is ignored so non-image
    files never reach the extractor.
    """
    for attachment in attachments or []:
        content_type = (getattr(attachment, "content_type", "") or "").lower()
        filename = (getattr(attachment, "filename", "") or "").lower()
        if content_type.startswith("image/") or filename.endswith(_IMAGE_EXTENSIONS):
            return attachment
    return None


def _guess_mime_type(attachment: Any) -> str:
    """Best-effort mime type for an attachment already selected as an image."""
    content_type = (getattr(attachment, "content_type", "") or "").lower().split(";")[0].strip()
    if content_type.startswith("image/"):
        return content_type
    filename = (getattr(attachment, "filename", "") or "").lower()
    if filename.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if filename.endswith(".webp"):
        return "image/webp"
    if filename.endswith(".gif"):
        return "image/gif"
    return "image/png"


def _ctx_metadata(ctx: Any) -> dict[str, str]:
    """Extract author/guild/channel/message ids when available (else '')."""
    msg = getattr(ctx, "message", None)
    author = getattr(msg, "author", None) or getattr(ctx, "author", None)
    guild = getattr(msg, "guild", None) or getattr(ctx, "guild", None)
    channel = getattr(msg, "channel", None) or getattr(ctx, "channel", None)
    return {
        "author_id": str(getattr(author, "id", "") or ""),
        "guild_id": str(getattr(guild, "id", "") or ""),
        "channel_id": str(getattr(channel, "id", "") or ""),
        "message_id": str(getattr(msg, "id", "") or ""),
    }


def persist_document(
    document: Note124Document,
    original_text: str,
    metadata: dict[str, str],
    kind: str,
    db_path: str | Path,
) -> dict[str, int]:
    """Persist + ingest one document. Returns note_id/concept/rel counts.

    Isolated import of store/memory so offline unit tests without DB config
    never pay import cost on the hot path.
    """
    from note124.memory import ingest_document
    from note124.store import init_db, save_note

    conn = init_db(db_path)
    try:
        note_id = save_note(
            conn,
            document=document,
            original_text=original_text,
            guild_id=metadata.get("guild_id", ""),
            channel_id=metadata.get("channel_id", ""),
            message_id=metadata.get("message_id", ""),
            author_id=metadata.get("author_id", ""),
            kind=kind,
        )
        stats = ingest_document(conn, note_id, document)
        return {
            "note_id": note_id,
            "concept_count": int(stats.get("concept_count", 0)),
            "relationship_count": int(stats.get("relationship_count", 0)),
        }
    finally:
        conn.close()


def resolve_discord_token(explicit: str | None = None) -> str:
    """Resolve DISCORD_BOT_TOKEN without ever logging the value."""
    token = (explicit if explicit is not None else os.getenv("DISCORD_BOT_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("DISCORD_BOT_TOKEN is not set. Export it or pass a token explicitly.")
    return token


def _configure_logging() -> None:
    """Ensure timing INFO logs are visible for normal module runs."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )


def create_bot(
    *,
    extract_fn: ExtractFn = extract_notes,
    image_extract_fn: ImageExtractFn = extract_notes_from_image,
    db_path: str | Path | None = None,
) -> commands.Bot:
    """Create the !note/!notes bot. No network I/O until the caller runs it.

    db_path=None disables persistence (legacy offline-test behavior).
    Pass a path (or ':memory:') to enable SQLite persist + memory linking.
    """
    intents = discord.Intents.default()
    intents.message_content = True
    bot = commands.Bot(command_prefix="!", intents=intents)

    async def _run_note(ctx: commands.Context, text: str = "") -> None:
        start = time.perf_counter()
        message = getattr(ctx, "message", None)
        attachment = _first_image_attachment(getattr(message, "attachments", None))
        has_text = isinstance(text, str) and bool(text.strip())
        if attachment is None and not has_text:
            await ctx.send(USAGE_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            total_ms = (time.perf_counter() - start) * 1000
            logger.info("notes timing outcome=empty total_ms=%.1f", total_ms)
            return
        if has_text and len(text) > MAX_TEXT_CHARS:
            await ctx.send(
                _oversize_note_message(len(text)),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            total_ms = (time.perf_counter() - start) * 1000
            logger.info(
                "notes timing outcome=oversize total_ms=%.1f input_chars=%d",
                total_ms,
                len(text),
            )
            return
        input_kind = "image" if attachment is not None else "text"
        dispatch_ms = (time.perf_counter() - start) * 1000
        input_chars = len(text) if has_text else 0
        extract_start = time.perf_counter()
        try:
            if attachment is not None:
                size = getattr(attachment, "size", 0) or 0
                if size > MAX_IMAGE_BYTES:
                    raise GeminiExtractionError(
                        f"image attachment is {size} bytes; limit is {MAX_IMAGE_BYTES}"
                    )
                image_bytes = await attachment.read()
                document = await asyncio.to_thread(
                    image_extract_fn,
                    image_bytes,
                    mime_type=_guess_mime_type(attachment),
                    text_hint=text if has_text else "",
                )
                original_text = text if has_text else ""
            else:
                document = await asyncio.to_thread(extract_fn, text)
                original_text = text
        except Exception:
            logger.exception("notes extraction failed")
            extract_ms = (time.perf_counter() - extract_start) * 1000
            total_ms = (time.perf_counter() - start) * 1000
            await ctx.send(FAILURE_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            logger.info(
                "notes timing outcome=error input_kind=%s dispatch_ms=%.1f extract_ms=%.1f "
                "total_ms=%.1f input_chars=%d",
                input_kind,
                dispatch_ms,
                extract_ms,
                total_ms,
                input_chars,
            )
            return
        extract_ms = (time.perf_counter() - extract_start) * 1000
        # Persistence (best-effort, never breaks user reply).
        note_id: int | None = None
        concept_count = 0
        relationship_count = 0
        db_ms = 0.0
        if db_path is not None:
            db_start = time.perf_counter()
            try:
                stats = await asyncio.to_thread(
                    persist_document,
                    document,
                    original_text,
                    _ctx_metadata(ctx),
                    input_kind,
                    db_path,
                )
                note_id = stats["note_id"]
                concept_count = stats["concept_count"]
                relationship_count = stats["relationship_count"]
            except Exception:
                logger.exception("notes persistence failed")
            finally:
                db_ms = (time.perf_counter() - db_start) * 1000
        respond_start = time.perf_counter()
        try:
            await ctx.send(
                embed=build_notes_embed(document, note_id),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.exception("notes reply send failed")
            await ctx.send(FAILURE_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            total_ms = (time.perf_counter() - start) * 1000
            logger.info(
                "notes timing outcome=error input_kind=%s dispatch_ms=%.1f extract_ms=%.1f "
                "total_ms=%.1f input_chars=%d",
                input_kind,
                dispatch_ms,
                extract_ms,
                total_ms,
                input_chars,
            )
            return
        respond_ms = (time.perf_counter() - respond_start) * 1000
        total_ms = (time.perf_counter() - start) * 1000
        logger.info(
            "notes timing outcome=success input_kind=%s dispatch_ms=%.1f extract_ms=%.1f "
            "respond_ms=%.1f total_ms=%.1f input_chars=%d note_id=%s "
            "concept_count=%d relationship_count=%d db_ms=%.1f",
            input_kind,
            dispatch_ms,
            extract_ms,
            respond_ms,
            total_ms,
            input_chars,
            str(note_id) if note_id is not None else "-",
            concept_count,
            relationship_count,
            db_ms,
        )

    @bot.command(name="note")
    async def note(ctx: commands.Context, *, text: str = "") -> None:
        await _run_note(ctx, text)

    # Legacy alias: original V1 command was !notes (plural). Keep it.
    @bot.command(name="notes")
    async def notes(ctx: commands.Context, *, text: str = "") -> None:
        await _run_note(ctx, text)

    @bot.command(name="recent")
    async def recent(ctx: commands.Context, limit: int = 5) -> None:
        if db_path is None:
            await ctx.send(
                HISTORY_DISABLED_MESSAGE, allowed_mentions=discord.AllowedMentions.none()
            )
            return
        from note124.store import init_db, recent_notes

        def _fetch() -> list[tuple[int, str, str]]:
            conn = init_db(db_path)
            try:
                return [
                    (int(r["id"]), str(r["title"]), str(r["calendar_date"]))
                    for r in recent_notes(conn, limit=max(1, min(limit, 10)))
                ]
            finally:
                conn.close()

        rows = await asyncio.to_thread(_fetch)
        if not rows:
            await ctx.send("No notes yet.", allowed_mentions=discord.AllowedMentions.none())
            return
        lines = [f"#{nid} {title} ({day})" for nid, title, day in rows]
        await ctx.send(
            "Recent notes:\n" + "\n".join(lines),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bot.command(name="search")
    async def search(ctx: commands.Context, *, query: str = "") -> None:
        if db_path is None:
            await ctx.send(SEARCH_DISABLED_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            return
        if not query.strip():
            await ctx.send(SEARCH_USAGE_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            return
        if len(query) > MAX_SEARCH_QUERY_CHARS:
            await ctx.send(
                _oversize_search_message(len(query)),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        from note124.store import init_db, search_notes

        def _fetch() -> list[tuple[int, str]]:
            conn = init_db(db_path)
            try:
                return [(int(r["id"]), str(r["title"])) for r in search_notes(conn, query, limit=5)]
            finally:
                conn.close()

        rows = await asyncio.to_thread(_fetch)
        if not rows:
            await ctx.send(
                f"No matches for '{query[:100]}'.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await ctx.send(
            "Matches:\n" + "\n".join(f"#{nid} {title}" for nid, title in rows),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bot.command(name="day")
    async def day(ctx: commands.Context, *, date: str = "") -> None:
        if db_path is None:
            await ctx.send(
                HISTORY_DISABLED_MESSAGE, allowed_mentions=discord.AllowedMentions.none()
            )
            return
        day_str = (date or "").strip()
        try:
            datetime.date.fromisoformat(day_str)
        except ValueError:
            await ctx.send(DAY_USAGE_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            return
        from note124.store import init_db, notes_for_day

        def _fetch() -> list[tuple[int, str]]:
            conn = init_db(db_path)
            try:
                return [(int(r["id"]), str(r["title"])) for r in notes_for_day(conn, day_str)]
            finally:
                conn.close()

        rows = await asyncio.to_thread(_fetch)
        if not rows:
            await ctx.send(
                f"No notes for {day_str}.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        lines = [f"#{nid} {title}" for nid, title in rows]
        await ctx.send(
            f"Notes for {day_str}:\n" + "\n".join(lines),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bot.command(name="show")
    async def show(ctx: commands.Context, note_id: str = "") -> None:
        if db_path is None:
            await ctx.send(
                HISTORY_DISABLED_MESSAGE, allowed_mentions=discord.AllowedMentions.none()
            )
            return
        raw = str(note_id).strip()
        try:
            nid = int(raw)
        except (TypeError, ValueError):
            await ctx.send(SHOW_USAGE_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            return
        if nid <= 0:
            await ctx.send(SHOW_USAGE_MESSAGE, allowed_mentions=discord.AllowedMentions.none())
            return
        from note124.store import get_note, init_db

        def _fetch() -> tuple[int, str, str, str] | None:
            conn = init_db(db_path)
            try:
                row = get_note(conn, nid)
                if row is None:
                    return None
                return (
                    int(row["id"]),
                    str(row["title"]),
                    str(row["calendar_date"]),
                    str(row["summary"]),
                )
            finally:
                conn.close()

        found = await asyncio.to_thread(_fetch)
        if found is None:
            await ctx.send(f"No note #{nid}.", allowed_mentions=discord.AllowedMentions.none())
            return
        _nid, title, day_str, summary = found
        await ctx.send(
            f"#{_nid} {title} ({day_str})\n{summary}",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    return bot


def main() -> None:
    """Entry point: `uv run python -m note124.discord_bot`."""
    from note124.store import default_db_path

    _configure_logging()
    bot = create_bot(db_path=default_db_path())
    bot.run(resolve_discord_token())


if __name__ == "__main__":
    main()
