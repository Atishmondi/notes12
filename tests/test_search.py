"""Offline tests for vector search (stub embed_fn, no network)."""

import pytest

from note124 import store
from note124.embeddings import cosine_similarity
from note124.models import note_to_dict
from note124.search import format_search_answer, search_notes


@pytest.fixture()
def conn():
    c = store.init_db(":memory:")
    try:
        yield c
    finally:
        c.close()


def _save(c, user, content, title="T", embedding=None, **kw):
    return store.save_note(
        c,
        user_id=user,
        original_content=content,
        title=title,
        embedding=embedding,
        **kw,
    )


# --- cosine edge cases ---


def test_cosine_identical_is_one():
    assert cosine_similarity([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == pytest.approx(1.0)


def test_cosine_opposite_is_minus_one():
    assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)


def test_cosine_orthogonal_is_zero():
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)


def test_cosine_never_raises_returns_zero():
    assert cosine_similarity([], []) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0
    assert cosine_similarity([1.0], [1.0, 2.0]) == 0.0  # length mismatch
    assert cosine_similarity(["a"], [1.0]) == 0.0  # non-numeric
    assert cosine_similarity(None, [1.0]) == 0.0  # type: ignore[arg-type]
    assert cosine_similarity("nope", "nope") == 0.0  # type: ignore[arg-type]


# --- search_notes ---


def test_vector_ranking_closest_wins(conn):
    # Query that matches nothing via LIKE, so only vector hits matter.
    a = _save(conn, "alice", "alpha content", title="Alpha", embedding=[1.0, 0.0, 0.0])
    b = _save(conn, "alice", "beta content", title="Beta", embedding=[0.7, 0.7, 0.0])
    hits = search_notes(conn, "alice", "qzxwvector", embed_fn=lambda _q: [1.0, 0.0, 0.0])
    assert [h["id"] for h in hits] == [a, b]


def test_vector_below_threshold_ignored(conn):
    _save(conn, "alice", "orthogonal content", title="Ortho", embedding=[0.0, 1.0, 0.0])
    hits = search_notes(conn, "alice", "qzxwvector", embed_fn=lambda _q: [1.0, 0.0, 0.0])
    assert hits == []


def test_embed_fn_raising_falls_back_to_like(conn):
    _save(conn, "alice", "fresh pineapple salsa", title="Pineapple")

    def _boom(_q):
        raise RuntimeError("embedding down")

    hits = search_notes(conn, "alice", "pineapple", embed_fn=_boom)
    assert [h["title"] for h in hits] == ["Pineapple"]


def test_bad_vector_falls_back_to_like(conn):
    _save(conn, "alice", "fresh mango lassi", title="Mango")
    hits = search_notes(conn, "alice", "mango", embed_fn=lambda _q: [])
    assert [h["title"] for h in hits] == ["Mango"]


def test_empty_query_returns_empty_without_touching_embed(conn):
    called = []

    def _tracker(q):
        called.append(q)
        return [1.0]

    assert search_notes(conn, "alice", "   ", embed_fn=_tracker) == []
    assert search_notes(conn, "alice", "", embed_fn=_tracker) == []
    assert called == []


def test_cross_user_isolation(conn):
    alice_id = _save(conn, "alice", "cactus garden tips", title="A")
    bob_id = _save(conn, "bob", "cactus garden tips", title="B")
    alice_hits = search_notes(conn, "alice", "cactus")
    bob_hits = search_notes(conn, "bob", "cactus")
    assert [h["id"] for h in alice_hits] == [alice_id]
    assert [h["id"] for h in bob_hits] == [bob_id]
    # vector path is scoped too
    vec = lambda _q: [1.0, 0.0]
    _save(conn, "alice", "unrelated", title="A2", embedding=[1.0, 0.0])
    assert {h["id"] for h in search_notes(conn, "bob", "qzxwv", embed_fn=vec)} == set()
    assert note_to_dict(store.get_note(conn, bob_id, "bob"))["title"] == "B"


# --- format_search_answer ---


def test_format_search_answer_contains_titles_and_view_cmd():
    notes = [
        {
            "id": 7,
            "title": "Gardening",
            "summary": "Water the cacti weekly.",
            "tags": ["plants", "outdoors"],
            "created_at": "2024-03-05T10:00:00Z",
        },
        {
            "id": 9,
            "title": "Cooking",
            "summary": "Salt the pasta water.",
            "tags": ["food"],
            "created_at": "2024-03-06T12:00:00Z",
        },
    ]
    text = format_search_answer(notes, "weekly chores")
    assert "Gardening" in text and "Cooking" in text
    assert "/note view 7" in text and "/note view 9" in text
    assert "These notes mention" in text
    assert "   Tags: plants, outdoors" in text
    assert "   Tags: food" in text
    assert "   Saved: 2024-03-05 · `/note view 7`" in text
    assert "   Saved: 2024-03-06 · `/note view 9`" in text


def test_format_search_answer_no_tags_omits_tags_line():
    notes = [
        {
            "id": 3,
            "title": "Plain",
            "summary": "Just a note.",
            "tags": [],
            "created_at": "2024-01-02T08:00:00Z",
        },
    ]
    text = format_search_answer(notes, "plain")
    assert "Tags:" not in text
    assert "   Saved: 2024-01-02 · `/note view 3`" in text

    blank_tags = [
        {
            "id": 4,
            "title": "Blank",
            "summary": "Blank tags here.",
            "tags": ["", "   ", None],
            "created_at": "2024-01-03T08:00:00Z",
        },
    ]
    blank_text = format_search_answer(blank_tags, "blank")
    assert "Tags:" not in blank_text
    assert "   Saved: 2024-01-03 · `/note view 4`" in blank_text

    non_list_tags = [
        {
            "id": 5,
            "title": "Weird",
            "summary": "Non-list tags.",
            "tags": "plants",
            "created_at": "2024-01-04T08:00:00Z",
        },
    ]
    non_list_text = format_search_answer(non_list_tags, "weird")
    assert "Tags:" not in non_list_text
    assert "   Saved: 2024-01-04 · `/note view 5`" in non_list_text


def test_format_search_answer_missing_created_at_unknown():
    notes = [
        {"id": 11, "title": "NoDate", "summary": "No date here.", "tags": ["x"]},
    ]
    text = format_search_answer(notes, "nodate")
    assert "   Tags: x" in text
    assert "   Saved: unknown · `/note view 11`" in text


def test_format_search_answer_zero_case():
    text = format_search_answer([], "xyzzy")
    assert text == "I couldn't find anything about 'xyzzy' in your saved notes."
