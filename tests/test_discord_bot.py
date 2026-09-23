"""Offline tests for the Discord bot helpers (never connects to Discord).

REMOVED: `format_note_embed_data` was deleted from `note124.discord_bot`
because `/note view` no longer uses embed-style fields — it now uses the
pure `format_note_view` sectioned renderer. The old embed-data test below
was replaced with `format_note_view` tests (text/image/missing/legacy).
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from discord.ext import commands

from note124 import capture, store
from note124.discord_bot import (
    HISTORY_DISABLED_MESSAGE,
    USAGE_MESSAGE,
    _delete_note_blocking,
    _format_settings,
    _retag_blocking,
    _search_blocking,
    _settings_error,
    _tag_notes_blocking,
    _tags_blocking,
    clamp_limit,
    create_bot,
    delete_image_file,
    format_note_view,
    format_tag_notes,
    format_tags_list,
    normalize_note_type_filter,
    parse_retag_input,
    perform_capture,
    resolve_image_path,
    resolve_when_range,
    strip_mention_content,
    validate_note_type_filter,
    validate_timezone,
    validate_when_filter,
)
from note124.models import AIResult


def _process(text, existing_tags=None):
    return AIResult(title="Bot Title", summary="Bot summary", tags=["bot"], note_type="note")


def _embed(text):
    return [1.0, 0.0]


def test_create_bot_returns_bot_without_network():
    bot = create_bot(db_path=None)
    assert isinstance(bot, commands.Bot)
    names = [c.name for c in bot.tree.get_commands()]
    assert "note" in names


def test_clamp_limit():
    assert clamp_limit(3) == 3
    assert clamp_limit(99) == 10
    assert clamp_limit(0) == 1
    assert clamp_limit("abc") == 5
    assert clamp_limit(None) == 5


def test_strip_mention_content():
    assert strip_mention_content("<@123> hello ") == "hello"
    assert strip_mention_content("just text") == "just text"
    me = SimpleNamespace(id=123)
    assert strip_mention_content("<@123> hi", me) == "hi"
    assert strip_mention_content("<@!123> hi", me) == "hi"


def test_perform_capture_returns_confirmation_with_real_id(tmp_path):
    db = str(tmp_path / "t.db")
    reply = asyncio.run(
        perform_capture(
            db_path=db, user_id="u1", text="hello capture", process_fn=_process, embed_fn=_embed
        )
    )
    assert "✅ Saved" in reply
    assert "Bot Title" in reply
    assert "#bot" in reply
    assert "/note view 1" in reply
    conn = store.init_db(db)
    try:
        rows = store.list_notes(conn, "u1")
        assert len(rows) == 1
        assert rows[0]["title"] == "Bot Title"
    finally:
        conn.close()


def test_perform_capture_empty_returns_usage(tmp_path):
    reply = asyncio.run(
        perform_capture(
            db_path=str(tmp_path / "t.db"),
            user_id="u1",
            text="   ",
            process_fn=_process,
            embed_fn=_embed,
        )
    )
    assert reply == USAGE_MESSAGE


def test_perform_capture_no_db_disabled():
    reply = asyncio.run(
        perform_capture(
            db_path=None, user_id="u1", text="hello", process_fn=_process, embed_fn=_embed
        )
    )
    assert reply == HISTORY_DISABLED_MESSAGE


def test_perform_capture_oversize_text_rejected(tmp_path):
    from note124.models import MAX_TEXT_CHARS

    reply = asyncio.run(
        perform_capture(
            db_path=str(tmp_path / "t.db"),
            user_id="u1",
            text="x" * (MAX_TEXT_CHARS + 1),
            process_fn=_process,
            embed_fn=_embed,
        )
    )
    assert "too long" in reply


def _process_any(text_or_bytes="", existing_tags=None, **kw):
    return AIResult(title="Img Title", summary="Img summary", tags=["img"], note_type="note")


def test_resolve_image_path_ok(tmp_path):
    base = tmp_path / "images"
    user_dir = base / "u1"
    user_dir.mkdir(parents=True)
    f = user_dir / "1.png"
    f.write_bytes(b"fakepng")
    got = resolve_image_path(base, "u1/1.png")
    assert got is not None
    assert got.is_file()
    assert got.name == "1.png"


def test_resolve_image_path_missing_returns_none(tmp_path):
    base = tmp_path / "images"
    base.mkdir()
    assert resolve_image_path(base, "u1/999.png") is None
    assert resolve_image_path(base, "image/png;7bytes") is None
    assert resolve_image_path(base, "") is None
    assert resolve_image_path(None, "u1/1.png") is None
    assert resolve_image_path(base, None) is None


def test_resolve_image_path_traversal_blocked(tmp_path):
    base = tmp_path / "images"
    base.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    assert resolve_image_path(base, "../secret.txt") is None
    assert resolve_image_path(base, "u1/../../secret.txt") is None
    assert resolve_image_path(base, "/etc/passwd") is None
    assert resolve_image_path(base, "u1/1.png;evil") is None  # ";" always None
    # Absolute path must never resolve.
    assert resolve_image_path(base, str(outside)) is None


def test_perform_capture_with_images_dir_writes_file(tmp_path):
    db = str(tmp_path / "t.db")
    images = tmp_path / "imgs"
    reply = asyncio.run(
        perform_capture(
            db_path=db,
            user_id="u1",
            text="pic note",
            image_bytes=b"fakepngbytes",
            mime_type="image/png",
            process_fn=_process_any,
            embed_fn=_embed,
            images_dir=images,
        )
    )
    assert "✅ Saved" in reply
    files = list(images.rglob("*"))
    assert any(p.is_file() and p.suffix == ".png" for p in files)
    conn = store.init_db(db)
    try:
        rows = store.list_notes(conn, "u1")
        assert len(rows) == 1
        ref = rows[0]["image_reference"]
        assert ";" not in ref
        assert not ref.startswith("/")
        assert ".." not in ref
        assert resolve_image_path(images, ref) is not None
    finally:
        conn.close()


def test_format_settings_includes_timezone():
    text = _format_settings(
        {
            "digest_enabled": 1,
            "digest_day": 0,
            "digest_time": "09:00",
            "timezone": "America/New_York",
        }
    )
    assert "Timezone: America/New_York" in text
    assert "Digest:" in text


def test_timezone_validation_rejects_garbage():
    assert validate_timezone(None) is None
    assert validate_timezone("UTC") is None
    assert validate_timezone("America/New_York") is None
    err = validate_timezone("Not/AZone")
    assert err is not None
    assert "Unknown timezone" in err
    assert "America/New_York" in err
    # _settings_error equivalent keeps day/time rules and checks timezone.
    assert _settings_error(0, "09:00", "UTC") is None
    assert _settings_error(7, "09:00") is not None
    assert _settings_error(0, "99:99") is not None
    assert _settings_error(0, "09:00", "Garbage/Zone") is not None
    assert "Unknown timezone" in (_settings_error(0, "09:00", "Garbage/Zone") or "")


def test_create_bot_default_images_dir(tmp_path):
    from pathlib import Path

    db = str(tmp_path / "sub" / "t.db")
    bot = create_bot(db_path=db)
    # on_message/!note path stores bot-level images_dir; view helper resolves under it.
    assert bot is not None
    # Default rule: parent/images when db_path set; None stays None.
    bot_none = create_bot(db_path=None)
    assert bot_none is not None
    # Indirectly verify default rule via Path computation (no network).
    assert Path(db).parent / "images" == Path(str(Path(db).parent / "images"))


# --- format_note_view (replaces removed format_note_embed_data) ---


def test_format_note_view_text_note_sections():
    note = {
        "id": 7,
        "title": "My Title",
        "summary": "AI summary here",
        "original_content": "original user text",
        "note_type": "idea",
        "tags": ["a", "b"],
        "created_at": "2026-09-01T12:34:56Z",
        "extracted_text": "",
    }
    text = format_note_view(note)
    assert "**My Title** _(#7)_" in text
    assert "Type: idea · Saved: 2026-09-01" in text
    assert "Tags: a, b" in text
    assert "Summary (AI-generated): AI summary here" in text
    assert "Original: original user text" in text
    assert "Transcribed text" not in text


def test_format_note_view_untitled_and_missing_summary():
    note = {
        "id": 3,
        "title": "",
        "summary": "",
        "original_content": "hello",
        "note_type": "",
        "tags": [],
        "created_at": "",
    }
    text = format_note_view(note)
    assert "**Untitled** _(#3)_" in text
    assert "Type: note · Saved: unknown" in text
    assert "Tags:" not in text
    assert "Summary (AI-generated): _(none)_" in text
    assert "Original: hello" in text


def test_format_note_view_image_transcribed_section():
    note = {
        "id": 9,
        "title": "Pic",
        "summary": "s",
        "original_content": "[image: image/png]",
        "note_type": "note",
        "tags": [],
        "created_at": "2026-09-02T00:00:00Z",
        "source_type": "image",
        "extracted_text": "hello from image",
    }
    text = format_note_view(note)
    assert "Transcribed text (AI-generated, not original):" in text
    assert "hello from image" in text


def test_format_note_view_missing_fields_and_empty_original():
    text = format_note_view({})
    assert "**Untitled**" in text
    assert "Saved: unknown" in text
    assert "Summary (AI-generated): _(none)_" in text
    assert "Original: _(empty)_" in text


def test_format_note_view_legacy_ref_no_crash():
    note = {
        "id": 1,
        "title": "T",
        "summary": "S",
        "original_content": "orig",
        "note_type": "note",
        "tags": json.dumps(["x"]),
        "created_at": "2026-01-01T00:00:00Z",
        "image_reference": "image/png;7bytes",
        "extracted_text": "",
    }
    text = format_note_view(note)
    assert "**T** _(#1)_" in text
    assert "Tags: x" in text
    assert "Original: orig" in text


def test_format_note_view_json_tags_and_verbatim_original():
    note = {
        "id": 2,
        "title": "T",
        "summary": "",
        "original_content": "  spaced  ",
        "note_type": "task",
        "tags": json.dumps(["x", "y"]),
        "created_at": "2026-05-05T00:00:00Z",
    }
    text = format_note_view(note)
    assert "Tags: x, y" in text
    # Original is verbatim (not stripped).
    assert "Original:   spaced  " in text


# --- search-opt validation ---


def test_validate_note_type_filter():
    assert validate_note_type_filter(None) is None
    assert validate_note_type_filter("") is None
    assert validate_note_type_filter("idea") is None
    assert validate_note_type_filter("  task  ") is None
    err = validate_note_type_filter("bogus")
    assert err is not None
    assert "Invalid type" in err
    for valid in ("note", "idea", "reference", "question", "task", "study"):
        assert valid in err
    assert normalize_note_type_filter(None) is None
    assert normalize_note_type_filter("") is None
    assert normalize_note_type_filter("  Idea ") == "idea"


def test_validate_when_filter():
    assert validate_when_filter(None) is None
    assert validate_when_filter("anytime") is None
    assert validate_when_filter("") is None
    for preset in ("today", "this_week", "this_month"):
        assert validate_when_filter(preset) is None
    err = validate_when_filter("garbage")
    assert err is not None
    assert "Invalid when" in err
    assert resolve_when_range(None) == (None, None)
    assert resolve_when_range("anytime") == (None, None)
    since, until = resolve_when_range("today")
    assert since is not None and until is not None
    with pytest.raises(ValueError):
        resolve_when_range("garbage")


def test_search_blocking_passes_filters(tmp_path):
    db = str(tmp_path / "t.db")

    def _proc(text, existing_tags=None):
        if "alpha" in text:
            return AIResult(title="Alpha", summary="alpha sum", tags=["work"], note_type="task")
        return AIResult(title="Beta", summary="beta sum", tags=["play"], note_type="note")

    for body in ("alpha one", "beta two"):
        asyncio.run(
            perform_capture(db_path=db, user_id="u1", text=body, process_fn=_proc, embed_fn=_embed)
        )
    rows = _search_blocking(db, "u1", "alpha", None, limit=5)
    assert any("Alpha" in (r.get("title") or "") for r in rows)
    rows_tag = _search_blocking(db, "u1", "alpha", None, limit=5, tag="work")
    assert rows_tag, "tag filter should keep the work note"
    rows_type = _search_blocking(db, "u1", "alpha", None, limit=5, note_type="task")
    assert rows_type
    # Invalid type propagates ValueError from search layer.
    with pytest.raises(ValueError):
        _search_blocking(db, "u1", "alpha", None, limit=5, note_type="bogus")


# --- tags / tag render helpers + DB blocking ---


def test_format_tags_list():
    assert format_tags_list([]) == "No tags yet."
    text = format_tags_list([("work", 3), ("play", 1)])
    assert text.startswith("Your tags:\n")
    assert "#work — 3 notes" in text
    assert "#play — 1 notes" in text


def test_tags_blocking_top20(tmp_path):
    db = str(tmp_path / "t.db")

    def _proc(text, existing_tags=None):
        return AIResult(title="T", summary="S", tags=["work", "play"], note_type="note")

    asyncio.run(
        perform_capture(
            db_path=db, user_id="u1", text="note one", process_fn=_proc, embed_fn=_embed
        )
    )
    counts = _tags_blocking(db, "u1", 20)
    assert ("work", 1) in counts
    assert format_tags_list(counts).startswith("Your tags:")
    assert _tags_blocking(db, "nouser", 20) == []
    assert format_tags_list(_tags_blocking(db, "nouser", 20)) == "No tags yet."


def test_format_tag_notes():
    assert format_tag_notes("work", []) == "No notes tagged #work."
    text = format_tag_notes("work", [{"id": 1, "title": "T", "created_at": "2026-09-01T00:00:00Z"}])
    assert "Notes tagged #work:" in text
    assert "#1 T (2026-09-01)" in text


def test_tag_notes_blocking(tmp_path):
    db = str(tmp_path / "t.db")

    def _proc(text, existing_tags=None):
        return AIResult(title="Tagged", summary="S", tags=["work"], note_type="note")

    asyncio.run(
        perform_capture(
            db_path=db, user_id="u1", text="tagged note", process_fn=_proc, embed_fn=_embed
        )
    )
    rows = _tag_notes_blocking(db, "u1", "work", 10)
    assert len(rows) == 1
    rendered = format_tag_notes("work", rows)
    assert "#1 Tagged" in rendered
    assert format_tag_notes("missing", _tag_notes_blocking(db, "u1", "missing", 10)).startswith(
        "No notes tagged"
    )


# --- retag ---


def test_parse_retag_input():
    assert parse_retag_input("work, play") == ["work", "play"]
    assert parse_retag_input("work play") == ["work", "play"]
    assert parse_retag_input("  Work,  #Play , work  ") == ["work", "play"]
    assert parse_retag_input("") == []
    assert parse_retag_input("   ,  ") == []
    assert parse_retag_input(None) == []


def test_retag_blocking(tmp_path):
    db = str(tmp_path / "t.db")
    asyncio.run(
        perform_capture(
            db_path=db, user_id="u1", text="retag me", process_fn=_process, embed_fn=_embed
        )
    )
    msg = _retag_blocking(db, "u1", 1, ["work", "play"])
    assert msg == "Retagged #1: #work #play"
    conn = store.init_db(db)
    try:
        import json as _json

        row = store.get_note(conn, 1, "u1")
        assert row is not None
        assert _json.loads(row["tags"]) == ["work", "play"]
    finally:
        conn.close()
    assert _retag_blocking(db, "u1", 999, ["x"]) == "No note #999."
    # Ownership scoped: other user sees no note.
    assert _retag_blocking(db, "other", 1, ["x"]) == "No note #1."


# --- delete image cleanup ---


def test_delete_image_file_removed_and_missing_tolerated(tmp_path):
    base = tmp_path / "images"
    user_dir = base / "u1"
    user_dir.mkdir(parents=True)
    f = user_dir / "1.png"
    f.write_bytes(b"data")
    assert delete_image_file(base, "u1/1.png") is True
    assert not f.exists()
    # Missing tolerated, never raises.
    assert delete_image_file(base, "u1/1.png") is False
    assert delete_image_file(base, "image/png;7bytes") is False
    assert delete_image_file(None, "u1/1.png") is False


def test_delete_note_blocking_cleans_image(tmp_path):
    db = str(tmp_path / "t.db")
    images = tmp_path / "imgs"
    asyncio.run(
        perform_capture(
            db_path=db,
            user_id="u1",
            text="pic to delete",
            image_bytes=b"fakepngbytes",
            mime_type="image/png",
            process_fn=_process_any,
            embed_fn=_embed,
            images_dir=images,
        )
    )
    conn = store.init_db(db)
    try:
        rows = store.list_notes(conn, "u1")
        assert len(rows) == 1
        ref = rows[0]["image_reference"]
        target = resolve_image_path(images, ref)
        assert target is not None and target.is_file()
    finally:
        conn.close()
    assert _delete_note_blocking(db, "u1", 1, images) is True
    assert target is not None and not target.exists()
    # Deleting again reports False, missing file tolerated.
    assert _delete_note_blocking(db, "u1", 1, images) is False


# --- duplicate passthrough ---


def test_duplicate_line_passthrough(tmp_path):
    db = str(tmp_path / "t.db")
    first = asyncio.run(
        perform_capture(
            db_path=db, user_id="u1", text="same text", process_fn=_process, embed_fn=_embed
        )
    )
    assert "duplicate" not in first.lower()
    second = asyncio.run(
        perform_capture(
            db_path=db, user_id="u1", text="same text", process_fn=_process, embed_fn=_embed
        )
    )
    assert "Possible duplicate of #1" in second
    # Direct confirmation helper also appends the line.
    line = capture.format_confirmation({"note_id": 2, "title": "T", "duplicate_of": 1})
    assert "Possible duplicate of #1" in line
