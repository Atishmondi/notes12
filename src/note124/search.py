"""Unified offline search helper for Note124.

Thin wrapper over the existing LIKE-only APIs:

- notes:    :func:`note124.store.search_notes` (original_text/title/summary)
- concepts: :func:`note124.memory.search_concepts` (canonical/normalized names)

Offline/no-LLM guarantees: this module imports only ``sqlite3``,
``note124.store``, and ``note124.memory``. No Gemini/extractor, no network,
no vector DB, no embeddings, no FTS. Concepts/aliases beyond the canonical /
normalized name columns are not searched (matches current storage design).

Integration note (for Agent 05 discord_bot / Agent 15 viewer wiring,
do NOT edit those files here):
    from note124.search import unified_search
    from note124.store import init_db

    conn = init_db(db_path)
    try:
        result = unified_search(conn, query, limit=5)
        note_rows = result["notes"]       # list[sqlite3.Row] from store
        concept_rows = result["concepts"] # list[sqlite3.Row] from memory
    finally:
        conn.close()

Recommendation (NOT implemented): if LIKE ever becomes too slow, an FTS5
virtual table over notes(original_text, title, summary) would be a ~10-line
win (create virtual table + triggers + MATCH query). Deferred until needed;
LIKE is sufficient for current scale.
"""

import sqlite3

from note124.memory import search_concepts
from note124.store import search_notes

MAX_QUERY_LENGTH = 500
MAX_LIMIT = 100


def unified_search(
    conn: sqlite3.Connection, query: str, limit: int = 10
) -> dict[str, list[sqlite3.Row]]:
    """Search notes and concepts with one LIKE-only offline query.

    Args:
        conn: Open SQLite connection (uses existing ``search_*`` helpers).
        query: Raw user input. Blank (empty/whitespace-only), non-string,
            or longer than :data:`MAX_QUERY_LENGTH` returns empty results.
        limit: Per-category max rows (applied to notes and concepts
            independently). Non-positive returns empty; capped at
            :data:`MAX_LIMIT`.

    Returns:
        ``{"notes": [...], "concepts": [...]}`` where each list holds
        ``sqlite3.Row`` objects from the underlying helpers.
    """
    empty: dict[str, list[sqlite3.Row]] = {"notes": [], "concepts": []}
    if not isinstance(query, str):
        return empty
    if not query.strip():
        return empty
    if len(query) > MAX_QUERY_LENGTH:
        return empty
    try:
        n = int(limit)
    except (TypeError, ValueError):
        return empty
    if n <= 0:
        return empty
    n = min(n, MAX_LIMIT)
    return {
        "notes": search_notes(conn, query, limit=n),
        "concepts": search_concepts(conn, query, limit=n),
    }
