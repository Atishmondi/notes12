"""Offline tests for !note persistence integration (Discord layer).

No network, no tokens. Extraction fns are faked; DB is tmp file.
"""

import asyncio
from typing import Any, cast

from note124.discord_bot import create_bot
from note124.schema import Note124Document
from note124.store import get_note, init_db


def make_doc(**over):
    base = {
        "title": "Ancient One",
        "summary": "Ten heroes lore.",
        "map_type": "graph",
        "nodes": [
            {
                "id": "a",
                "label": "Ancient One",
                "type": "character",
                "description": "Mysterious figure.",
            },
            {"id": "b", "label": "Jinzhou", "type": "place", "description": "A city."},
        ],
        "relationships": [
            {"source": "a", "target": "b", "type": "associated_with", "directed": True},
        ],
    }
    base.update(over)
    return Note124Document.model_validate(base)


class FakeMessage:
    def __init__(self, attachments=None):
        self.attachments = attachments or []
        self.id = 111
        author = type("A", (), {"id": 222})()
        guild = type("G", (), {"id": 333})()
        channel = type("C", (), {"id": 444})()
        self.author = author
        self.guild = guild
        self.channel = channel


class FakeCtx:
    def __init__(self, attachments=None):
        self.message = FakeMessage(attachments)
        self.sent: list[str] = []
        self.embeds: list[Any] = []
        self.send_kwargs: list[dict] = []

    async def send(self, content: str | None = None, *, embed: Any = None, **kwargs: Any) -> None:
        self.send_kwargs.append(dict(kwargs))
        if embed is not None:
            self.embeds.append(embed)
        if content is not None:
            self.sent.append(content)


def run(coro):
    return asyncio.run(coro)


def test_note_command_persists_and_links(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="lore about ancient one"))
    assert len(ctx.embeds) == 1
    assert ctx.embeds[0].title == "Ancient One"
    conn = init_db(db)
    try:
        rows = conn.execute("SELECT * FROM notes").fetchall()
        assert len(rows) == 1
        assert rows[0]["original_text"] == "lore about ancient one"
        assert rows[0]["message_id"] == "111"
        concepts = conn.execute("SELECT * FROM concepts").fetchall()
        assert len(concepts) == 2
        links = conn.execute("SELECT * FROM note_concepts").fetchall()
        assert len(links) == 2
        rels = conn.execute("SELECT * FROM concept_relationships").fetchall()
        assert len(rels) == 1
        assert rels[0]["source_note_id"] == rows[0]["id"]
    finally:
        conn.close()


def test_notes_alias_still_works_and_dedupes_by_message(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["notes"].callback)(ctx, text="hello"))
    run(cast(Any, bot.all_commands["notes"].callback)(ctx, text="hello again"))
    conn = init_db(db)
    try:
        n = conn.execute("SELECT COUNT(*) AS c FROM notes").fetchone()["c"]
        assert n == 1  # same message_id deduped
    finally:
        conn.close()


def test_cross_day_linking_reuses_concept(tmp_path):
    from note124.memory import concept_history, get_or_create_concept, ingest_document
    from note124.store import save_note

    db = tmp_path / "n.db"
    conn = init_db(db)
    n1 = save_note(conn, document=make_doc(), created_at="2026-09-16T10:00:00Z")
    ingest_document(conn, n1, make_doc())
    n2 = save_note(conn, document=make_doc(), created_at="2026-09-20T10:00:00Z")
    ingest_document(conn, n2, make_doc())
    hist = concept_history(conn, int(get_or_create_concept(conn, "Ancient One")["id"]))
    assert [int(r["id"]) for r in hist] == [n1, n2]
    conn.close()


def test_extraction_failure_replies_failure_and_persists_nothing(tmp_path):
    db = tmp_path / "n.db"

    def boom(t: str):
        raise RuntimeError("gemini down")

    bot = create_bot(extract_fn=boom, db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="hello"))
    assert ctx.sent and "couldn't extract" in ctx.sent[0]
    conn = init_db(db)
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM notes").fetchone()["c"] == 0
    finally:
        conn.close()


def test_persistence_failure_still_replies_success(tmp_path):
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path="/nonexistent-dir-xyz/n.db")
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="hello"))
    assert len(ctx.embeds) == 1  # user still gets answer


def test_recent_and_search_commands(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="about rover"))
    ctx2 = FakeCtx()
    run(cast(Any, bot.all_commands["recent"].callback)(ctx2, limit=5))
    assert any("Ancient One" in s for s in ctx2.sent)
    ctx3 = FakeCtx()
    run(cast(Any, bot.all_commands["search"].callback)(ctx3, query="Ancient"))
    assert any("Ancient One" in s for s in ctx3.sent)
    # note id round-trips
    note_id = int(ctx.embeds[0].fields[1].value)
    conn = init_db(db)
    try:
        assert get_note(conn, note_id) is not None
    finally:
        conn.close()


# --- AGENT 05 additions (append-only, distinct test_discord_* names) ---


def _assert_all_sends_suppress_mentions(ctx):
    import discord

    assert ctx.send_kwargs, "expected at least one send"
    for kw in ctx.send_kwargs:
        am = kw.get("allowed_mentions")
        assert isinstance(am, discord.AllowedMentions), f"missing AllowedMentions: {kw!r}"
        assert am.everyone is False, f"everyone not suppressed: {am!r}"
        assert am.users is False, f"users not suppressed: {am!r}"
        assert am.roles is False, f"roles not suppressed: {am!r}"


