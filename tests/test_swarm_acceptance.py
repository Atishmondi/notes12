"""Deterministic offline swarm acceptance tests for Note124.

No Gemini, no network, no tokens, no Discord. All fixtures are synthetic
Note124Document objects exercised end-to-end via store + memory +
viewer_export only. Each test uses an isolated DB and runs in milliseconds.
"""

import json

from note124.memory import (
    concept_history,
    concepts_for_note,
    get_or_create_concept,
    ingest_document,
)
from note124.schema import Note124Document
from note124.store import (
    get_note,
    init_db,
    list_days,
    notes_for_day,
    save_note,
)
from note124.viewer_export import export_viewer_data


def _make_doc(title, labels, rel_type="related_to"):
    """Build a synthetic Note124Document from a list of (label, type) pairs."""
    nodes = [
        {
            "id": f"n{i}",
            "label": label,
            "type": ntype,
            "description": f"{label} description.",
        }
        for i, (label, ntype) in enumerate(labels)
    ]
    rels = []
    if len(nodes) >= 2:
        rels = [
            {
                "source": nodes[0]["id"],
                "target": nodes[1]["id"],
                "type": rel_type,
                "directed": False,
            }
        ]
    return Note124Document.model_validate(
        {
            "title": title,
            "summary": f"{title} summary.",
            "map_type": "graph",
            "nodes": nodes,
            "relationships": rels,
        }
    )


def _save_and_ingest(conn, doc, **kwargs):
    nid = save_note(conn, document=doc, **kwargs)
    ingest_document(conn, nid, doc)
    return nid


def test_acceptance_sameday():
    """Same-day accumulation: 3 notes on one UTC day share one container."""
    conn = init_db(":memory:")
    try:
        docs = [_make_doc(f"SameDay {i}", [(f"Concept {i}", "concept")]) for i in range(3)]
        stamps = [
            "2026-09-16T08:00:00Z",
            "2026-09-16T12:00:00Z",
            "2026-09-16T20:00:00Z",
        ]
        ids = [
            _save_and_ingest(conn, doc, original_text=f"note {i}", created_at=stamps[i])
            for i, doc in enumerate(docs)
        ]
        day_notes = notes_for_day(conn, "2026-09-16")
        assert [int(r["id"]) for r in day_notes] == sorted(ids)
        days = {d["calendar_date"]: d["note_count"] for d in list_days(conn)}
        assert days == {"2026-09-16": 3}
    finally:
        conn.close()


def test_acceptance_cross_note():
    """Cross-note linking: 2 notes share a concept, 3rd stays separate."""
    conn = init_db(":memory:")
    try:
        doc_a = _make_doc("A", [("Rover", "character"), ("Wuthering Waves", "game")])
        doc_b = _make_doc("B", [("Rover", "character"), ("Quest", "event")])
        doc_c = _make_doc("C", [("Lucy", "character"), ("Picnic", "event")])
        na = _save_and_ingest(conn, doc_a, original_text="a rover theory")
        nb = _save_and_ingest(conn, doc_b, original_text="b rover quest")
        nc = _save_and_ingest(conn, doc_c, original_text="c lucy picnic")
        rover = get_or_create_concept(conn, "Rover")
        lucy = get_or_create_concept(conn, "Lucy")
        rover_hist = [int(r["id"]) for r in concept_history(conn, int(rover["id"]))]
        lucy_hist = [int(r["id"]) for r in concept_history(conn, int(lucy["id"]))]
        assert rover_hist == [na, nb]
        assert lucy_hist == [nc]
        assert {c["canonical_name"] for c in concepts_for_note(conn, na)} == {
            "Rover",
            "Wuthering Waves",
        }
        assert {c["canonical_name"] for c in concepts_for_note(conn, nc)} == {
            "Lucy",
            "Picnic",
        }
    finally:
        conn.close()


