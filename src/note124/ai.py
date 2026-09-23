"""Note124 AI understanding: the ONLY AI module for the rebuilt product.

Each capture (text or image) gets exactly ONE structured Gemini call that
produces title/summary/tags/note_type (plus transcribed text for images).

Design notes:
- Every failure raises :class:`AIError` (missing key, bad input, API error,
  malformed output). The capture layer handles graceful fallback -- this
  module never returns fake data silently.
- An empty title AND empty summary is acceptable degraded output and is
  returned as-is; only a completely unusable (non-JSON) response raises.
- No Discord imports, no DB imports, no network at import time.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from note124.config import gemini_model, resolve_gemini_key
from note124.models import (
    MAX_IMAGE_BYTES,
    MAX_TEXT_CHARS,
    MAX_TEXT_HINT_CHARS,
    SUPPORTED_IMAGE_MIMETYPES,
    AIResult,
)


class AIError(Exception):
    """Raised for all AI failures: bad input, missing key, API error, bad output."""


_TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})

_NOTE_TYPE_CHOICES = "note, idea, reference, question, task, study"


def _strip_additional_properties(node: Any) -> Any:
    """Recursively drop ``additionalProperties`` keys (Gemini API rejects them)."""
    if isinstance(node, dict):
        return {
            key: _strip_additional_properties(value)
            for key, value in node.items()
            if key != "additionalProperties"
        }
    if isinstance(node, list):
        return [_strip_additional_properties(item) for item in node]
    return node


def _response_schema() -> dict[str, Any]:
    """JSON schema for structured output, derived from ``AIResult``."""
    return _strip_additional_properties(AIResult.model_json_schema())


def _error_code(exc: BaseException) -> int | None:
    """Extract an HTTP-ish status code from an API exception, if present."""
    code = getattr(exc, "code", getattr(exc, "status_code", None))
    if isinstance(code, bool):
        return None
    if isinstance(code, int):
        return code
    if isinstance(code, str):
        try:
            return int(code.strip())
        except (ValueError, AttributeError):
            return None
    return None


def _resolve_client(*, api_key: str | None, client: Any | None) -> Any:
    """Return the injected client, else build ``google.genai.Client`` (needs key)."""
    if client is not None:
        return client
    try:
        key = resolve_gemini_key(api_key)
    except RuntimeError as exc:
        raise AIError(str(exc)) from exc
    try:
        from google.genai import Client

        return Client(api_key=key)
    except Exception as exc:
        raise AIError(f"Could not create Gemini client: {exc}") from exc


def _generate_with_retry(
    client: Any,
    *,
    model: str,
    contents: Any,
    max_retries: int,
    retry_base_delay: float,
    sleep_fn: Callable[[float], None],
) -> Any:
    """Call ``generate_content`` once, retrying ONLY transient HTTP codes."""
    max_retries = max(0, int(max_retries))
    attempts = max_retries + 1
    for attempt in range(attempts):
        try:
            return client.models.generate_content(
                model=model,
                contents=contents,
                config={
                    "response_mime_type": "application/json",
                    "response_schema": _response_schema(),
                },
            )
        except Exception as exc:
            code = _error_code(exc)
            if code in _TRANSIENT_HTTP_CODES and attempt < max_retries:
                sleep_fn(retry_base_delay * (2**attempt))
                continue
            if code in _TRANSIENT_HTTP_CODES:
                raise AIError(
                    f"Gemini API transient error after {attempts} attempts (code {code}): {exc}"
                ) from exc
            raise AIError(f"Gemini API error: {exc}") from exc
    raise AIError("Gemini API error: no attempts made.")  # pragma: no cover


def _parse_result(response: Any) -> AIResult:
    """Parse the model response into ``AIResult``; raise ``AIError`` if unusable."""
    text = getattr(response, "text", None)
    raw = text.strip() if isinstance(text, str) else ""
    if not raw:
        raise AIError("Gemini returned an empty response.")
    try:
        return AIResult.model_validate_json(raw)
    except Exception:
        pass
    cleaned = raw
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        return AIResult.model_validate_json(cleaned)
    except Exception as exc:
        raise AIError(f"Gemini returned malformed JSON: {exc}") from exc


def _existing_tags_line(existing_tags: list[str] | tuple[str, ...] | None) -> str:
    tags = [t for t in (existing_tags or []) if isinstance(t, str) and t.strip()]
    if not tags:
        return "Existing tags: none yet -- create 2-5 broad, reusable ones."
    return (
        "Existing tags: "
        + ", ".join(tags)
        + ". Prefer reusing these when they fit; only invent new tags when "
        + "nothing existing fits."
    )


def _text_prompt(text: str, existing_tags: list[str] | tuple[str, ...] | None) -> str:
    return (
        "You are Note124's capture assistant. Analyze the captured text below and "
        "return a JSON object with keys: title, summary, tags, note_type, "
        "extracted_text.\n"
        "Rules:\n"
        "- title: concise (under ~80 chars), capturing the essence of the capture.\n"
        "- summary: 1-3 sentences covering ONLY information actually present in "
        "the captured text. If something is ambiguous, say so explicitly. Never "
        "guess or invent details.\n"
        "- tags: 2-5 broad, reusable, lowercase tags for future retrieval.\n"
        f"- note_type: exactly one of: {_NOTE_TYPE_CHOICES}.\n"
        '- extracted_text: always "" for text captures.\n'
        f"{_existing_tags_line(existing_tags)}\n"
        'Captured text:\n"""\n'
        f"{text}\n"
        '"""'
    )


