"""Live smoke check: capture (text) -> search -> digest against a temp DB.

Requires GEMINI_API_KEY in the environment. Never touches the real DB.
Usage: uv run python scripts/smoke.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from note124 import capture, digest, scheduler, search, store
from note124.embeddings import embed_text


def main() -> int:
    if not os.environ.get("GEMINI_API_KEY"):
        print("GEMINI_API_KEY is not set; aborting.")
        return 2
    db = os.path.join(tempfile.mkdtemp(prefix="note124-smoke-"), "smoke.db")
    conn = store.init_db(db)
    user = "smoke-user"
    try:
        r = capture.capture_text(
            conn, user, "Sleep deprivation can reduce memory consolidation. Revisit this."
        )
        print(f"captured #{r['note_id']}: {r['title']} {r['tags']} ai_ok={r['ai_ok']}")
        if not r["ai_ok"]:
            print("AI call failed; aborting smoke test.")
            return 1
        hits = search.search_notes(conn, user, "things about sleeping", embed_fn=embed_text)
        print("search hits:", [(h["id"], h["title"]) for h in hits])
        if not hits or hits[0]["id"] != r["note_id"]:
            print("ERROR: expected the saved note ranked first.")
            return 1
        d = digest.build_digest(conn, user)
        print("digest:", d["note_count"], "notes;", [g["tag"] for g in d["groups"]])
        print("due:", scheduler.is_digest_due(conn, user))
        print("SMOKE OK")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
