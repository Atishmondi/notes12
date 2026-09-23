"""Offline tests for models (tags/AIResult) and the store layer."""

import sqlite3

import pytest

from note124 import store
from note124.models import AIResult, normalize_tag, normalize_tags, note_to_dict


@pytest.fixture()
def conn():
    c = store.init_db(":memory:")
    try:
        yield c
    finally:
        c.close()


def _save(c, user, content="hello world", **kw):
    kw.setdefault("title", "T")
    return store.save_note(c, user_id=user, original_content=content, **kw)


# --- tag normalization ---


def test_normalize_tag_case_hash_whitespace():
    assert normalize_tag("#Hello") == "hello"
    assert normalize_tag("  PYTHON  ") == "python"
    assert normalize_tag("#Hello World") == "hello-world"
    assert normalize_tag("a  b\tc") == "a-b-c"


def test_normalize_tags_dedupe_order_and_cap():
    tags = normalize_tags(["b", "#B", "  a  ", "a", "c", "d", "e", "f", "g"])
    assert tags == ["b", "a", "c", "d", "e"]
    assert len(tags) == 5  # MAX_TAGS_PER_NOTE cap


def test_normalize_tags_skips_non_strings_and_empties():
    assert normalize_tags(["ok", 123, None, "", "   ", "#"]) == ["ok"]
    assert normalize_tags(None) == []
    assert normalize_tags([]) == []
    assert normalize_tags(("#X", "#x", "y")) == ["x", "y"]


# --- AIResult coercion ---


def test_airesult_bad_note_type_coerced():
    assert AIResult(title="t", note_type="bogus").note_type == "note"
    assert AIResult(title="t", note_type=" IDEA ").note_type == "idea"
    assert AIResult(title="t", note_type=None).note_type == "note"


def test_airesult_non_list_tags_coerced():
    assert AIResult(title="t", tags="nope").tags == []  # type: ignore[arg-type]
    assert AIResult(title="t", tags=123).tags == []  # type: ignore[arg-type]
    assert AIResult(title="t", tags=None).tags == []  # type: ignore[arg-type]


def test_airesult_tags_normalized():
    r = AIResult(title="t", tags=["#Hi", "hi", "  Yo Lo  ", ""])
    assert r.tags == ["hi", "yo-lo"]


# --- store round-trip + scoping ---


def test_save_get_scoped_to_user(conn):
    nid = _save(conn, "alice", "alice content")
    row = store.get_note(conn, nid, "alice")
    assert row is not None
    assert note_to_dict(row)["original_content"] == "alice content"
    assert store.get_note(conn, nid, "bob") is None  # cross-user -> None
    assert store.get_note(conn, 999999, "alice") is None


def test_save_rejects_empty_user_or_content(conn):
    with pytest.raises(ValueError):
        store.save_note(conn, user_id="  ", original_content="x")
    with pytest.raises(ValueError):
        store.save_note(conn, user_id="alice", original_content="   ")


def test_delete_only_own_note(conn):
    nid = _save(conn, "alice", "doomed")
    assert store.delete_note(conn, nid, "bob") is False
    assert store.get_note(conn, nid, "alice") is not None
    assert store.delete_note(conn, nid, "alice") is True
    assert store.get_note(conn, nid, "alice") is None
    assert store.delete_note(conn, nid, "alice") is False


def test_like_search_scoped_per_user(conn):
    _save(conn, "alice", "blueberry pancakes recipe", title="Breakfast")
    _save(conn, "bob", "blueberry pancakes recipe", title="Breakfast")
    _save(conn, "bob", "bob-only zebra secret", title="Secret")
    alice_hits = store.search_notes_like(conn, "alice", "blueberry")
    assert len(alice_hits) == 1
    assert alice_hits[0]["user_id"] == "alice"
    assert store.search_notes_like(conn, "alice", "zebra") == []
    assert store.search_notes_like(conn, "alice", "   ") == []


def test_embeddings_save_fetch_update(conn):
    alice_id = store.save_note(
        conn, user_id="alice", original_content="vec", embedding=[1.0, 0.0, 0.0]
    )
    bob_id = store.save_note(conn, user_id="bob", original_content="vec", embedding=[9.0, 9.0, 9.0])
    pairs = dict(store.get_all_embeddings(conn, "alice"))
    assert pairs == {alice_id: [1.0, 0.0, 0.0]}
    assert bob_id not in pairs
    # note without embedding is excluded
    plain_id = _save(conn, "alice", "no vector")
    assert plain_id not in dict(store.get_all_embeddings(conn, "alice"))
    # update works, cross-user update fails
    assert store.update_note_embedding(conn, alice_id, "alice", [0.0, 1.0]) is True
    assert dict(store.get_all_embeddings(conn, "alice"))[alice_id] == [0.0, 1.0]
    assert store.update_note_embedding(conn, alice_id, "bob", [5.0]) is False