def _image_prompt(text_hint: str, existing_tags: list[str] | tuple[str, ...] | None) -> str:
    hint_line = f"User hint: {text_hint}\n" if text_hint.strip() else ""
    return (
        "You are Note124's capture assistant. An image was captured (attached). "
        "Return a JSON object with keys: title, summary, tags, note_type, "
        "extracted_text.\n"
        "Rules:\n"
        "- extracted_text: transcribe ONLY text actually visible and readable in "
        "the image. Never guess at illegible content; omit what you cannot "
        "confidently read.\n"
        "- title: concise title for the image note.\n"
        "- summary: 1-3 sentences describing ONLY what is actually visible or "
        "known. If something is ambiguous, say so explicitly. Never invent details.\n"
        "- tags: 0-5 broad, reusable, lowercase tags for future retrieval.\n"
        f"- note_type: exactly one of: {_NOTE_TYPE_CHOICES}.\n"
        "- If the image content cannot be confidently read at all, return EXACTLY: "
        'title "Untitled image note", summary "Image saved, but I couldn\'t '
        'confidently extract its contents.", tags [], note_type "note", '
        'extracted_text "".\n'
        f"{_existing_tags_line(existing_tags)}\n"
        f"{hint_line}"
        "Describe the attached image now."
    )


def process_text(
    text: str,
    *,
    api_key: str | None = None,
    model: str | None = None,
    client: Any | None = None,
    existing_tags: list[str] | tuple[str, ...] | None = None,
    max_retries: int = 2,
    retry_base_delay: float = 1.0,
    sleep: Callable[[float], None] | None = None,
) -> AIResult:
    """Run the single structured Gemini call for a text capture."""
    if not isinstance(text, str) or not text.strip():
        raise AIError("text must be a non-empty string.")
    if len(text) > MAX_TEXT_CHARS:
        raise AIError(f"text is {len(text)} chars; limit is {MAX_TEXT_CHARS}.")
    resolved_client = _resolve_client(api_key=api_key, client=client)
    model_name = model or gemini_model()
    sleep_fn = time.sleep if sleep is None else sleep
    response = _generate_with_retry(
        resolved_client,
        model=model_name,
        contents=_text_prompt(text, existing_tags),
        max_retries=max_retries,
        retry_base_delay=retry_base_delay,
        sleep_fn=sleep_fn,
    )
    return _parse_result(response)


def process_image(
    image_bytes: bytes,
    *,
    mime_type: str = "image/png",
    text_hint: str = "",
    api_key: str | None = None,
    model: str | None = None,
    client: Any | None = None,
    existing_tags: list[str] | tuple[str, ...] | None = None,
    max_retries: int = 2,
    retry_base_delay: float = 1.0,
    sleep: Callable[[float], None] | None = None,
) -> AIResult:
    """Run the single structured multimodal Gemini call for an image capture."""
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        raise AIError("image_bytes must be non-empty bytes.")
    if mime_type not in SUPPORTED_IMAGE_MIMETYPES:
        raise AIError(
            f"Unsupported image mime type {mime_type!r}; "
            f"supported: {sorted(SUPPORTED_IMAGE_MIMETYPES)}."
        )
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise AIError(f"image is {len(image_bytes)} bytes; limit is {MAX_IMAGE_BYTES}.")
    if not isinstance(text_hint, str):
        raise AIError("text_hint must be a string.")
    if len(text_hint) > MAX_TEXT_HINT_CHARS:
        raise AIError(f"text_hint is {len(text_hint)} chars; limit is {MAX_TEXT_HINT_CHARS}.")
    try:
        from google.genai.types import Part
    except Exception as exc:
        raise AIError(f"Could not load Gemini types: {exc}") from exc
    resolved_client = _resolve_client(api_key=api_key, client=client)
    model_name = model or gemini_model()
    sleep_fn = time.sleep if sleep is None else sleep
    contents = [
        _image_prompt(text_hint, existing_tags),
        Part.from_bytes(data=bytes(image_bytes), mime_type=mime_type),
    ]
    response = _generate_with_retry(
        resolved_client,
        model=model_name,
        contents=contents,
        max_retries=max_retries,
        retry_base_delay=retry_base_delay,
        sleep_fn=sleep_fn,
    )
    return _parse_result(response)
