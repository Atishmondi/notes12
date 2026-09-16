"""Deterministic offline tests for Note124 persistence + memory + viewer export.

No network, no tokens, no Gemini calls. All fixtures synthetic.
"""

import json
import os
import sqlite3
import stat

import pytest

from note124.memory import (
    add_concept_relationship,
    concept_history,
    concepts_for_note,
    find_relevant_concepts,
    get_or_create_concept,
    ingest_document,
    link_note_concept,
    normalize_concept_name,
    related_concepts,
)
from note124.schema import Note124Document
from note124.store import (
    calendar_date_for_timestamp,
    get_note,
    init_db,
    list_days,
    notes_for_day,
    recent_notes,
    save_note,
    search_notes,
    utc_today,
)
from note124.viewer_export import export_viewer_data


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


# --- persistence -------------------------------------------------------------


def test_save_and_retrieve_note_with_metadata():
    conn = mem_conn()
    doc = make_doc()
    nid = save_note(
        conn,
        document=doc,
        original_text="hello world",
        author_id="u1",
        guild_id="g1",
        channel_id="c1",
        message_id="m1",
        kind="text",
        created_at="2026-09-16T10:00:00Z",
    )
    row = get_note(conn, nid)
    assert row is not None
    assert row["original_text"] == "hello world"
    assert row["calendar_date"] == "2026-09-16"
    assert row["author_id"] == "u1"
    assert json.loads(row["full_json"])["title"] == "T"


def test_duplicate_message_returns_existing_id():
    conn = mem_conn()
    doc = make_doc()
    a = save_note(
        conn, document=doc, original_text="x", guild_id="g", channel_id="c", message_id="m"
    )
    b = save_note(
        conn, document=doc, original_text="x CHANGED", guild_id="g", channel_id="c", message_id="m"
    )
    assert a == b
    # different message -> new note
    c = save_note(
        conn, document=doc, original_text="x", guild_id="g", channel_id="c", message_id="m2"
    )
    assert c != a


def test_notes_for_day_and_list_days():
    conn = mem_conn()
    doc = make_doc()
    save_note(conn, document=doc, created_at="2026-09-16T01:00:00Z")
    save_note(conn, document=doc, created_at="2026-09-16T23:00:00Z")
    save_note(conn, document=doc, created_at="2026-09-17T00:30:00Z")
    assert len(notes_for_day(conn, "2026-09-16")) == 2
    assert len(notes_for_day(conn, "2026-09-17")) == 1
    days = {d["calendar_date"]: d["note_count"] for d in list_days(conn)}
    assert days == {"2026-09-16": 2, "2026-09-17": 1}


def test_timezone_is_explicit_utc():
    # 2026-09-16 23:30 UTC is still Sep 16 UTC even if machine is elsewhere.
    assert calendar_date_for_timestamp("2026-09-16T23:30:00Z") == "2026-09-16"
    assert calendar_date_for_timestamp("2026-09-17T00:30:00Z") == "2026-09-17"
    assert len(utc_today()) == 10


def test_recent_and_search_cover_original_text():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Alpha"), original_text="rover theory")
    save_note(conn, document=make_doc(title="Beta"), original_text="unrelated picnic")
    assert len(recent_notes(conn, limit=2)) == 2
    hits = search_notes(conn, "rover")
    assert len(hits) == 1 and hits[0]["title"] == "Alpha"
    assert search_notes(conn, "   ") == []


# --- concepts ----------------------------------------------------------------


def test_normalize_and_reuse_avoids_collisions():
    assert normalize_concept_name("  Rover  ") == "rover"
    assert normalize_concept_name("Wuthering\nWaves") == "wuthering waves"
    with pytest.raises(ValueError):
        normalize_concept_name("   ")
    conn = mem_conn()
    a = get_or_create_concept(conn, "Rover", "character")
    b = get_or_create_concept(conn, "rover", "character")
    assert int(a["id"]) == int(b["id"])  # exact normalized reuse
    c = get_or_create_concept(conn, "Rover Prime", "character")
    assert int(c["id"]) != int(a["id"])  # no fuzzy merge


def test_note_links_and_history_across_days():
    conn = mem_conn()
    doc1 = make_doc()
    n1 = save_note(conn, document=doc1, created_at="2026-09-16T10:00:00Z")
    n2 = save_note(conn, document=doc1, created_at="2026-09-20T10:00:00Z")
    ingest_document(conn, n1, doc1)
    ingest_document(conn, n2, doc1)
    rover = get_or_create_concept(conn, "Rover")
    hist = concept_history(conn, int(rover["id"]))
    assert [int(r["id"]) for r in hist] == [n1, n2]
    assert len(concepts_for_note(conn, n1)) == 2


