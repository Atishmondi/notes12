"""Shared pure inspection helpers for NOTE124.

Viewer has inspection UI but no shared Python API; Discord bot needs the
same data without formatting. These helpers return plain data (no embeds,
no Gemini calls) so both consumers can render independently.

Navigation contract (all derivable from returned ids):
    note.concepts[i].id        -> inspect_concept(concept_id)
    concept.related[i].id      -> inspect_concept(related concept id)
    concept.related[i].source_note_id -> inspect_note(note_id) (when not None)
    concept.history[i].note_id -> inspect_note(note_id)
    note.calendar_date / history[i].calendar_date -> day container
"""

import json
import sqlite3

from pydantic import ValidationError

from note124.memory import concept_history, concepts_for_note, related_concepts
from note124.schema import Note124Document
from note124.store import get_note


def _nodes_relationships(full_json: str) -> tuple[list, list]:
    """Parse nodes/relationships from full_json with safe fallback.

    - First tries Note124Document validation (schema path).
    - On validation failure, falls back to raw json.loads (legacy rows).
    - If both fail (corrupt JSON), returns ([], []); never raises.
    """
    try:
        doc = Note124Document.model_validate_json(full_json)
    except (ValidationError, ValueError, TypeError):
        doc = None
    if doc is not None:
        return (
            [n.model_dump() for n in doc.nodes],
            [r.model_dump() for r in doc.relationships],
        )
    try:
        raw = json.loads(full_json)
        if not isinstance(raw, dict):
            return [], []
        nodes = raw.get("nodes", [])
        relationships = raw.get("relationships", [])
        if not isinstance(nodes, list):
            nodes = []
        if not isinstance(relationships, list):
            relationships = []
        return nodes, relationships
    except (ValueError, TypeError, AttributeError):
        return [], []


def inspect_note(conn: sqlite3.Connection, note_id: int) -> dict | None:
    """Inspect one note. Returns None when the note does not exist.

    Returns dict with id, title, created_at, calendar_date, original_text,
    summary, map_type, kind, concepts[] (from memory, each with id for
    concept navigation), plus nodes[]/relationships[] parsed from full_json
    with safe corrupt-JSON fallback to [].
    """
    row = get_note(conn, note_id)
    if row is None:
        return None
    try:
        full_json = row["full_json"]
    except (KeyError, IndexError, TypeError):
        full_json = ""
    if not isinstance(full_json, str):
        full_json = ""
    nodes, relationships = _nodes_relationships(full_json)
    concepts = [
        {
            "id": int(c["id"]),
            "canonical_name": str(c["canonical_name"]),
            "type": str(c["type"]),
            "link_type": str(c["link_type"]),
        }
        for c in concepts_for_note(conn, int(row["id"]))
    ]
    return {
        "id": int(row["id"]),
        "title": str(row["title"] or ""),
        "created_at": str(row["created_at"] or ""),
        "calendar_date": str(row["calendar_date"] or ""),
        "original_text": str(row["original_text"] or ""),
        "summary": str(row["summary"] or ""),
        "map_type": str(row["map_type"] or "graph"),
        "kind": str(row["kind"] or "text"),
        "concepts": concepts,
        "nodes": nodes,
        "relationships": relationships,
    }


def inspect_concept(conn: sqlite3.Connection, concept_id: int) -> dict | None:
    """Inspect one concept. Returns None when the concept does not exist.

    Returns dict with id, canonical_name, type, aliases[], related[] (each
    with related-concept id + source_note_id for navigation), and history[]
    ({note_id, title, calendar_date} oldest first for note->day navigation).
    """
    cur = conn.execute("SELECT * FROM concepts WHERE id = ?", (concept_id,))
    row = cur.fetchone()
    if row is None:
        return None
    try:
        aliases = json.loads(row["aliases"] or "[]")
    except (json.JSONDecodeError, TypeError):
        aliases = []
    if not isinstance(aliases, list):
        aliases = []
    aliases = [str(a) for a in aliases]
    related = []
    for r in related_concepts(conn, int(row["id"])):
        note_ref = r["source_note_id"]
        related.append(
            {
                "id": int(r["id"]),
                "canonical_name": str(r["canonical_name"]),
                "type": str(r["type"]),
                "relationship_type": str(r["relationship_type"]),
                "directed": bool(r["directed"]),
                "direction": str(r["direction"]),
                "source_note_id": int(note_ref) if note_ref is not None else None,
            }
        )
    history = [
        {
            "note_id": int(n["id"]),
            "title": str(n["title"] or ""),
            "calendar_date": str(n["calendar_date"] or ""),
        }
        for n in concept_history(conn, int(row["id"]))
    ]
    return {
        "id": int(row["id"]),
        "canonical_name": str(row["canonical_name"]),
        "type": str(row["type"]),
        "aliases": aliases,
        "related": related,
        "history": history,
    }
