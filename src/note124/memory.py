"""Persistent concept/entity memory for Note124.

Pipeline (incremental, no full-DB-to-LLM):
    New note -> extract local concepts (nodes from Note124Document)
           -> retrieve relevant existing concepts (normalized lookup / LIKE)
           -> compare / link (exact normalized match reuses; else distinct)
           -> update memory (note_concepts + concept_relationships w/ provenance)

Ambiguity rule: when uncertain, prefer distinct concepts over merges.
No fuzzy merging, no destructive rewrites of historical branches.
"""

import json
import re
import sqlite3

from note124.schema import Note124Document
from note124.store import utcnow


def normalize_concept_name(name: str) -> str:
    """Lowercase, trim, collapse inner whitespace. Raises on empty."""
    if not isinstance(name, str):
        raise TypeError("concept name must be a string")
    norm = re.sub(r"\s+", " ", name.strip().lower())
    # strip surrounding punctuation that adds no meaning
    norm = norm.strip(" \t\"'`.,;:!?()[]{}")
    norm = re.sub(r"\s+", " ", norm).strip()
    if not norm:
        raise ValueError("concept name must not be empty")
    return norm


def get_or_create_concept(
    conn: sqlite3.Connection,
    canonical_name: str,
    concept_type: str = "concept",
    aliases: list[str] | None = None,
) -> sqlite3.Row:
    norm = normalize_concept_name(canonical_name)
    cur = conn.execute("SELECT * FROM concepts WHERE normalized_name = ?", (norm,))
    row = cur.fetchone()
    if row is not None:
        try:
            existing = json.loads(row["aliases"] or "[]")
        except (json.JSONDecodeError, TypeError):
            existing = []
        merged = sorted(set(existing) | set(aliases or []))
        conn.execute(
            "UPDATE concepts SET aliases = ?, updated_at = ? WHERE id = ?",
            (json.dumps(merged, ensure_ascii=False), utcnow(), row["id"]),
        )
        conn.commit()
        cur = conn.execute("SELECT * FROM concepts WHERE id = ?", (row["id"],))
        updated = cur.fetchone()
        assert updated is not None
        return updated
    ts = utcnow()
    alias_json = json.dumps(sorted(set(aliases or [])), ensure_ascii=False)
    cur = conn.execute(
        """
        INSERT INTO concepts(
            canonical_name, normalized_name, type, aliases, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            canonical_name.strip(),
            norm,
            (concept_type or "concept").strip() or "concept",
            alias_json,
            ts,
            ts,
        ),
    )
    conn.commit()
    cur = conn.execute("SELECT * FROM concepts WHERE id = ?", (cur.lastrowid,))
    row = cur.fetchone()
    assert row is not None
    return row


def find_relevant_concepts(
    conn: sqlite3.Connection, query: str, limit: int = 10
) -> list[sqlite3.Row]:
    """Simple SQLite keyword retrieval (LIKE). FTS5/vector DBs deferred."""
    if not query or not query.strip():
        return []
    q = query.strip().lower()
    pattern = f"%{q}%"
    cur = conn.execute(
        """
        SELECT * FROM concepts
        WHERE normalized_name LIKE ? ESCAPE '\\'
           OR canonical_name LIKE ? ESCAPE '\\' COLLATE NOCASE
        ORDER BY updated_at DESC LIMIT ?
        """,
        (pattern, pattern, limit),
    )
    return list(cur.fetchall())


def link_note_concept(
    conn: sqlite3.Connection,
    note_id: int,
    concept_id: int,
    relationship_type: str = "mentions",
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO note_concepts(note_id, concept_id, relationship_type)"
        " VALUES (?, ?, ?)",
        (note_id, concept_id, relationship_type or "mentions"),
    )
    conn.execute(
        "UPDATE concepts SET updated_at = ? WHERE id = ?",
        (utcnow(), concept_id),
    )
    conn.commit()


def add_concept_relationship(
    conn: sqlite3.Connection,
    source_concept_id: int,
    target_concept_id: int,
    relationship_type: str = "related_to",
    directed: bool = True,
    source_note_id: int | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO concept_relationships(
            source_concept_id, target_concept_id, relationship_type,
            directed, source_note_id
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            source_concept_id,
            target_concept_id,
            relationship_type or "related_to",
            1 if directed else 0,
            source_note_id,
        ),
    )
    conn.commit()
    if cur.lastrowid:
        return int(cur.lastrowid)
    cur = conn.execute(
        """
        SELECT id FROM concept_relationships
        WHERE source_concept_id=? AND target_concept_id=?
          AND relationship_type=?
          AND (source_note_id IS ? OR source_note_id = ?)
        """,
        (
            source_concept_id,
            target_concept_id,
            relationship_type or "related_to",
            source_note_id,
            source_note_id,
        ),
    )
    row = cur.fetchone()
    return int(row["id"]) if row else 0


def ingest_document(conn: sqlite3.Connection, note_id: int, document: Note124Document) -> dict:
    """Link one validated document into memory. Returns counts + concept ids.

    - Each node label becomes (or reuses) a concept via exact normalized match.
    - Each node links to the note (relationship_type='mentions').
    - Each document relationship becomes a concept_relationship with
      source_note_id=note_id provenance. Unknown node refs are skipped
      (schema validator should already prevent them).
    """
    node_to_concept: dict[str, int] = {}
    for node in document.nodes:
        concept = get_or_create_concept(conn, node.label, node.type)
        node_to_concept[node.id] = int(concept["id"])
        link_note_concept(conn, note_id, int(concept["id"]), "mentions")
    rel_count = 0
    for rel in document.relationships:
        src = node_to_concept.get(rel.source)
        dst = node_to_concept.get(rel.target)
        if src is None or dst is None:
            continue
        add_concept_relationship(conn, src, dst, rel.type, rel.directed, source_note_id=note_id)
        rel_count += 1
    return {
        "note_id": note_id,
        "concept_count": len(node_to_concept),
        "relationship_count": rel_count,
        "concept_ids": sorted(set(node_to_concept.values())),
    }


def concept_history(
    conn: sqlite3.Connection, concept_id: int, limit: int = 100
) -> list[sqlite3.Row]:
    """All notes mentioning a concept, oldest first (provenance)."""
    cur = conn.execute(
        """
        SELECT n.* FROM notes n
        JOIN note_concepts nc ON n.id = nc.note_id
        WHERE nc.concept_id = ?
        ORDER BY n.id ASC LIMIT ?
        """,
        (concept_id, limit),
    )
    return list(cur.fetchall())


def concepts_for_note(conn: sqlite3.Connection, note_id: int) -> list[sqlite3.Row]:
    cur = conn.execute(
        """
        SELECT c.*, nc.relationship_type AS link_type FROM concepts c
        JOIN note_concepts nc ON c.id = nc.concept_id
        WHERE nc.note_id = ?
        ORDER BY c.canonical_name
        """,
        (note_id,),
    )
    return list(cur.fetchall())


def related_concepts(
    conn: sqlite3.Connection, concept_id: int, limit: int = 50
) -> list[sqlite3.Row]:
    cur = conn.execute(
        """
        SELECT c.*, cr.relationship_type, cr.directed, cr.source_note_id,
               CASE WHEN cr.source_concept_id = ? THEN 'out' ELSE 'in' END AS direction
        FROM concept_relationships cr
        JOIN concepts c ON c.id = CASE
            WHEN cr.source_concept_id = ? THEN cr.target_concept_id
            ELSE cr.source_concept_id END
        WHERE cr.source_concept_id = ? OR cr.target_concept_id = ?
        LIMIT ?
        """,
        (concept_id, concept_id, concept_id, concept_id, limit),
    )
    return list(cur.fetchall())


def search_concepts(conn: sqlite3.Connection, query: str, limit: int = 10) -> list[sqlite3.Row]:
    return find_relevant_concepts(conn, query, limit)
