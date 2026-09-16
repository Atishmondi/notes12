"""Gemini structured extraction (V0 text + V2 image).

Narrow scope: raw text or image bytes -> Gemini -> structured Note124 JSON
-> Note124Document. Bounded retries for transient errors only.
No Discord, frontend, or database.
"""

import os
import time
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from note124.schema import Note124Document

DEFAULT_MODEL = "gemini-3.6-flash"

MAX_TEXT_CHARS = 12000
MAX_TEXT_HINT_CHARS = 2000

REL_RULES = """Rules:
- relationships are the source of truth; map_type is only a rendering hint
- node type is AI-chosen free-form; relationship type is AI-chosen free-form
- node ids are unique slugs; relationship source/target must reference node ids
- node descriptions are short (1-2 sentences)
- no extra fields, no markdown, no explanation
"""

EXTRACTION_INSTRUCTIONS = (
    """Transform the supplied text into a Note124 knowledge map.

Return ONLY a single JSON object with exactly these fields:
- title: string
- summary: string
- map_type: one of hierarchy, timeline, cause_effect, comparison, graph (rendering hint)
- nodes: array of {id, label, type, description}
- relationships: array of {source, target, type, directed}

"""
    + REL_RULES
)


class GeminiExtractionError(Exception):
    """Clean error for extraction failures (config, API, or validation)."""


def build_extraction_prompt(text: str) -> str:
    """Combine fixed instructions with the raw text. Pure function (no I/O)."""
    if not isinstance(text, str) or not text.strip():
        raise GeminiExtractionError("input text must be a non-empty string")
    if len(text) > MAX_TEXT_CHARS:
        raise GeminiExtractionError(
            f"input text is {len(text)} chars; limit is {MAX_TEXT_CHARS} chars"
        )
    return f"{EXTRACTION_INSTRUCTIONS}\nText:\n{text.strip()}"


# Image input (V2): direct Gemini multimodal bytes, no OCR preprocessing.
SUPPORTED_IMAGE_MIMETYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # Gemini inline-data limit per file.

IMAGE_EXTRACTION_INSTRUCTIONS = (
    """Transform the attached image into a Note124 knowledge map.

Transcribe and interpret what is actually visible in the image. Do not invent
content that is not present; ignore UI chrome and watermarks.

Return ONLY a single JSON object with exactly these fields:
- title: string
- summary: string
- map_type: one of hierarchy, timeline, cause_effect, comparison, graph (rendering hint)
- nodes: array of {id, label, type, description}
- relationships: array of {source, target, type, directed}

"""
    + REL_RULES
)


def build_image_extraction_prompt(text_hint: str = "") -> str:
    """Combine fixed image instructions with optional accompanying text as context."""
    if isinstance(text_hint, str) and len(text_hint) > MAX_TEXT_HINT_CHARS:
        raise GeminiExtractionError(
            f"text_hint is {len(text_hint)} chars; limit is {MAX_TEXT_HINT_CHARS} chars"
        )
    prompt = IMAGE_EXTRACTION_INSTRUCTIONS
    if isinstance(text_hint, str) and text_hint.strip():
        prompt += f"\nAdditional context supplied with the image:\n{text_hint.strip()}\n"
    return prompt


def _strip_unsupported_schema_keywords(schema: Any) -> Any:
    """Recursively drop schema keywords the Gemini Developer API rejects.

    Our models emit `additionalProperties: false` via `extra="forbid"`, but the
    Developer API's response_schema does not accept that keyword (it fails with
    INVALID_ARGUMENT). Application-side validation still forbids extra fields.
    """
    if isinstance(schema, dict):
        return {
            key: _strip_unsupported_schema_keywords(value)
            for key, value in schema.items()
            if key not in ("additionalProperties", "additional_properties")
        }
    if isinstance(schema, list):
        return [_strip_unsupported_schema_keywords(item) for item in schema]
    return schema


def response_schema() -> dict[str, Any]:
    """JSON Schema derived from the locked model, sanitized for the Gemini API."""
    return _strip_unsupported_schema_keywords(Note124Document.model_json_schema())


def _check_retry_params(max_retries: int, retry_base_delay: float) -> None:
    """Reject retry misconfiguration before any network I/O."""
    if not isinstance(max_retries, int) or isinstance(max_retries, bool) or max_retries < 0:
        raise GeminiExtractionError("max_retries must be a non-negative integer")
    if not isinstance(retry_base_delay, (int, float)) or retry_base_delay < 0:
        raise GeminiExtractionError("retry_base_delay must be a non-negative number")


def _request_with_retry(
    active_client: Any,
    *,
    model: str,
    contents: Any,
    config: dict[str, Any],
    max_retries: int,
    retry_base_delay: float,
    sleep_fn: Callable[[float], None],
) -> Any:
    """Single bounded-retry wrapper around generate_content. Shared by text/image."""
    attempts = 0
    while True:
        attempts += 1
        try:
            return active_client.models.generate_content(
                model=model, contents=contents, config=config
            )
        except GeminiExtractionError:
            raise
        except Exception as exc:
            if attempts > max_retries or not _is_transient_error(exc):
                if attempts == 1:
                    raise GeminiExtractionError(f"Gemini request failed: {exc}") from exc
                raise GeminiExtractionError(
                    f"Gemini request failed after {attempts} attempts: {exc}"
                ) from exc
            sleep_fn(retry_base_delay * (2 ** (attempts - 1)))