def test_acceptance_cross_day():
    """Cross-day linking: Rover on Sep16 + Sep20 resolves to one concept."""
    conn = init_db(":memory:")
    try:
        doc1 = _make_doc("Rover Sep16", [("Rover", "character")])
        doc2 = _make_doc("Rover Sep20", [("Rover", "character")])
        n1 = _save_and_ingest(
            conn, doc1, original_text="rover sep16", created_at="2026-09-16T10:00:00Z"
        )
        n2 = _save_and_ingest(
            conn, doc2, original_text="rover sep20", created_at="2026-09-20T10:00:00Z"
        )
        assert len(notes_for_day(conn, "2026-09-16")) == 1
        assert len(notes_for_day(conn, "2026-09-20")) == 1
        rover = get_or_create_concept(conn, "Rover")
        hist = [int(r["id"]) for r in concept_history(conn, int(rover["id"]))]
        assert hist == [n1, n2]
        days = {d["calendar_date"]: d["note_count"] for d in list_days(conn)}
        assert days == {"2026-09-16": 1, "2026-09-20": 1}
    finally:
        conn.close()


def test_acceptance_restart():
    """Restart persistence: close + reopen file DB, notes and links survive."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "note124.db"
        doc1 = _make_doc("Persist 1", [("Rover", "character")])
        doc2 = _make_doc("Persist 2", [("Lucy", "character")])
        conn = init_db(db)
        n1 = _save_and_ingest(conn, doc1, original_text="first", created_at="2026-09-16T10:00:00Z")
        n2 = _save_and_ingest(conn, doc2, original_text="second", created_at="2026-09-16T11:00:00Z")
        conn.close()

        reopened = init_db(db)
        try:
            assert get_note(reopened, n1) is not None
            assert get_note(reopened, n2) is not None
            assert len(notes_for_day(reopened, "2026-09-16")) == 2
            rover = get_or_create_concept(reopened, "Rover")
            assert [int(r["id"]) for r in concept_history(reopened, int(rover["id"]))] == [n1]
            assert len(concepts_for_note(reopened, n2)) == 1
        finally:
            reopened.close()


def test_acceptance_viewer():
    """Viewer persistence: export after reopen emits files with valid refs."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db = tmp_path / "viewer.db"
        out = tmp_path / "viewer"
        doc1 = _make_doc("V1", [("Rover", "character"), ("Wuthering Waves", "game")])
        doc2 = _make_doc("V2", [("Rover", "character"), ("Quest", "event")])
        conn = init_db(db)
        n1 = _save_and_ingest(conn, doc1, original_text="first", created_at="2026-09-16T10:00:00Z")
        n2 = _save_and_ingest(conn, doc2, original_text="second", created_at="2026-09-20T10:00:00Z")
        conn.close()

        paths = export_viewer_data(db, out)
        assert set(paths) == {"days.json", "notes.json", "concepts.json", "graph.json"}
        days = json.loads((out / "days.json").read_text())
        notes = json.loads((out / "notes.json").read_text())
        concepts = json.loads((out / "concepts.json").read_text())
        graph = json.loads((out / "graph.json").read_text())
        assert {n["id"] for n in notes} == {n1, n2}
        assert {d["calendar_date"] for d in days} == {"2026-09-16", "2026-09-20"}
        cids = {c["id"] for c in concepts}
        note_ids = {n["id"] for n in notes}
        assert cids, "expected at least one concept"
        for edge in graph["edges"]:
            assert edge["source"] in cids and edge["target"] in cids
            if edge["source_note_id"] is not None:
                assert edge["source_note_id"] in note_ids
        assert any("first" in n["original_text"] for n in notes)


def test_acceptance_image():
    """Image-note metadata: kind=image persists through store and export."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        out = tmp_path / "viewer"
        conn = init_db(":memory:")
        try:
            doc = _make_doc(
                "Slide Map", [("World Wide Web 1990", "milestone"), ("Mosaic 1993", "milestone")]
            )
            nid = save_note(
                conn,
                document=doc,
                original_text="slide caption",
                kind="image",
                created_at="2026-09-16T10:00:00Z",
            )
            ingest_document(conn, nid, doc)
            row = get_note(conn, nid)
            assert row is not None
            assert row["kind"] == "image"
            assert len(concepts_for_note(conn, nid)) == 2

            paths = export_viewer_data(":memory:", out, conn=conn)
            assert set(paths) == {"days.json", "notes.json", "concepts.json", "graph.json"}
            notes = json.loads((out / "notes.json").read_text())
            assert len(notes) == 1
            assert notes[0]["id"] == nid
            assert notes[0]["kind"] == "image"
            assert len(notes[0]["nodes"]) == 2
        finally:
            conn.close()
