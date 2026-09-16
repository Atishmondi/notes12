"""Deterministic offline tests for the Note124 daily journal layer.

No network, no tokens, no Discord. All fixtures synthetic, all
timestamps fixed UTC except the today_str equality check.
"""

from note124.journal import (
    day_summary,
    get_day,
    get_day_notes,
    next_day,
    prev_day,
    today_str,
)
from note124.schema import Note124Document
from note124.store import init_db, utc_today


def make_doc(title="T", summary="S"):
    return Note124Document.model_validate(
        {
            "title": title,
            "summary": summary,
            "map_type": "graph",
            "nodes": [
                {"id": "a", "label": "Rover", "type": "character", "description": "A char."},
                {"id": "b", "label": "Wuther", "type": "game", "description": "A game."},
            ],
            "relationships": [
                {"source": "a", "target": "b", "type": "related_to", "directed": False},
            ],
        }
    )


def mem_conn():
    return init_db(":memory:")


def _seed(conn):
    from note124.store import save_note

    save_note(conn, document=make_doc(title="D14-A"), created_at="2026-09-14T10:00:00Z")
    save_note(conn, document=make_doc(title="D16-A"), created_at="2026-09-16T08:00:00Z")
    save_note(conn, document=make_doc(title="D16-B"), created_at="2026-09-16T20:00:00Z")
    save_note(conn, document=make_doc(title="D17-A"), created_at="2026-09-17T00:30:00Z")


def test_same_day_grouping():
    from note124.store import save_note

    conn = mem_conn()
    save_note(conn, document=make_doc(title="M1"), created_at="2026-09-16T01:00:00Z")
    save_note(conn, document=make_doc(title="M2"), created_at="2026-09-16T23:00:00Z")
    save_note(conn, document=make_doc(title="N1"), created_at="2026-09-17T00:30:00Z")

    assert [r["title"] for r in get_day(conn, "2026-09-16")] == ["M1", "M2"]
    assert [r["title"] for r in get_day_notes(conn, "2026-09-16")] == ["M1", "M2"]
    assert len(get_day(conn, "2026-09-17")) == 1


def test_day_ordering_oldest_first():
    from note124.store import save_note

    conn = mem_conn()
    save_note(conn, document=make_doc(title="First"), created_at="2026-09-16T08:00:00Z")
    save_note(conn, document=make_doc(title="Second"), created_at="2026-09-16T09:00:00Z")
    save_note(conn, document=make_doc(title="Third"), created_at="2026-09-16T10:00:00Z")

    assert [r["title"] for r in get_day_notes(conn, "2026-09-16")] == [
        "First",
        "Second",
        "Third",
    ]
    summary = day_summary(conn, "2026-09-16")
    assert summary == {
        "calendar_date": "2026-09-16",
        "note_count": 3,
        "titles": ["First", "Second", "Third"],
    }


def test_empty_day():
    conn = mem_conn()
    assert get_day(conn, "2026-09-16") == []
    assert get_day_notes(conn, "2026-09-16") == []
    assert day_summary(conn, "2026-09-16") == {
        "calendar_date": "2026-09-16",
        "note_count": 0,
        "titles": [],
    }


def test_day_summary_counts_and_titles():
    from note124.store import save_note

    conn = mem_conn()
    save_note(conn, document=make_doc(title="A"), created_at="2026-09-16T10:00:00Z")
    save_note(conn, document=make_doc(title="B"), created_at="2026-09-16T11:00:00Z")

    summary = day_summary(conn, "2026-09-16")
    assert summary["calendar_date"] == "2026-09-16"
    assert summary["note_count"] == 2
    assert summary["titles"] == ["A", "B"]
    assert set(summary) == {"calendar_date", "note_count", "titles"}


def test_prev_next_navigation():
    conn = mem_conn()
    _seed(conn)

    assert prev_day(conn, "2026-09-17") == "2026-09-16"
    assert prev_day(conn, "2026-09-16") == "2026-09-14"
    assert prev_day(conn, "2026-09-14") is None

    assert next_day(conn, "2026-09-14") == "2026-09-16"
    assert next_day(conn, "2026-09-16") == "2026-09-17"
    assert next_day(conn, "2026-09-17") is None


def test_prev_next_missing_and_empty_db():
    conn = mem_conn()
    assert prev_day(conn, "2026-09-16") is None
    assert next_day(conn, "2026-09-16") is None

    _seed(conn)
    # 2026-09-15 has no notes: neighbors are the nearest populated days.
    assert prev_day(conn, "2026-09-15") == "2026-09-14"
    assert next_day(conn, "2026-09-15") == "2026-09-16"
    # Outside the stored range.
    assert prev_day(conn, "2026-09-13") is None
    assert next_day(conn, "2026-09-18") is None


def test_today_str_is_utc_today():
    assert today_str() == utc_today()
    assert len(today_str()) == 10
    assert today_str()[4] == "-" and today_str()[7] == "-"


def test_get_day_accepts_conn_without_init():
    from note124.store import save_note

    conn = mem_conn()
    save_note(conn, document=make_doc(title="Today"), created_at="2026-09-16T10:00:00Z")
    # Journal helpers take an existing conn; they never init the DB themselves.
    assert [r["title"] for r in get_day(conn, "2026-09-16")] == ["Today"]
    assert day_summary(conn, "2026-09-16")["note_count"] == 1