def _validate_response(response: Any) -> Note124Document:
    """Parse + validate one generate_content response. Shared by text/image."""
    raw = getattr(response, "text", None)
    if not isinstance(raw, str) or not raw.strip():
        raise GeminiExtractionError("Gemini returned an empty response")

    try:
        doc = Note124Document.model_validate_json(raw)
    except ValidationError as exc:
        raise GeminiExtractionError(f"Gemini output failed validation: {exc}") from exc
    if not doc.title.strip() or not doc.summary.strip():
        raise GeminiExtractionError(
            "Gemini returned degenerate output: title and summary must be non-empty"
        )
    if len(doc.nodes) == 0:
        raise GeminiExtractionError("Gemini returned degenerate output: nodes must be non-empty")
    return doc


def _resolve_api_key(explicit_key: str | None) -> str:
    key = (explicit_key or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        raise GeminiExtractionError(
            "GEMINI_API_KEY is not set. Export it or pass api_key explicitly."
        )
    return key


def _resolve_client(client: Any | None, api_key: str | None) -> Any:
    """Return the injected client, or build one (requiring an API key).

    An explicitly injected client never requires an API key — useful for
    tests and offline use.
    """
    if client is not None:
        return client
    return _create_client(_resolve_api_key(api_key))


def _create_client(api_key: str) -> Any:
    from google import genai

    return genai.Client(api_key=api_key)


# HTTP statuses worth one more attempt. Mirrors the SDK's APIError.code surface:
# 429 arrives as ClientError and 5xx as ServerError, so match on code, not class.
_TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


def _is_transient_error(exc: Exception) -> bool:
    """True only for retryable server/rate-limit failures (never auth/config)."""
    code = getattr(exc, "code", getattr(exc, "status_code", None))
    return isinstance(code, int) and not isinstance(code, bool) and code in _TRANSIENT_HTTP_CODES


def extract_notes(
    text: str,
    *,
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    client: Any | None = None,
    max_retries: int = 2,
    retry_base_delay: float = 1.0,
    sleep: Callable[[float], None] | None = None,
) -> Note124Document:
    """Extract a validated Note124Document from raw text via Gemini.

    Retries transient failures (HTTP 429/500/502/503/504) up to `max_retries`
    times with exponential backoff (`retry_base_delay * 2**n` seconds).
    `sleep` is injectable so tests stay deterministic (defaults to time.sleep).
    """
    if not isinstance(text, str) or not text.strip():
        raise GeminiExtractionError("input text must be a non-empty string")
    if len(text) > MAX_TEXT_CHARS:
        raise GeminiExtractionError(
            f"input text is {len(text)} chars; limit is {MAX_TEXT_CHARS} chars"
        )
    _check_retry_params(max_retries, retry_base_delay)

    active_client = _resolve_client(client, api_key)
    prompt = build_extraction_prompt(text)
    config = {
        "response_mime_type": "application/json",
        "response_schema": response_schema(),
    }
    sleep_fn = sleep if sleep is not None else time.sleep

    response = _request_with_retry(
        active_client,
        model=model,
        contents=prompt,
        config=config,
        max_retries=max_retries,
        retry_base_delay=retry_base_delay,
        sleep_fn=sleep_fn,
    )
    return _validate_response(response)


def extract_notes_from_image(
    image_bytes: bytes,
    *,
    mime_type: str = "image/png",
    text_hint: str = "",
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    client: Any | None = None,
    max_retries: int = 2,
    retry_base_delay: float = 1.0,
    sleep: Callable[[float], None] | None = None,
) -> Note124Document:
    """Extract a validated Note124Document from image bytes via Gemini multimodal input.

    Image bytes are passed directly to the model (no OCR preprocessing).
    `text_hint` is optional accompanying text, used only as extra context.
    Shares retry/parse/validation logic with extract_notes().
    """
    if not isinstance(image_bytes, (bytes, bytearray)) or len(image_bytes) == 0:
        raise GeminiExtractionError("image_bytes must be non-empty bytes")
    if mime_type not in SUPPORTED_IMAGE_MIMETYPES:
        raise GeminiExtractionError(
            f"unsupported image mime_type {mime_type!r}; "
            f"expected one of {sorted(SUPPORTED_IMAGE_MIMETYPES)}"
        )
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise GeminiExtractionError(
            f"image is {len(image_bytes)} bytes; limit is {MAX_IMAGE_BYTES} bytes"
        )
    if isinstance(text_hint, str) and len(text_hint) > MAX_TEXT_HINT_CHARS:
        raise GeminiExtractionError(
            f"text_hint is {len(text_hint)} chars; limit is {MAX_TEXT_HINT_CHARS} chars"
        )
    _check_retry_params(max_retries, retry_base_delay)

    from google.genai.types import Part

    active_client = _resolve_client(client, api_key)
    contents = [
        build_image_extraction_prompt(text_hint),
        Part.from_bytes(data=bytes(image_bytes), mime_type=mime_type),
    ]
    config = {
        "response_mime_type": "application/json",
        "response_schema": response_schema(),
    }
    sleep_fn = sleep if sleep is not None else time.sleep

    response = _request_with_retry(
        active_client,
        model=model,
        contents=contents,
        config=config,
        max_retries=max_retries,
        retry_base_delay=retry_base_delay,
        sleep_fn=sleep_fn,
    )
    return _validate_response(response)