def test_relationship_provenance_and_direction():
    conn = mem_conn()
    doc = make_doc()
    n1 = save_note(conn, document=doc)
    stats = ingest_document(conn, n1, doc)
    assert stats["relationship_count"] == 1
    rover = get_or_create_concept(conn, "Rover")
    rels = related_concepts(conn, int(rover["id"]))
    assert len(rels) == 1
    assert rels[0]["source_note_id"] == n1
    # directed flag preserved (False in fixture)
    assert int(rels[0]["directed"]) == 0
    # explicit directed add
    wuwa = get_or_create_concept(conn, "Wuthering Waves")
    rid = add_concept_relationship(
        conn,
        int(rover["id"]),
        int(wuwa["id"]),
        "theorizes_about",
        directed=True,
        source_note_id=n1,
    )
    assert rid > 0


def test_incremental_retrieval_is_keyword_based():
    conn = mem_conn()
    get_or_create_concept(conn, "Rover")
    get_or_create_concept(conn, "Lucy")
    hits = find_relevant_concepts(conn, "rov")
    assert any(r["canonical_name"] == "Rover" for r in hits)
    assert find_relevant_concepts(conn, "   ") == []


def test_link_note_concept_is_idempotent():
    conn = mem_conn()
    n = save_note(conn, document=make_doc())
    c = get_or_create_concept(conn, "Rover")
    link_note_concept(conn, n, int(c["id"]))
    link_note_concept(conn, n, int(c["id"]))
    assert len(concept_history(conn, int(c["id"]))) == 1


# --- viewer export ------------------------------------------------------------


def test_viewer_export_valid_refs_and_daily_grouping(tmp_path):
    import sqlite3

    db = tmp_path / "t.db"
    conn = init_db(db)
    d1 = make_doc(title="N1", map_type="hierarchy")
    d2 = make_doc(title="N2", map_type="timeline")
    n1 = save_note(conn, document=d1, original_text="first", created_at="2026-09-16T10:00:00Z")
    n2 = save_note(conn, document=d2, original_text="second", created_at="2026-09-16T11:00:00Z")
    ingest_document(conn, n1, d1)
    ingest_document(conn, n2, d2)
    conn.close()

    out = tmp_path / "viewer"
    paths = export_viewer_data(db, out)
    assert set(paths) == {"days.json", "notes.json", "concepts.json", "graph.json"}
    days = json.loads((out / "days.json").read_text())
    notes = json.loads((out / "notes.json").read_text())
    concepts = json.loads((out / "concepts.json").read_text())
    graph = json.loads((out / "graph.json").read_text())
    # same day -> same container
    assert len(days) == 1 and days[0]["note_count"] == 2
    assert {n["id"] for n in notes} == {n1, n2}
    assert all(
        n["map_type"] in {"hierarchy", "timeline", "cause_effect", "comparison", "graph"}
        for n in notes
    )
    cids = {c["id"] for c in concepts}
    for e in graph["edges"]:
        assert e["source"] in cids and e["target"] in cids
    # concepts reference known notes only
    note_ids = {n["id"] for n in notes}
    for e in graph["edges"]:
        if e["source_note_id"] is not None:
            assert e["source_note_id"] in note_ids
    # original text preserved in payload
    assert any("first" in n["original_text"] for n in notes)
    # sqlite file itself is a real DB
    assert sqlite3.connect(str(db)).execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 2


# --- AGENT 02: LIKE escaping / unique-index race / permissions -----------------


def test_search_escapes_like_percent():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Pct"), original_text="100% real progress")
    save_note(conn, document=make_doc(title="NoPct"), original_text="100X real progress")
    hits = search_notes(conn, "100%")
    assert len(hits) == 1 and hits[0]["title"] == "Pct"
    # bare % must match only the literal-% row, not everything
    bare = search_notes(conn, "%")
    assert {r["title"] for r in bare} == {"Pct"}


def test_search_escapes_like_underscore():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Under"), original_text="a_b literal")
    save_note(conn, document=make_doc(title="NoUnder"), original_text="axb literal")
    hits = search_notes(conn, "a_b")
    assert len(hits) == 1 and hits[0]["title"] == "Under"
    # bare _ must match only the literal-underscore row, not everything
    bare = search_notes(conn, "_")
    assert {r["title"] for r in bare} == {"Under"}