def test_digest_state_set_get(conn):
    assert store.get_digest_state(conn, "alice") == ""
    store.set_digest_state(conn, "alice", "2026-09-01T00:00:00Z")
    assert store.get_digest_state(conn, "alice") == "2026-09-01T00:00:00Z"
    store.set_digest_state(conn, "alice", "2026-09-02T00:00:00Z")
    assert store.get_digest_state(conn, "alice") == "2026-09-02T00:00:00Z"


def test_settings_defaults_update_clamping(conn):
    defaults = store.get_settings(conn, "alice")
    assert defaults["digest_enabled"] == 1
    assert defaults["digest_day"] == 0
    assert defaults["digest_time"] == "09:00"
    assert defaults["timezone"] == "UTC"
    updated = store.update_settings(conn, "alice", digest_day=99)
    assert updated["digest_day"] == 6
    updated = store.update_settings(conn, "alice", digest_day=-3)
    assert updated["digest_day"] == 0
    updated = store.update_settings(conn, "alice", digest_enabled=5)
    assert updated["digest_enabled"] == 1
    updated = store.update_settings(conn, "alice", digest_enabled=0)
    assert updated["digest_enabled"] == 0
    updated = store.update_settings(conn, "alice", digest_time="nope")
    assert updated["digest_time"] == "09:00"
    updated = store.update_settings(conn, "alice", digest_time="18:30")
    assert updated["digest_time"] == "18:30"


def test_list_notes_ordering_and_limit(conn):
    ids = [_save(conn, "alice", f"note {i}", title=f"T{i}") for i in range(3)]
    rows = store.list_notes(conn, "alice", limit=10)
    assert [r["id"] for r in rows] == sorted(ids, reverse=True)
    assert [r["id"] for r in store.list_notes(conn, "alice", limit=2)] == sorted(ids, reverse=True)[
        :2
    ]
    assert store.list_notes(conn, "bob") == []
    assert [r["id"] for r in store.recent_notes(conn, "alice", limit=1)] == [max(ids)]


def test_store_rejects_blank_user_id(conn):
    with pytest.raises(ValueError):
        store.get_note(conn, 1, "  ")
    with pytest.raises(ValueError):
        store.list_notes(conn, "", limit=5)
    with pytest.raises(sqlite3.Error):
        raise sqlite3.ProgrammingError("sanity: sqlite3.Error exists")


def test_update_note_image_reference_own_note(conn):
    nid = _save(conn, "alice", "img note")
    assert store.get_note(conn, nid, "alice")["image_reference"] == ""
    assert store.update_note_image_reference(conn, nid, "alice", "s3://bucket/img.png") is True
    row = store.get_note(conn, nid, "alice")
    assert row is not None
    assert row["image_reference"] == "s3://bucket/img.png"


def test_update_note_image_reference_other_user_returns_false(conn):
    nid = _save(conn, "alice", "alice img")
    assert store.update_note_image_reference(conn, nid, "bob", "s3://other.png") is False
    assert store.get_note(conn, nid, "alice")["image_reference"] == ""
    assert store.get_note(conn, nid, "bob") is None


def test_update_note_image_reference_clear_with_empty_string(conn):
    nid = _save(conn, "alice", "clear me", image_reference="s3://bucket/old.png")
    assert store.get_note(conn, nid, "alice")["image_reference"] == "s3://bucket/old.png"
    assert store.update_note_image_reference(conn, nid, "alice", "") is True
    assert store.get_note(conn, nid, "alice")["image_reference"] == ""


def test_list_notes_missing_embeddings_scoped_to_user(conn):
    alice_plain1 = _save(conn, "alice", "alice plain 1")
    alice_plain2 = _save(conn, "alice", "alice plain 2")
    alice_embedded = store.save_note(
        conn, user_id="alice", original_content="alice vec", embedding=[1.0, 2.0]
    )
    bob_plain = _save(conn, "bob", "bob plain")
    rows = store.list_notes_missing_embeddings(conn, "alice")
    ids = [r["id"] for r in rows]
    assert alice_plain1 in ids
    assert alice_plain2 in ids
    assert alice_embedded not in ids
    assert bob_plain not in ids
    assert all(r["user_id"] == "alice" for r in rows)
    assert all(r["embedding"] == "" for r in rows)
    assert store.list_notes_missing_embeddings(conn, "bob") == [
        r for r in store.list_notes_missing_embeddings(conn, "bob") if r["id"] == bob_plain
    ]


def test_list_notes_missing_embeddings_respects_limit(conn):
    ids = [_save(conn, "alice", f"note {i}") for i in range(5)]
    _save(conn, "bob", "bob plain")
    rows = store.list_notes_missing_embeddings(conn, "alice", limit=2)
    assert [r["id"] for r in rows] == sorted(ids)[:2]
    assert len(store.list_notes_missing_embeddings(conn, "alice")) == 5