def test_discord_mentions_suppressed_on_note_and_history_sends(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(title="@everyone ping"), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="@everyone hello"))
    _assert_all_sends_suppress_mentions(ctx)
    for ctx2_cmd, kwargs in [
        ("recent", {"limit": 5}),
        ("search", {"query": "@everyone Ancient"}),
        ("day", {"date": "2026-09-16"}),
        ("show", {"note_id": "1"}),
    ]:
        c = FakeCtx()
        run(cast(Any, bot.all_commands[ctx2_cmd].callback)(c, **kwargs))
        _assert_all_sends_suppress_mentions(c)
    # usage + failure paths also suppress
    c = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(c, text="   "))
    _assert_all_sends_suppress_mentions(c)
    assert c.sent and "Usage" in c.sent[0]


def test_discord_mentions_suppressed_on_embed_send(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(title="@here hi"), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="hello"))
    assert len(ctx.embeds) == 1
    assert ctx.send_kwargs and all(kw.get("allowed_mentions") is not None for kw in ctx.send_kwargs)
    _assert_all_sends_suppress_mentions(ctx)


def test_discord_oversize_note_text_rejected_before_extract(tmp_path):
    from note124.extractor import MAX_TEXT_CHARS

    db = tmp_path / "n.db"
    called: list[str] = []

    def fake_extract(t: str):
        called.append(t)
        return make_doc()

    bot = create_bot(extract_fn=fake_extract, db_path=db)
    ctx = FakeCtx()
    big = "x" * (MAX_TEXT_CHARS + 1)
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text=big))
    assert called == []
    assert ctx.embeds == []
    assert ctx.sent and "too long" in ctx.sent[0].lower()
    assert "Usage" in ctx.sent[0]
    _assert_all_sends_suppress_mentions(ctx)
    conn = init_db(db)
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM notes").fetchone()["c"] == 0
    finally:
        conn.close()


def test_discord_oversize_note_text_never_touches_to_thread(tmp_path, monkeypatch):
    from note124.extractor import MAX_TEXT_CHARS

    async def boom_to_thread(*args: Any, **kwargs: Any):
        raise AssertionError("to_thread must not be called for oversize input")

    monkeypatch.setattr(asyncio, "to_thread", boom_to_thread)
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=tmp_path / "n.db")
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="y" * (MAX_TEXT_CHARS + 5)))
    assert ctx.sent and "too long" in ctx.sent[0].lower()


def test_discord_oversize_search_query_rejected(tmp_path):
    from note124.discord_bot import MAX_SEARCH_QUERY_CHARS

    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="about rover"))
    assert len(ctx.embeds) == 1
    ctx2 = FakeCtx()
    run(
        cast(Any, bot.all_commands["search"].callback)(
            ctx2, query="q" * (MAX_SEARCH_QUERY_CHARS + 1)
        )
    )
    assert ctx2.sent and "too long" in ctx2.sent[0].lower()
    assert "Usage" in ctx2.sent[0]
    _assert_all_sends_suppress_mentions(ctx2)


def test_discord_day_happy_path(tmp_path):
    from note124.store import save_note

    db = tmp_path / "n.db"
    conn = init_db(db)
    try:
        save_note(conn, document=make_doc(), created_at="2026-09-10T10:00:00Z")
    finally:
        conn.close()
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["day"].callback)(ctx, date="2026-09-10"))
    assert any("Ancient One" in s for s in ctx.sent)
    assert any("2026-09-10" in s for s in ctx.sent)
    _assert_all_sends_suppress_mentions(ctx)


def test_discord_day_empty(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["day"].callback)(ctx, date="2026-01-01"))
    assert ctx.sent == ["No notes for 2026-01-01."]
    _assert_all_sends_suppress_mentions(ctx)


def test_discord_day_disabled():
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=None)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["day"].callback)(ctx, date="2026-09-10"))
    assert ctx.sent and "not enabled" in ctx.sent[0].lower()
    _assert_all_sends_suppress_mentions(ctx)


def test_discord_day_invalid_usage(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    for bad in ["", "   ", "not-a-date", "2026-13-01", "09-10"]:
        ctx = FakeCtx()
        run(cast(Any, bot.all_commands["day"].callback)(ctx, date=bad))
        assert ctx.sent and "Usage" in ctx.sent[0], bad
        _assert_all_sends_suppress_mentions(ctx)


def test_discord_show_happy_path(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["note"].callback)(ctx, text="about rover"))
    note_id = int(ctx.embeds[0].fields[1].value)
    ctx2 = FakeCtx()
    run(cast(Any, bot.all_commands["show"].callback)(ctx2, note_id=str(note_id)))
    assert any("Ancient One" in s for s in ctx2.sent)
    assert any(str(note_id) in s for s in ctx2.sent)
    _assert_all_sends_suppress_mentions(ctx2)


def test_discord_show_empty(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["show"].callback)(ctx, note_id="999"))
    assert ctx.sent == ["No note #999."]
    _assert_all_sends_suppress_mentions(ctx)


def test_discord_show_disabled():
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=None)
    ctx = FakeCtx()
    run(cast(Any, bot.all_commands["show"].callback)(ctx, note_id="1"))
    assert ctx.sent and "not enabled" in ctx.sent[0].lower()
    _assert_all_sends_suppress_mentions(ctx)


def test_discord_show_invalid_usage(tmp_path):
    db = tmp_path / "n.db"
    bot = create_bot(extract_fn=lambda t: make_doc(), db_path=db)
    for bad in ["", "   ", "abc", "0", "-3"]:
        ctx = FakeCtx()
        run(cast(Any, bot.all_commands["show"].callback)(ctx, note_id=bad))
        assert ctx.sent and "Usage" in ctx.sent[0], bad
        _assert_all_sends_suppress_mentions(ctx)
