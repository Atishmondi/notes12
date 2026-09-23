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


# --- tag_counts ---


def test_tag_counts_ordering_and_counts(conn):
    _save(conn, "alice", "c1", tags=["alpha", "beta"])
    _save(conn, "alice", "c2", tags=["beta"])
    _save(conn, "alice", "c3", tags=["gamma"])
    assert store.tag_counts(conn, "alice") == [("beta", 2), ("alpha", 1), ("gamma", 1)]


def test_tag_counts_scoped_to_user(conn):
    _save(conn, "alice", "c1", tags=["beta"])
    _save(conn, "bob", "c2", tags=["beta", "solo"])
    assert store.tag_counts(conn, "alice") == [("beta", 1)]
    assert store.tag_counts(conn, "bob") == [("beta", 1), ("solo", 1)]
    assert store.tag_counts(conn, "carol") == []


def test_tag_counts_limit_clamped(conn):
    _save(conn, "alice", "c1", tags=["beta"])
    _save(conn, "alice", "c2", tags=["beta"])
    _save(conn, "alice", "c3", tags=["alpha"])
    # limit 1 returns only the top tag; 0 clamps to 1
    assert store.tag_counts(conn, "alice", limit=1) == [("beta", 2)]
    assert store.tag_counts(conn, "alice", limit=0) == [("beta", 2)]
    # huge limit clamps to 100 but still returns everything
    assert store.tag_counts(conn, "alice", limit=1000) == [("beta", 2), ("alpha", 1)]
    with pytest.raises(ValueError):
        store.tag_counts(conn, "  ")


# --- notes_with_tag ---


def test_notes_with_tag_exact_no_substring(conn):
    recipe_id = _save(conn, "alice", "recipe note", tags=["recipe"])
    _save(conn, "alice", "recipes note", tags=["recipes"])
    rows = store.notes_with_tag(conn, "alice", "recipe")
    assert [r["id"] for r in rows] == [recipe_id]
    rows_plural = store.notes_with_tag(conn, "alice", "recipes")
    assert len(rows_plural) == 1
    assert rows_plural[0]["id"] != recipe_id


def test_notes_with_tag_normalized_scoped_ordered(conn):
    first = _save(conn, "alice", "n1", tags=["Recipe"])
    second = _save(conn, "alice", "n2", tags=["recipe"])
    _save(conn, "bob", "bob note", tags=["recipe"])
    rows = store.notes_with_tag(conn, "alice", "  #RECIPE  ")
    assert [r["id"] for r in rows] == [second, first]  # id DESC
    assert all(r["user_id"] == "alice" for r in rows)


def test_notes_with_tag_blank_returns_empty(conn):
    _save(conn, "alice", "n1", tags=["recipe"])
    assert store.notes_with_tag(conn, "alice", "") == []
    assert store.notes_with_tag(conn, "alice", "   ") == []
    assert store.notes_with_tag(conn, "alice", "#") == []


def test_notes_with_tag_limit(conn):
    ids = [_save(conn, "alice", f"n{i}", tags=["t"]) for i in range(3)]
    rows = store.notes_with_tag(conn, "alice", "t", limit=2)
    assert [r["id"] for r in rows] == sorted(ids, reverse=True)[:2]
    assert len(store.notes_with_tag(conn, "alice", "t", limit=0)) == 1


# --- update_note_tags ---


def test_update_note_tags_normalizes_and_caps(conn):
    nid = _save(conn, "alice", "tag me", tags=["old"])
    assert (
        store.update_note_tags(conn, nid, "alice", [" #B ", "b", "A", "c", "d", "e", "f"]) is True
    )
    assert note_to_dict(store.get_note(conn, nid, "alice"))["tags"] == ["b", "a", "c", "d", "e"]


def test_update_note_tags_cross_user_and_missing(conn):
    nid = _save(conn, "alice", "alice note", tags=["old"])
    assert store.update_note_tags(conn, nid, "bob", ["new"]) is False
    assert note_to_dict(store.get_note(conn, nid, "alice"))["tags"] == ["old"]
    assert store.update_note_tags(conn, 999999, "alice", ["x"]) is False
    assert store.update_note_tags(conn, nid, "alice", []) is True
    assert note_to_dict(store.get_note(conn, nid, "alice"))["tags"] == []


# --- find_exact_duplicate ---


