"""Cross-user isolation end-to-end across store + search + capture."""

import pytest

from note124 import digest, scheduler, store
from note124.capture import capture_text
from note124.models import AIResult, note_to_dict
from note124.search import search_notes


@pytest.fixture()
def conn():
    c = store.init_db(":memory:")
    try:
        yield c
    finally:
        c.close()


def _process(text, existing_tags=None):
    head = text.strip()[:40]
    return AIResult(title=f"Note: {head}", summary=text.strip(), tags=["shared"], note_type="note")


def _embed(_text):
    return [1.0, 0.0]


@pytest.fixture()
def two_users(conn):
    alice = capture_text(
        conn, "alice", "shared study topic quantum physics", process_fn=_process, embed_fn=_embed
    )
    bob = capture_text(
        conn, "bob", "shared study topic quantum physics", process_fn=_process, embed_fn=_embed
    )
    assert alice["note_id"] != bob["note_id"]
    return alice["note_id"], bob["note_id"]


def test_search_only_sees_own_notes(conn, two_users):
    alice_id, bob_id = two_users
    alice_ids = [h["id"] for h in search_notes(conn, "alice", "quantum")]
    bob_ids = [h["id"] for h in search_notes(conn, "bob", "quantum")]
    assert alice_ids == [alice_id]
    assert bob_ids == [bob_id]


def test_recent_view_scoped(conn, two_users):
    alice_id, bob_id = two_users
    assert [r["id"] for r in store.recent_notes(conn, "alice")] == [alice_id]
    assert [r["id"] for r in store.recent_notes(conn, "bob")] == [bob_id]
    assert store.get_note(conn, bob_id, "alice") is None
    assert store.get_note(conn, alice_id, "bob") is None
    assert note_to_dict(store.get_note(conn, alice_id, "alice"))["title"].startswith("Note: ")


def test_delete_other_users_note_fails(conn, two_users):
    alice_id, bob_id = two_users
    assert store.delete_note(conn, bob_id, "alice") is False
    assert store.get_note(conn, bob_id, "bob") is not None
    assert store.delete_note(conn, alice_id, "alice") is True
    assert store.delete_note(conn, alice_id, "bob") is False
    assert [h["id"] for h in search_notes(conn, "alice", "quantum")] == []


_START = "2026-09-16T12:00:00Z"
_END = "2026-09-23T12:00:00Z"
_NOW = "2026-09-23T12:00:00Z"


def test_digest_contains_only_own_notes(conn):
    store.save_note(
        conn,
        user_id="alice",
        original_content="a1",
        title="Alice Alpha Work",
        summary="alice work",
        tags=["work"],
        created_at="2026-09-17T10:00:00Z",
    )
    store.save_note(
        conn,
        user_id="alice",
        original_content="a2",
        title="Alice Beta Play",
        summary="alice play",
        tags=["play"],
        created_at="2026-09-18T10:00:00Z",
    )
    store.save_note(
        conn,
        user_id="bob",
        original_content="b1",
        title="Bob Gamma Work",
        summary="bob work",
        tags=["work"],
        created_at="2026-09-19T10:00:00Z",
    )
    d_alice = digest.build_digest(conn, "alice", start_iso=_START, end_iso=_END)
    d_bob = digest.build_digest(conn, "bob", start_iso=_START, end_iso=_END)
    assert d_alice["note_count"] == 2
    assert d_bob["note_count"] == 1
    assert "Bob Gamma Work" not in d_alice["text"]
    assert "Alice Alpha Work" in d_alice["text"]
    assert "Alice Beta Play" in d_alice["text"]
    assert "Bob Gamma Work" in d_bob["text"]
    assert "Alice Alpha Work" not in d_bob["text"]
    assert "Alice Beta Play" not in d_bob["text"]
    alice_titles = [item["title"] for g in d_alice["groups"] for item in g["notes"]]
    assert "Bob Gamma Work" not in alice_titles
    assert "Alice Alpha Work" in alice_titles
    assert "Alice Beta Play" in alice_titles
    bob_titles = [item["title"] for g in d_bob["groups"] for item in g["notes"]]
    assert bob_titles == ["Bob Gamma Work"]
    assert {g["tag"]: g["count"] for g in d_alice["groups"]} == {"work": 1, "play": 1}
    assert {g["tag"]: g["count"] for g in d_bob["groups"]} == {"work": 1}


def test_digest_empty_for_user_with_no_notes(conn):
    store.save_note(
        conn,
        user_id="alice",
        original_content="a1",
        title="Alice Solo Note",
        summary="alice solo",
        tags=["solo"],
        created_at="2026-09-17T10:00:00Z",
    )
    d_carol = digest.build_digest(conn, "carol", start_iso=_START, end_iso=_END)
    assert d_carol["note_count"] == 0
    assert d_carol["groups"] == []
    assert "didn't save any notes" in d_carol["text"]
    assert "0 notes · 0 topics" in d_carol["text"]
    d_alice = digest.build_digest(conn, "alice", start_iso=_START, end_iso=_END)
    assert d_alice["note_count"] == 1
    assert "Alice Solo Note" in d_alice["text"]


def test_settings_isolation(conn):
    store.update_settings(
        conn,
        "alice",
        digest_enabled=0,
        digest_day=3,
        digest_time="18:30",
        timezone="America/New_York",
    )
    alice_s = store.get_settings(conn, "alice")
    assert alice_s["digest_enabled"] == 0
    assert alice_s["digest_day"] == 3
    assert alice_s["digest_time"] == "18:30"
    assert alice_s["timezone"] == "America/New_York"
    bob_s = store.get_settings(conn, "bob")
    assert bob_s["digest_enabled"] == 1
    assert bob_s["digest_day"] == 0
    assert bob_s["digest_time"] == "09:00"
    assert bob_s["timezone"] == "UTC"
    assert scheduler.is_digest_due(conn, "alice", now_iso=_NOW) is False
    assert scheduler.is_digest_due(conn, "bob", now_iso=_NOW) is True


def test_digest_state_isolation(conn):
    fixed_ts = "2026-09-20T10:00:00Z"
    store.set_digest_state(conn, "alice", fixed_ts)
    assert store.get_digest_state(conn, "alice") == fixed_ts
    assert store.get_digest_state(conn, "bob") == ""
