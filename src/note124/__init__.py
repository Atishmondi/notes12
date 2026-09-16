"""Note124 package.

V0: locked data contract + Gemini text extraction.
V1: thin Discord layer over the extraction interface.
V2: image-bytes extraction via direct Gemini multimodal input.
Memory: SQLite persistence + concept graph (daily containers + provenance).
"""

from note124.extractor import (
    DEFAULT_MODEL,
    GeminiExtractionError,
    extract_notes,
    extract_notes_from_image,
)
from note124.schema import MapType, Note124Document, Note124Node, Note124Relationship

__all__ = [
    "DEFAULT_MODEL",
    "GeminiExtractionError",
    "MapType",
    "Note124Document",
    "Note124Node",
    "Note124Relationship",
    "__version__",
    "extract_notes",
    "extract_notes_from_image",
]

__version__ = "0.1.0"
