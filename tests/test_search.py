"""Offline tests for note124.search.unified_search.

No network, no Gemini, no embeddings/FTS. All fixtures synthetic.
"""

from pathlib import Path
from typing import Any, cast

from note124.memory import get_or_create_concept
from note124.schema import Note124Document
from note124.search import MAX_QUERY_LENGTH, unified_search
from note124.store import init_db, save_note


def make_doc(title="T", summary="S"):
    return Note124Document.model_validate(
        {
            "title": title,
            "summary": summary,
            "map_type": "graph",
            "nodes": [
                {"id": "a", "label": "Rover", "type": "character", "description": "d"},
            ],
            "relationships": [],
        }
    )


def mem_conn():
    return init_db(":memory:")


def test_notes_match():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Alpha"), original_text="rover theory notes")
    save_note(conn, document=make_doc(title="Beta"), original_text="unrelated picnic")
    result = unified_search(conn, "rover")
    assert set(result) == {"notes", "concepts"}
    assert [r["title"] for r in result["notes"]] == ["Alpha"]
    conn.close()


def test_concepts_match():
    conn = mem_conn()
    get_or_create_concept(conn, "Wuthering Waves", "game")
    get_or_create_concept(conn, "Lucy", "character")
    result = unified_search(conn, "wuthering")
    assert [r["canonical_name"] for r in result["concepts"]] == ["Wuthering Waves"]
    conn.close()


def test_unified_returns_both_categories():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Rover Note"), original_text="about rover")
    get_or_create_concept(conn, "Rover", "character")
    result = unified_search(conn, "rover")
    assert len(result["notes"]) == 1
    assert any(r["canonical_name"] == "Rover" for r in result["concepts"])
    conn.close()


def test_blank_queries_return_empty():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Alpha"), original_text="rover theory")
    get_or_create_concept(conn, "Rover")
    for blank in ("", "   ", "\t\n "):
        result = unified_search(conn, blank)
        assert result == {"notes": [], "concepts": []}
    # non-string input is also treated as blank (no crash)
    assert unified_search(conn, cast(Any, None)) == {"notes": [], "concepts": []}
    conn.close()


def test_oversize_query_returns_empty():
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Alpha"), original_text="rover theory")
    get_or_create_concept(conn, "Rover")
    long_query = "x" * (MAX_QUERY_LENGTH + 1)
    assert len(long_query) > MAX_QUERY_LENGTH
    assert unified_search(conn, long_query) == {"notes": [], "concepts": []}
    # boundary: exactly MAX_QUERY_LENGTH still executes (no crash, list result)
    boundary = "x" * MAX_QUERY_LENGTH
    result = unified_search(conn, boundary)
    assert set(result) == {"notes", "concepts"}
    conn.close()


def test_limit_is_respected():
    conn = mem_conn()
    for i in range(5):
        save_note(conn, document=make_doc(title=f"N{i}"), original_text="rover common")
    result = unified_search(conn, "rover", limit=2)
    assert len(result["notes"]) == 2
    assert unified_search(conn, "rover", limit=0) == {"notes": [], "concepts": []}
    conn.close()


def test_no_gemini_guarantee_no_extractor_import():
    # Static guarantee: search.py import graph must stay offline (no
    # extractor/Gemini/network/embedding/FTS imports). Docstring prose may
    # mention these words (e.g. "no embeddings"), so scan imports via AST.
    import ast

    src = (Path(__file__).resolve().parents[1] / "src" / "note124" / "search.py").read_text()
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.lower())
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.lower())
            for alias in node.names:
                imported.add(alias.name.lower())
    blob = " ".join(sorted(imported))
    for forbidden in (
        "extractor",
        "genai",
        "gemini",
        "requests",
        "httpx",
        "urllib",
        "socket",
        "embedding",
        "fts",
    ):
        assert forbidden not in blob, f"search.py must not import {forbidden!r}: {imported!r}"
    assert imported <= {
        "sqlite3",
        "note124.store",
        "note124.memory",
        "search_notes",
        "search_concepts",
    }, f"unexpected search.py imports: {sorted(imported)}"
    # Dynamic guarantee: the search module object itself holds no extractor /
    # Gemini / network references, and unified_search runs with LLM keys stripped.
    import sys

    import note124.search as search_mod

    for attr_name in dir(search_mod):
        assert "extractor" not in attr_name.lower(), attr_name
        assert "genai" not in attr_name.lower(), attr_name
        assert "gemini" not in attr_name.lower(), attr_name
    conn = mem_conn()
    save_note(conn, document=make_doc(title="Alpha"), original_text="rover offline")
    import os
    from unittest import mock

    with mock.patch.dict(os.environ, {}, clear=False):
        for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_GENAI_API_KEY"):
            with mock.patch.dict(os.environ):
                os.environ.pop(key, None)
                result = unified_search(conn, "rover")
    assert len(result["notes"]) == 1
    assert "unified_search" in dir(search_mod)
    assert "search_notes" in dir(sys.modules["note124.store"])
    conn.close()
