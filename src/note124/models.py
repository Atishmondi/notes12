"""Note124 new product: shared models and constants.

No graph concepts here. A note is one independently-useful captured item
plus AI-generated metadata (title/summary/tags/note_type). The original
user content is always preserved and is the ground truth.
"""

from typing import Literal

from pydantic import BaseModel, field_validator

NoteType = Literal["note", "idea", "reference", "question", "task", "study"]

VALID_NOTE_TYPES: frozenset[str] = frozenset(
    {"note", "idea", "reference", "question", "task", "study"}
)

SourceType = Literal["text", "image"]

MAX_TEXT_CHARS = 12000
MAX_TEXT_HINT_CHARS = 2000
MAX_SEARCH_QUERY_CHARS = 500
SUPPORTED_IMAGE_MIMETYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
MAX_IMAGE_BYTES = 20 * 1024 * 1024

# Tags: keep small and reusable. AI is asked for 2-5; we hard-cap on ingest.
MAX_TAGS_PER_NOTE = 5
FALLBACK_TAG = "untagged"


def normalize_tag(tag: str) -> str:
    """Lowercase, trim, strip leading '#', collapse inner whitespace to '-'."""
    t = tag.strip().lower()
    t = t.removeprefix("#")
    t = "-".join(t.split())
    return t.strip("-")


def normalize_tags(tags: list[str] | tuple[str, ...] | None) -> list[str]:
    """Clean, dedupe (order-preserving), and cap a tag list."""
    if not tags:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags:
        if not isinstance(raw, str):
            continue
        t = normalize_tag(raw)
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= MAX_TAGS_PER_NOTE:
            break
    return out


class AIResult(BaseModel):
    """Structured output of the single AI processing call per capture.

    `extracted_text` is only populated for image captures (transcribed text).
    An empty summary/tags is allowed (AI failure degrades gracefully);
    validation never raises on missing data -- it coerces to safe defaults.
    """

    title: str = ""
    summary: str = ""
    tags: list[str] = []
    note_type: str = "note"
    extracted_text: str = ""

    @field_validator("title", "summary", "extracted_text", mode="before")
    @classmethod
    def _coerce_str(cls, v: object) -> str:
        return v.strip() if isinstance(v, str) else ""

    @field_validator("tags", mode="before")
    @classmethod
    def _coerce_tags(cls, v: object) -> list[str]:
        if not isinstance(v, (list, tuple)):
            return []
        return normalize_tags([t for t in v if isinstance(t, str)])

    @field_validator("note_type", mode="before")
    @classmethod
    def _coerce_note_type(cls, v: object) -> str:
        v = v.strip().lower() if isinstance(v, str) else "note"
        return v if v in VALID_NOTE_TYPES else "note"


def note_to_dict(row: object) -> dict:
    """Convert a sqlite3.Row (or mapping) for the notes table to a plain dict.

    Parses JSON-encoded `tags` and `embedding` columns.
    """
    import json

    d = dict(row)  # type: ignore[arg-type]
    try:
        tags = json.loads(d.get("tags") or "[]")
        d["tags"] = tags if isinstance(tags, list) else []
    except (ValueError, TypeError):
        d["tags"] = []
    emb = d.get("embedding")
    if isinstance(emb, str) and emb:
        try:
            parsed = json.loads(emb)
            d["embedding"] = parsed if isinstance(parsed, list) else None
        except (ValueError, TypeError):
            d["embedding"] = None
    else:
        d["embedding"] = None
    return d
