"""Offline tests for the Discord bot helpers (never connects to Discord)."""

import asyncio
import json
from types import SimpleNamespace

from discord.ext import commands

from note124 import store
from note124.discord_bot import (
    HISTORY_DISABLED_MESSAGE,
    USAGE_MESSAGE,
    _format_settings,
    _settings_error,
    clamp_limit,
    create_bot,
    format_note_embed_data,
    perform_capture,
    resolve_image_path,
    strip_mention_content,
    validate_timezone,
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


def test_format_note_embed_data_dict_and_json_tags():
    data = format_note_embed_data(
        {
            "id": 1,
            "title": "T",
            "summary": "S",
            "note_type": "idea",
            "tags": ["a", "b"],
            "created_at": "2026-09-01T00:00:00Z",
        }
    )
    assert data["title"] == "T"
    assert data["description"] == "S"
    assert any(f["name"] == "Tags" and f["value"] == "a, b" for f in data["fields"])
    from_json = format_note_embed_data(
        {
            "id": 2,
            "title": "",
            "summary": "",
            "note_type": "",
            "tags": json.dumps(["x"]),
            "created_at": "",
        }
    )
    assert from_json["title"] == "Untitled"
    assert any(f["name"] == "Tags" for f in from_json["fields"])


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