def test_search_escapes_like_backslash():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Slash"), original_text=r"a\b literal")
    save_note(conn, document=make_doc(title="NoSlash"), original_text="axb literal")
    hits = search_notes(conn, r"a\b")
    assert len(hits) == 1 and hits[0]["title"] == "Slash"


def test_partial_unique_index_exists():
    conn = mem_conn()
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_notes_message'"
    ).fetchone()
    assert row is not None
    assert "WHERE" in row["sql"]
    assert "guild_id<>''" in row["sql"]


def test_duplicate_message_race_falls_back_to_existing_id():
    conn = mem_conn()
    doc = make_doc()
    a = save_note(
        conn, document=doc, original_text="orig", guild_id="g", channel_id="c", message_id="m"
    )
    # Simulate a SELECT-then-INSERT race: raw duplicate must violate the index.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO notes(
                created_at, calendar_date, author_id, guild_id, channel_id,
                message_id, original_text, title, summary, map_type, full_json, kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "2026-09-16T10:00:00Z",
                "2026-09-16",
                "",
                "g",
                "c",
                "m",
                "race",
                doc.title,
                doc.summary,
                doc.map_type,
                doc.model_dump_json(),
                "text",
            ),
        )
    conn.rollback()
    # save_note must still return the existing id (IntegrityError fallback path).
    b = save_note(
        conn,
        document=doc,
        original_text="race CHANGED",
        guild_id="g",
        channel_id="c",
        message_id="m",
    )
    assert a == b


def test_empty_triplet_rows_are_not_deduplicated():
    conn = mem_conn()
    doc = make_doc()
    n1 = save_note(conn, document=doc, original_text="same")
    n2 = save_note(conn, document=doc, original_text="same")
    assert n1 != n2
    # partially-empty triplets are also excluded from the partial index
    p1 = save_note(
        conn, document=doc, original_text="same", guild_id="g", channel_id="", message_id="m"
    )
    p2 = save_note(
        conn, document=doc, original_text="same", guild_id="g", channel_id="", message_id="m"
    )
    assert p1 != p2