def test_find_exact_duplicate_exact_only(conn):
    first = _save(conn, "alice", "Hello World")
    second = _save(conn, "alice", "Hello World")
    row = store.find_exact_duplicate(conn, "alice", "Hello World")
    assert row is not None
    assert row["id"] == first  # oldest first
    assert second != first
    assert store.find_exact_duplicate(conn, "alice", "hello world") is None  # case differs
    assert store.find_exact_duplicate(conn, "alice", "Hello") is None  # substring
    assert store.find_exact_duplicate(conn, "alice", "Hello World!") is None
    assert store.find_exact_duplicate(conn, "alice", " Hello World ") is None


def test_find_exact_duplicate_blank_and_scoping(conn):
    _save(conn, "alice", "shared content")
    assert store.find_exact_duplicate(conn, "alice", "") is None
    assert store.find_exact_duplicate(conn, "alice", "   ") is None
    assert store.find_exact_duplicate(conn, "alice", None) is None  # type: ignore[arg-type]
    assert store.find_exact_duplicate(conn, "alice", 123) is None  # type: ignore[arg-type]
    assert store.find_exact_duplicate(conn, "bob", "shared content") is None  # scoped


# --- search_notes_filtered ---


def _seed_filtered(c):
    n1 = store.save_note(
        c,
        user_id="alice",
        original_content="blueberry pancakes",
        title="Breakfast",
        tags=["recipe"],
        note_type="note",
        created_at="2026-01-01T00:00:00Z",
    )
    n2 = store.save_note(
        c,
        user_id="alice",
        original_content="blueberry muffins",
        title="Brunch",
        tags=["recipe"],
        note_type="idea",
        created_at="2026-06-01T00:00:00Z",
    )
    n3 = store.save_note(
        c,
        user_id="alice",
        original_content="blueberry pie",
        title="Dessert",
        tags=["dessert"],
        note_type="note",
        created_at="2026-06-15T00:00:00Z",
    )
    store.save_note(
        c,
        user_id="bob",
        original_content="blueberry secret",
        title="Bob",
        tags=["recipe"],
        note_type="note",
        created_at="2026-06-01T00:00:00Z",
    )
    return n1, n2, n3


def test_filtered_base_and_scoping(conn):
    n1, n2, n3 = _seed_filtered(conn)
    rows = store.search_notes_filtered(conn, "alice", "blueberry")
    assert [r["id"] for r in rows] == [n3, n2, n1]
    assert all(r["user_id"] == "alice" for r in rows)


def test_filtered_tag_and_type(conn):
    n1, n2, _n3 = _seed_filtered(conn)
    by_tag = store.search_notes_filtered(conn, "alice", "blueberry", tag="recipe")
    assert [r["id"] for r in by_tag] == [n2, n1]
    # blank tag is ignored (same as no filter)
    assert store.search_notes_filtered(conn, "alice", "blueberry", tag="   ") == (
        store.search_notes_filtered(conn, "alice", "blueberry")
    )
    by_type = store.search_notes_filtered(conn, "alice", "blueberry", note_type="idea")
    assert [r["id"] for r in by_type] == [n2]
    combo = store.search_notes_filtered(conn, "alice", "blueberry", tag="recipe", note_type="idea")
    assert [r["id"] for r in combo] == [n2]
    assert store.search_notes_filtered(conn, "alice", "blueberry", tag="recipes") == []


def test_filtered_since_until_half_open(conn):
    n1, n2, n3 = _seed_filtered(conn)
    since = store.search_notes_filtered(
        conn, "alice", "blueberry", since_iso="2026-05-01T00:00:00Z"
    )
    assert [r["id"] for r in since] == [n3, n2]
    until = store.search_notes_filtered(
        conn, "alice", "blueberry", until_iso="2026-06-01T00:00:00Z"
    )
    assert [r["id"] for r in until] == [n1]  # half-open: n2 excluded
    window = store.search_notes_filtered(
        conn,
        "alice",
        "blueberry",
        since_iso="2026-05-01T00:00:00Z",
        until_iso="2026-06-10T00:00:00Z",
    )
    assert [r["id"] for r in window] == [n2]
    full_combo = store.search_notes_filtered(
        conn,
        "alice",
        "blueberry",
        tag="recipe",
        note_type="idea",
        since_iso="2026-05-01T00:00:00Z",
        until_iso="2026-06-10T00:00:00Z",
    )
    assert [r["id"] for r in full_combo] == [n2]


def test_filtered_invalid_type_empty_query(conn):
    _seed_filtered(conn)
    with pytest.raises(ValueError):
        store.search_notes_filtered(conn, "alice", "blueberry", note_type="bogus")
    assert store.search_notes_filtered(conn, "alice", "") == []
    assert store.search_notes_filtered(conn, "alice", "   ") == []
