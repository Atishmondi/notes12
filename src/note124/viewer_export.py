"""Export SQLite memory into static viewer JSON payloads.

Historical viewing reads persisted data only — never re-runs Gemini.
Produces:
    days.json      [{calendar_date, note_count}]
    notes.json     [{id, calendar_date, created_at, title, summary, map_type,
                     original_text, kind, author_id, nodes, relationships,
                     concepts[]}]
    concepts.json  [{id, canonical_name, type, note_count, related_count}]
    graph.json     {nodes[{id,label,type,note_count}], edges[{source,target,
                     type,directed,source_note_id}]}
All references are validated (edges point at known concepts/notes).
"""

import json
import sqlite3
from pathlib import Path

from pydantic import ValidationError

from note124.memory import concepts_for_note
from note124.schema import Note124Document
from note124.store import init_db, list_days, list_notes


def _doc_nodes_relationships(full_json: str) -> tuple[list, list]:
    """Validate full_json via schema with safe fallback.

    - First tries Note124Document.model_validate_json for schema validation.
    - On validation failure, falls back to raw json.loads so export never
      crashes on legacy rows.
    - If both fail (e.g. corrupt JSON), returns ([], []).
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


def export_viewer_data(
    db_path: str | Path,
    out_dir: str | Path,
    *,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    owned = conn is None
    active = conn if conn is not None else init_db(db_path)
    try:
        days = list_days(active, limit=100000)

        # list_notes returns newest-first; paginate then restore oldest-first
        # order to match the historical export shape.
        all_notes: list = []
        offset = 0
        batch = 500
        while True:
            rows = list_notes(active, limit=batch, offset=offset)
            if not rows:
                break
            all_notes.extend(rows)
            offset += len(rows)
            if len(rows) < batch:
                break
        all_notes.sort(key=lambda r: int(r["id"]))

        notes: list[dict] = []
        for r in all_notes:
            nid = int(r["id"])
            nodes, relationships = _doc_nodes_relationships(r["full_json"])
            concepts = [
                {
                    "id": int(c["id"]),
                    "canonical_name": str(c["canonical_name"]),
                    "link_type": str(c["link_type"]),
                }
                for c in concepts_for_note(active, nid)
            ]
            notes.append(
                {
                    "id": nid,
                    "calendar_date": str(r["calendar_date"]),
                    "created_at": str(r["created_at"]),
                    "title": str(r["title"]),
                    "summary": str(r["summary"]),
                    "map_type": str(r["map_type"] or "graph"),
                    "original_text": str(r["original_text"] or ""),
                    "kind": str(r["kind"] or "text"),
                    "author_id": str(r["author_id"] or ""),
                    "nodes": nodes,
                    "relationships": relationships,
                    "concepts": concepts,
                }
            )

        # No public store/memory API enumerates all concepts with counts,
        # so raw SQL remains here (counts + ordered listing only).
        concepts_out: list[dict] = []
        for c in active.execute("SELECT * FROM concepts ORDER BY canonical_name").fetchall():
            cid = int(c["id"])
            n_notes = active.execute(
                "SELECT COUNT(*) AS n FROM note_concepts WHERE concept_id = ?", (cid,)
            ).fetchone()["n"]
            n_rel = active.execute(
                "SELECT COUNT(*) AS n FROM concept_relationships "
                "WHERE source_concept_id = ? OR target_concept_id = ?",
                (cid, cid),
            ).fetchone()["n"]
            concepts_out.append(
                {
                    "id": cid,
                    "canonical_name": str(c["canonical_name"]),
                    "type": str(c["type"]),
                    "note_count": int(n_notes),
                    "related_count": int(n_rel),
                }
            )

        concept_ids = {c["id"] for c in concepts_out}
        edges = []
        for e in active.execute("SELECT * FROM concept_relationships").fetchall():
            s, t = int(e["source_concept_id"]), int(e["target_concept_id"])
            if s not in concept_ids or t not in concept_ids:
                continue  # never emit dangling references
            edges.append(
                {
                    "source": s,
                    "target": t,
                    "type": str(e["relationship_type"]),
                    "directed": bool(e["directed"]),
                    "source_note_id": (
                        int(e["source_note_id"]) if e["source_note_id"] is not None else None
                    ),
                }
            )
        graph = {
            "nodes": [
                {
                    "id": c["id"],
                    "label": c["canonical_name"],
                    "type": c["type"],
                    "note_count": c["note_count"],
                }
                for c in concepts_out
            ],
            "edges": edges,
        }

        paths = {}
        for name, payload in (
            ("days.json", days),
            ("notes.json", notes),
            ("concepts.json", concepts_out),
            ("graph.json", graph),
        ):
            p = out / name
            p.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
            paths[name] = p
        return paths
    finally:
        if owned:
            active.close()


def main() -> None:
    import os

    from note124.store import default_db_path

    db = Path(os.environ.get("NOTE124_DB_PATH", str(default_db_path())))
    out = Path(os.environ.get("NOTE124_VIEWER_DIR", "web/data"))
    paths = export_viewer_data(db, out)
    print(f"exported {len(paths)} files to {out}")


if __name__ == "__main__":
    main()
