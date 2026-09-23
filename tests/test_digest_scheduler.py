"""Offline tests for weekly digest building and scheduling."""

import pytest

from note124 import scheduler, store
from note124.digest import build_digest, split_discord_message

NOW = "2026-09-23T12:00:00Z"
START = "2026-09-16T12:00:00Z"


@pytest.fixture()
def conn():
    c = store.init_db(":memory:")
    try:
        yield c
    finally:
        c.close()


def _seed_week(conn, user="u1"):
    store.save_note(
        conn,
        user_id=user,
        original_content="w1",
        title="Work One",
        summary="Did alpha.",
        tags=["work"],
        created_at="2026-09-17T10:00:00Z",
    )
    store.save_note(
        conn,
        user_id=user,
        original_content="w2",
        title="Work Two",
        summary="Did beta.",
        tags=["work"],
        created_at="2026-09-18T10:00:00Z",
    )
    store.save_note(
        conn,
        user_id=user,
        original_content="w3",
        title="Work Three",
        summary="Did gamma.",
        tags=["work"],
        created_at="2026-09-20T10:00:00Z",
    )
    store.save_note(
        conn,
        user_id=user,
        original_content="p1",
        title="Play One",
        summary="Played chess.",
        tags=["play"],
        created_at="2026-09-19T10:00:00Z",
    )
    store.save_note(
        conn,
        user_id=user,
        original_content="q1",
        title="Why is the sky blue?",
        summary="Open physics question.",
        tags=["work"],
        note_type="question",
        created_at="2026-09-21T10:00:00Z",
    )
    # outside the window: must be excluded
    store.save_note(
        conn,
        user_id=user,
        original_content="old",
        title="Ancient",
        tags=["work"],
        created_at="2026-08-01T10:00:00Z",
    )


def test_build_digest_groups_by_primary_tag_ordered_by_size(conn):
    _seed_week(conn)
    d = build_digest(conn, "u1", start_iso=START, end_iso=NOW)
    assert d["note_count"] == 5
    assert d["groups"][0]["tag"] == "work"
    assert d["groups"][0]["count"] == 4
    assert d["groups"][1]["tag"] == "play"
    assert "Ancient" not in d["text"]
    for title in ("Work One", "Work Two", "Work Three", "Play One"):
        assert title in d["text"]


def test_build_digest_questions_section_and_footer(conn):
    _seed_week(conn)
    d = build_digest(conn, "u1", start_iso=START, end_iso=NOW)
    assert d["questions"] == [{"id": 5, "title": "Why is the sky blue?"}]
    assert "QUESTIONS TO REVISIT" in d["text"]
    assert "Why is the sky blue?" in d["text"]
    assert "• Why is the sky blue? (#5)" in d["text"]
    assert "5 notes · 2 topics" in d["text"]


def test_build_digest_honest_text_no_invented_relations(conn):
    _seed_week(conn)
    d = build_digest(conn, "u1", start_iso=START, end_iso=NOW)
    lowered = d["text"].lower()
    for invented in ("because", "led to", "caused by", "therefore", "insight"):
        assert invented not in lowered


def test_build_digest_empty_week(conn):
    d = build_digest(conn, "ghost", start_iso=START, end_iso=NOW)
    assert d["note_count"] == 0
    assert d["groups"] == []
    assert "didn't save any notes" in d["text"]
    assert "0 notes · 0 topics" in d["text"]


def test_digest_items_carry_ids(conn):
    _seed_week(conn)
    d = build_digest(conn, "u1", start_iso=START, end_iso=NOW)
    # every rendered group bullet carries its note id
    for g in d["groups"]:
        for item in g["notes"]:
            title = item["title"] or "(untitled)"
            assert f"• {title} (#{item['id']})" in d["text"]
    # every rendered question line carries its note id
    assert len(d["questions"]) == 1
    for q in d["questions"]:
        assert set(q.keys()) == {"id", "title"}
        assert isinstance(q["id"], int)
        assert f"• {q['title']} (#{q['id']})" in d["text"]
    # empty week unchanged: no ids, same frozen text
    e = build_digest(conn, "ghost", start_iso=START, end_iso=NOW)
    assert e["questions"] == []
    assert "(#" not in e["text"]
    assert "didn't save any notes" in e["text"]
    assert "0 notes · 0 topics" in e["text"]


def test_split_discord_message_chunk_limits():
    long_line = "x" * 2500
    chunks = split_discord_message(long_line, limit=2000)
    assert all(len(c) <= 2000 for c in chunks)
    assert "".join(chunks) == long_line
    multi = "\n".join(["y" * 100] * 30)
    chunks = split_discord_message(multi, limit=2000)
    assert all(len(c) <= 2000 for c in chunks)
    assert "\n".join(chunks) == multi
    assert split_discord_message("short", limit=2000) == ["short"]


MON_0930 = "2026-09-21T09:30:00Z"  # Mon, just after default Mon 09:00 UTC slot
MON_0900 = "2026-09-21T09:00:00Z"  # Mon, exactly the default UTC slot


def test_is_digest_due_never_sent(conn):
    store.save_note(conn, user_id="u1", original_content="n", title="N")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is True


def test_is_digest_due_disabled(conn):
    store.save_note(conn, user_id="u1", original_content="n", title="N")
    store.update_settings(conn, "u1", digest_enabled=0)
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False  # never sent but off
    store.set_digest_state(conn, "u1", "2026-01-01T00:00:00Z")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False  # stale but off