def test_db_file_permissions_best_effort(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX-only permission check")
    db = tmp_path / "secure_dir" / "t.db"
    conn = init_db(db)
    conn.close()
    try:
        dir_mode = stat.S_IMODE(os.stat(db.parent).st_mode)
        file_mode = stat.S_IMODE(os.stat(db).st_mode)
    except (OSError, NotImplementedError):
        pytest.skip("platform forbids permission check")
    assert dir_mode == 0o700
    assert file_mode == 0o600
    # :memory: must never crash hardening
    mem = init_db(":memory:")
    mem.close()


def test_viewer_shapes_stable(tmp_path):
    db = tmp_path / "shapes.db"
    conn = init_db(db)
    d1 = make_doc(title="S1", map_type="hierarchy")
    d2 = make_doc(title="S2", map_type="timeline")
    n1 = save_note(conn, document=d1, original_text="t1", created_at="2026-09-16T10:00:00Z")
    n2 = save_note(conn, document=d2, original_text="t2", created_at="2026-09-17T10:00:00Z")
    ingest_document(conn, n1, d1)
    ingest_document(conn, n2, d2)
    conn.close()

    out = tmp_path / "viewer"
    paths = export_viewer_data(db, out)
    assert set(paths) == {"days.json", "notes.json", "concepts.json", "graph.json"}

    days = json.loads((out / "days.json").read_text())
    notes = json.loads((out / "notes.json").read_text())
    concepts = json.loads((out / "concepts.json").read_text())
    graph = json.loads((out / "graph.json").read_text())

    assert days == [
        {"calendar_date": "2026-09-17", "note_count": 1},
        {"calendar_date": "2026-09-16", "note_count": 1},
    ]
    assert {n["id"] for n in notes} == {n1, n2}
    for n in notes:
        assert set(n) == {
            "id",
            "calendar_date",
            "created_at",
            "title",
            "summary",
            "map_type",
            "original_text",
            "kind",
            "author_id",
            "nodes",
            "relationships",
            "concepts",
        }
        assert isinstance(n["nodes"], list) and isinstance(n["relationships"], list)
        for c in n["concepts"]:
            assert set(c) == {"id", "canonical_name", "link_type"}
    by_id = {n["id"]: n for n in notes}
    assert by_id[n1]["map_type"] == "hierarchy"
    assert by_id[n2]["map_type"] == "timeline"
    assert by_id[n1]["nodes"][0]["label"] == "Rover"
    for c in concepts:
        assert set(c) == {"id", "canonical_name", "type", "note_count", "related_count"}
    assert set(graph) == {"nodes", "edges"}
    for gnode in graph["nodes"]:
        assert set(gnode) == {"id", "label", "type", "note_count"}
    for e in graph["edges"]:
        assert set(e) == {"source", "target", "type", "directed", "source_note_id"}


def test_viewer_injected_conn(tmp_path):
    conn = init_db(":memory:")
    doc = make_doc(title="Mem")
    nid = save_note(conn, document=doc, original_text="hello", created_at="2026-09-16T10:00:00Z")
    ingest_document(conn, nid, doc)

    out = tmp_path / "viewer"
    paths = export_viewer_data(":memory:", out, conn=conn)
    assert set(paths) == {"days.json", "notes.json", "concepts.json", "graph.json"}
    notes = json.loads((out / "notes.json").read_text())
    assert [n["id"] for n in notes] == [nid]
    assert notes[0]["title"] == "Mem"
    days = json.loads((out / "days.json").read_text())
    assert days == [{"calendar_date": "2026-09-16", "note_count": 1}]
    # injected connection must remain open (not closed by export)
    assert conn.execute("SELECT COUNT(*) AS n FROM notes").fetchone()["n"] == 1
    conn.close()


def test_viewer_legacy_corrupt_full_json(tmp_path):
    conn = init_db(":memory:")
    doc = make_doc(title="Good")
    good_id = save_note(conn, document=doc, original_text="good", created_at="2026-09-16T10:00:00Z")
    ingest_document(conn, good_id, doc)
    # legacy row: valid JSON but fails Note124Document schema (extra field forbidden)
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
    # corrupt row: not JSON at all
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

    out = tmp_path / "viewer"
    paths = export_viewer_data(":memory:", out, conn=conn)  # must not crash
    assert set(paths) == {"days.json", "notes.json", "concepts.json", "graph.json"}
    notes = json.loads((out / "notes.json").read_text())
    assert len(notes) == 3
    by_title = {n["title"]: n for n in notes}
    # good row still validates through schema path
    assert len(by_title["Good"]["nodes"]) == 2
    # legacy row falls back to raw json (extra field preserved, no crash)
    assert by_title["Legacy"]["nodes"][0]["extra_field"] == 1
    assert by_title["Legacy"]["relationships"] == []
    # corrupt row yields empty nodes/relationships, no crash
    assert by_title["Broken"]["nodes"] == []
    assert by_title["Broken"]["relationships"] == []
    conn.close()


# --- memory (Agent 03) ---------------------------------------------------------


def test_memory_alias_merge_on_reuse():
    conn = mem_conn()
    a = get_or_create_concept(conn, "Rover", "character", aliases=["Rov"])
    assert json.loads(a["aliases"]) == ["Rov"]
    b = get_or_create_concept(conn, "rover", "character", aliases=["The Rover", "Rov", "Rov"])
    assert int(b["id"]) == int(a["id"])
    merged = json.loads(b["aliases"])
    assert merged == sorted({"Rov", "The Rover"})
    assert merged == sorted(merged)
    # canonical name stays from first creation (no destructive rewrite)
    assert b["canonical_name"] == "Rover"
    # reuse without new aliases preserves existing aliases
    c = get_or_create_concept(conn, "ROVER")
    assert int(c["id"]) == int(a["id"])
    assert json.loads(c["aliases"]) == merged


def test_memory_reingest_idempotent():
    conn = mem_conn()
    doc = make_doc()
    n1 = save_note(conn, document=doc)
    stats1 = ingest_document(conn, n1, doc)

    def counts():
        n_concepts = conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0]
        n_links = conn.execute("SELECT COUNT(*) FROM note_concepts").fetchone()[0]
        n_rels = conn.execute("SELECT COUNT(*) FROM concept_relationships").fetchone()[0]
        return n_concepts, n_links, n_rels

    before = counts()
    assert before[0] == stats1["concept_count"] == 2
    assert before[1] == 2
    assert before[2] == stats1["relationship_count"] == 1

    stats2 = ingest_document(conn, n1, doc)
    after = counts()
    assert after == before
    assert stats2["concept_ids"] == stats1["concept_ids"]
    assert stats2["concept_count"] == stats1["concept_count"]
    assert stats2["relationship_count"] == stats1["relationship_count"]
