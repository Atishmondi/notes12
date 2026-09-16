"""Tests for shared inspection helpers (no network, no Gemini)."""

import json

from note124.inspection import inspect_concept, inspect_note
from note124.memory import (
    add_concept_relationship,
    get_or_create_concept,
    ingest_document,
)
from note124.schema import Note124Document
from note124.store import init_db, save_note


def make_doc(title="T", summary="S", map_type="graph", nodes=None, rels=None):
    nodes = (
        nodes
        if nodes is not None
        else [
            {"id": "a", "label": "Rover", "type": "character", "description": "A char."},
            {"id": "b", "label": "Wuthering Waves", "type": "game", "description": "A game."},
        ]
    )
    rels = (
        rels
        if rels is not None
        else [
            {"source": "a", "target": "b", "type": "related_to", "directed": False},
        ]
    )
    return Note124Document.model_validate(
        {
            "title": title,
            "summary": summary,
            "map_type": map_type,
            "nodes": nodes,
            "relationships": rels,
        }
    )


def mem_conn():
    return init_db(":memory:")


def test_inspect_note_full():
    conn = mem_conn()
    doc = make_doc(title="N1", summary="Sum1")
    nid = save_note(
        conn,
        document=doc,
        original_text="hello rover",
        kind="text",
        created_at="2026-09-16T10:00:00Z",
    )
    ingest_document(conn, nid, doc)
    out = inspect_note(conn, nid)
    assert out is not None
    assert out["id"] == nid
    assert out["title"] == "N1"
    assert out["summary"] == "Sum1"
    assert out["created_at"] == "2026-09-16T10:00:00Z"
    assert out["calendar_date"] == "2026-09-16"
    assert out["original_text"] == "hello rover"
    assert out["map_type"] == "graph"
    assert out["kind"] == "text"
    # concepts from memory carry ids for note->concept navigation
    assert len(out["concepts"]) == 2
    for c in out["concepts"]:
        assert set(c) == {"id", "canonical_name", "type", "link_type"}
        assert isinstance(c["id"], int)
    names = {c["canonical_name"] for c in out["concepts"]}
    assert names == {"Rover", "Wuthering Waves"}
    # relationships (and nodes) parsed from full_json
    assert len(out["relationships"]) == 1
    rel = out["relationships"][0]
    assert rel["source"] == "a" and rel["target"] == "b"
    assert rel["type"] == "related_to"
    assert len(out["nodes"]) == 2
    conn.close()


def test_inspect_concept_history_and_related():
    conn = mem_conn()
    doc = make_doc()
    n1 = save_note(conn, document=doc, created_at="2026-09-16T10:00:00Z")
    n2 = save_note(conn, document=doc, created_at="2026-09-17T10:00:00Z")
    ingest_document(conn, n1, doc)
    ingest_document(conn, n2, doc)
    rover = get_or_create_concept(conn, "Rover", "character", aliases=["Rov"])
    rid = int(rover["id"])
    out = inspect_concept(conn, rid)
    assert out is not None
    assert out["id"] == rid
    assert out["canonical_name"] == "Rover"
    assert out["type"] == "character"
    assert out["aliases"] == ["Rov"]
    # history spans both notes, oldest first, with day navigation fields
    assert [h["note_id"] for h in out["history"]] == [n1, n2]
    for h in out["history"]:
        assert set(h) == {"note_id", "title", "calendar_date"}
    assert out["history"][0]["calendar_date"] == "2026-09-16"
    assert out["history"][1]["calendar_date"] == "2026-09-17"
    # related carries related-concept id + source-note id for navigation
    assert len(out["related"]) >= 1
    rel = out["related"][0]
    assert set(rel) == {
        "id",
        "canonical_name",
        "type",
        "relationship_type",
        "directed",
        "direction",
        "source_note_id",
    }
    assert rel["canonical_name"] == "Wuthering Waves"
    assert rel["source_note_id"] == n1
    # navigation chain derivable: related concept -> its own inspection
    target = inspect_concept(conn, rel["id"])
    assert target is not None
    assert target["canonical_name"] == "Wuthering Waves"
    # related source note -> note inspection -> day
    noted = inspect_note(conn, rel["source_note_id"])
    assert noted is not None
    assert noted["calendar_date"] == "2026-09-16"
    # history note -> note inspection
    h0 = inspect_note(conn, out["history"][0]["note_id"])
    assert h0 is not None and h0["id"] == n1
    conn.close()


def test_inspect_concept_aliases_and_directed_flag():
    conn = mem_conn()
    a = get_or_create_concept(conn, "Alpha", "concept")
    b = get_or_create_concept(conn, "Beta", "concept")
    doc = make_doc(title="X")
    n1 = save_note(conn, document=doc)
    add_concept_relationship(
        conn, int(a["id"]), int(b["id"]), "leads_to", directed=True, source_note_id=n1
    )
    out = inspect_concept(conn, int(a["id"]))
    assert out is not None
    assert out["aliases"] == []
    assert len(out["related"]) == 1
    assert out["related"][0]["directed"] is True
    assert out["related"][0]["direction"] == "out"
    assert out["related"][0]["source_note_id"] == n1
    # reverse view shows incoming direction
    back = inspect_concept(conn, int(b["id"]))
    assert back is not None
    assert back["related"][0]["direction"] == "in"
    conn.close()


def test_inspect_missing_returns_none():
    conn = mem_conn()
    assert inspect_note(conn, 9999) is None
    assert inspect_concept(conn, 9999) is None
    conn.close()


def test_inspect_note_corrupt_full_json_fallback():
    conn = mem_conn()
    conn.execute(
        "INSERT INTO notes(created_at, calendar_date, title, summary, map_type,"
        " original_text, full_json, kind)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "2026-09-16T12:00:00Z",
            "2026-09-16",
            "Broken",
            "broken",
            "graph",
            "broken text",
            "{not json at all",
            "text",
        ),
    )
    conn.commit()
    nid = int(conn.execute("SELECT id FROM notes WHERE title='Broken'").fetchone()["id"])
    out = inspect_note(conn, nid)
    assert out is not None
    assert out["title"] == "Broken"
    assert out["original_text"] == "broken text"
    assert out["calendar_date"] == "2026-09-16"
    assert out["nodes"] == []
    assert out["relationships"] == []
    assert out["concepts"] == []
    conn.close()


def test_inspect_note_legacy_schema_fallback():
    conn = mem_conn()
    legacy_payload = json.dumps(
        {
            "title": "Legacy",
            "summary": "old",
            "map_type": "graph",
            "nodes": [
                {
                    "id": "a",
                    "label": "Old",
                    "type": "concept",
                    "description": "d",
                    "extra_field": 1,
                }
            ],
            "relationships": [],
        }
    )
    conn.execute(
        "INSERT INTO notes(created_at, calendar_date, title, summary, map_type,"
        " original_text, full_json, kind)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "2026-09-16T11:00:00Z",
            "2026-09-16",
            "Legacy",
            "old",
            "graph",
            "legacy text",
            legacy_payload,
            "text",
        ),
    )
    conn.commit()
    nid = int(conn.execute("SELECT id FROM notes WHERE title='Legacy'").fetchone()["id"])
    out = inspect_note(conn, nid)
    assert out is not None
    assert len(out["nodes"]) == 1
    assert out["nodes"][0]["extra_field"] == 1
    assert out["relationships"] == []
    conn.close()