def test_is_digest_due_just_after_occurrence_then_marked(conn):
    store.save_note(conn, user_id="u1", original_content="n", title="N")
    assert scheduler.is_digest_due(conn, "u1", now_iso=MON_0930) is True
    scheduler.mark_digest_sent(conn, "u1", now_iso=MON_0930)
    assert scheduler.is_digest_due(conn, "u1", now_iso=MON_0930) is False


def test_is_digest_due_mid_week_before_next_occurrence(conn):
    scheduler.mark_digest_sent(conn, "u1", now_iso=MON_0930)
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False  # Wed, next slot Mon
    store.set_digest_state(conn, "u1", MON_0900)  # sent exactly at last slot
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False
    store.set_digest_state(conn, "u1", "2026-01-01T00:00:00Z")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is True  # stale


def test_is_digest_due_same_day_before_slot_uses_last_week(conn):
    # Sent late Sunday after last Monday's slot; Monday 08:00 UTC is before
    # today's 09:00 slot, so the occurrence is still last Monday -> not due.
    store.set_digest_state(conn, "u1", "2026-09-27T12:00:00Z")
    assert scheduler.is_digest_due(conn, "u1", now_iso="2026-09-28T08:00:00Z") is False
    # After today's slot passes, the same last-send is older -> due.
    assert scheduler.is_digest_due(conn, "u1", now_iso="2026-09-28T09:30:00Z") is True


def test_is_digest_due_custom_timezone_respected(conn):
    store.update_settings(conn, "u1", digest_day=0, digest_time="09:00", timezone="Asia/Tokyo")
    # Mon 2026-09-21T00:30Z == Mon 09:30 JST, just after the Mon 09:00 JST slot.
    store.set_digest_state(conn, "u1", "2026-09-14T00:00:00Z")  # prior Mon 09:00 JST
    assert scheduler.is_digest_due(conn, "u1", now_iso="2026-09-21T00:30:00Z") is True
    # Boundary: last == occurrence in JST (Mon 09:00 JST == Sun 00:00 UTC).
    # Under UTC the slot would be Mon 09:00 UTC (later) and this would be due;
    # False proves the Tokyo schedule was honored.
    store.set_digest_state(conn, "u1", "2026-09-21T00:00:00Z")
    assert scheduler.is_digest_due(conn, "u1", now_iso="2026-09-21T01:00:00Z") is False
    # Sun 2026-09-20T23:30Z == Mon 08:30 JST: Monday in Tokyo but before the
    # slot, so occurrence is still the prior Monday -> not due.
    assert scheduler.is_digest_due(conn, "u1", now_iso="2026-09-20T23:30:00Z") is False


def test_is_digest_due_invalid_timezone_falls_back_to_utc(conn):
    store.update_settings(conn, "u1", timezone="Not/AZone")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is True  # never sent, no raise
    store.set_digest_state(conn, "u1", "2026-09-21T10:00:00Z")  # after Mon 09:00 UTC slot
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False
    store.set_digest_state(conn, "u1", "2026-01-01T00:00:00Z")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is True


def test_is_digest_due_garbage_day_time_defensive(conn, monkeypatch):
    real_get_settings = store.get_settings

    def _garbage(c, uid):
        settings = real_get_settings(c, uid)
        return {**settings, "digest_day": "bogus", "digest_time": "25:99"}

    monkeypatch.setattr(store, "get_settings", _garbage)
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is True  # never sent, no raise
    store.set_digest_state(conn, "u1", "2026-09-21T10:00:00Z")  # after Mon 09:00 slot
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False
    store.set_digest_state(conn, "u1", "2026-01-01T00:00:00Z")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is True

    def _out_of_range(c, uid):
        settings = real_get_settings(c, uid)
        return {**settings, "digest_day": 99, "digest_time": "09:00"}

    monkeypatch.setattr(store, "get_settings", _out_of_range)
    store.set_digest_state(conn, "u1", "2026-09-21T10:00:00Z")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False  # clamped to Monday


def test_is_digest_due_corrupt_state_never_raises(conn):
    store.set_digest_state(conn, "u1", "not-a-timestamp")
    assert scheduler.is_digest_due(conn, "u1", now_iso=NOW) is False
    assert scheduler.is_digest_due(conn, "u1", now_iso="also-bogus") is False


def test_mark_digest_sent_round_trip(conn):
    ts = scheduler.mark_digest_sent(conn, "u1", now_iso=NOW)
    assert ts == NOW
    assert store.get_digest_state(conn, "u1") == NOW


def test_collect_due_marks_only_non_empty(conn):
    store.save_note(
        conn,
        user_id="rich",
        original_content="fresh",
        title="Fresh",
        created_at="2026-09-20T10:00:00Z",
    )
    store.save_note(
        conn,
        user_id="stale",
        original_content="old",
        title="Old",
        created_at="2026-01-05T10:00:00Z",
    )
    out = scheduler.collect_due_digests(conn, now_iso=NOW)
    by_user = {item["user_id"]: item["digest"] for item in out}
    assert by_user["rich"]["note_count"] > 0
    assert by_user["stale"]["note_count"] == 0
    assert store.get_digest_state(conn, "rich") == NOW  # marked
    assert store.get_digest_state(conn, "stale") == ""  # NOT marked


def test_collect_due_per_user_error_isolation(conn):
    store.save_note(
        conn, user_id="good", original_content="g", title="G", created_at="2026-09-20T10:00:00Z"
    )
    store.save_note(
        conn, user_id="bad", original_content="b", title="B", created_at="2026-09-20T10:00:00Z"
    )

    def _build(_c, uid):
        if uid == "bad":
            raise RuntimeError("boom")
        return {"note_count": 1, "text": "ok"}

    out = scheduler.collect_due_digests(conn, now_iso=NOW, build_fn=_build)
    assert [item["user_id"] for item in out] == ["good"]
