"""Embedding utilities for the rebuilt Note124 product.

Personal Discord capture bot. No knowledge-graph concepts here.

This module wraps the Gemini text-embedding API with a small, testable
surface:

- :class:`EmbeddingError` for all embedding failures.
- :func:`embed_text` — embed a single string via ``google.genai``.
- :func:`cosine_similarity` — pure cosine similarity, never raises.
- :func:`searchable_text` — pure helper combining note fields for embedding.

No network I/O happens at import time. The ``google.genai`` client is
constructed lazily inside :func:`embed_text` (or an injected test double
is used instead).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence

MAX_EMBED_CHARS = 8000

TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class EmbeddingError(Exception):
    """Raised for any embedding failure (validation, API, or parse error)."""


def _extract_status_code(exc: BaseException) -> int | None:
    """Best-effort extraction of an HTTP status code from an exception.

    Checks ``code`` / ``status_code`` / ``status`` attributes (as used by
    google-genai / httpx style errors), following ``__cause__`` /
    ``__context__`` chains. Returns ``None`` when no code is found.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for attr in ("code", "status_code", "status"):
            try:
                value = getattr(current, attr, None)
            except Exception:
                value = None
            if value is None or isinstance(value, bool):
                continue
            try:
                return int(value)  # handles int and numeric strings like "429"
            except (TypeError, ValueError):
                # Try a leading-int parse for values like "429 Too Many Requests".
                try:
                    return int(str(value).strip().split()[0])
                except (TypeError, ValueError, IndexError):
                    continue
        nxt = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
        current = nxt if isinstance(nxt, BaseException) else None
    return None


def _is_transient(exc: BaseException) -> bool:
    return _extract_status_code(exc) in TRANSIENT_STATUS_CODES


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Pure cosine similarity in [-1.0, 1.0].

    Returns 0.0 for empty inputs, length mismatches, zero vectors, or any
    non-numeric data. Never raises.
    """
    try:
        if a is None or b is None:  # type: ignore[unreachable]
            return 0.0
        try:
            len_a = len(a)  # type: ignore[arg-type]
            len_b = len(b)  # type: ignore[arg-type]
        except Exception:
            return 0.0
        if len_a == 0 or len_b == 0 or len_a != len_b:
            return 0.0
        dot = 0.0
        norm_a = 0.0
        norm_b = 0.0
        for x, y in zip(a, b):
            xf = float(x)  # type: ignore[arg-type]
            yf = float(y)  # type: ignore[arg-type]
            dot += xf * yf
            norm_a += xf * xf
            norm_b += yf * yf
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        denom = math.sqrt(norm_a) * math.sqrt(norm_b)
        if denom == 0.0:
            return 0.0
        value = dot / denom
        if not math.isfinite(value):
            return 0.0
        if value > 1.0:
            value = 1.0
        elif value < -1.0:
            value = -1.0
        return float(value)
    except Exception:
        return 0.0


def searchable_text(
    title: str,
    summary: str,
    original_content: str,
    extracted_text: str = "",
    tags: tuple[str, ...] | list[str] = (),
) -> str:
    """Combine note fields into a single string suitable for embedding.

    Pure function: skips empty/blank fields, never raises on ``None`` input.
    """
    parts: list[str] = []

    def _clean(value: object) -> str:
        if not isinstance(value, str):
            return ""
        return value.strip()

    t = _clean(title)
    if t:
        parts.append(f"Title: {t}")
    s = _clean(summary)
    if s:
        parts.append(f"Summary: {s}")
    o = _clean(original_content)
    if o:
        parts.append(f"Content: {o}")
    e = _clean(extracted_text)
    if e:
        parts.append(f"Extracted: {e}")
    try:
        if isinstance(tags, str):
            tag_items: Sequence[object] = [tags]
        elif tags is None:
            tag_items = []
        else:
            tag_items = list(tags)  # type: ignore[arg-type]
    except Exception:
        tag_items = []
    cleaned_tags: list[str] = []
    try:
        for raw in tag_items:
            if isinstance(raw, str) and raw.strip():
                cleaned_tags.append(raw.strip())
    except Exception:
        cleaned_tags = []
    if cleaned_tags:
        parts.append(f"Tags: {', '.join(cleaned_tags)}")
    return "\n".join(parts)


def embed_text(
    text: str,
    *,
    api_key: str | None = None,
    model: str | None = None,
    client: object = None,
    max_retries: int = 1,
    retry_base_delay: float = 1.0,
    sleep: Callable[[float], None] | None = None,
) -> list[float]:
    """Embed ``text`` with the Gemini embedding API.

    Args:
        text: Non-empty input. Longer inputs are truncated to
            :data:`MAX_EMBED_CHARS` chars (no error on long input).
        api_key: Explicit Gemini key. Ignored when ``client`` is injected.
            Falls back to ``GEMINI_API_KEY`` env var.
        model: Embedding model name. Falls back to
            ``config.gemini_embed_model()``.
        client: Injected ``google.genai.Client`` (or test double with
            ``client.models.embed_content``). Needs no key when provided.
        max_retries: Retries after the initial attempt for transient HTTP
            statuses only. ``0`` means no retries.
        retry_base_delay: Base delay in seconds; retry ``i`` sleeps
            ``retry_base_delay * 2**i``.
        sleep: Injectable sleep callable (defaults to :func:`time.sleep`).

    Returns:
        The embedding vector as ``list[float]``.

    Raises:
        EmbeddingError: On validation failure, empty API responses, or any
            API error (after exhausting transient retries).
    """
    if not isinstance(text, str) or not text.strip():
        raise EmbeddingError("text must be a non-empty string")
    content = text[:MAX_EMBED_CHARS]

    if isinstance(model, str) and model.strip():
        resolved_model = model.strip()
    else:
        from note124.config import gemini_embed_model

        resolved_model = gemini_embed_model()

    try:
        max_retries_int = int(max_retries)
    except (TypeError, ValueError):
        max_retries_int = 1
    max_retries_int = max(0, max_retries_int)
    try:
        base_delay = float(retry_base_delay)
    except (TypeError, ValueError):
        base_delay = 1.0
    if base_delay < 0:
        base_delay = 0.0
    sleep_fn: Callable[[float], None] = sleep if callable(sleep) else time.sleep

    resolved_client: object = client
    if resolved_client is None:
        try:
            from note124.config import resolve_gemini_key
        except Exception as exc:
            raise EmbeddingError(f"cannot resolve Gemini key: {exc}") from exc
        try:
            key = resolve_gemini_key(api_key)
        except RuntimeError as exc:
            raise EmbeddingError(str(exc)) from exc
        try:
            from google.genai import Client  # lazy: no network at import
        except Exception as exc:
            raise EmbeddingError(f"google-genai is not available: {exc}") from exc
        try:
            resolved_client = Client(api_key=key)
        except Exception as exc:
            raise EmbeddingError(f"failed to create Gemini client: {exc}") from exc

    last_error: BaseException | None = None
    attempts = max_retries_int + 1
    for attempt in range(attempts):
        try:
            models = getattr(resolved_client, "models", None)
            if models is None:
                raise EmbeddingError("embedding client has no 'models' attribute")
            embed_content = getattr(models, "embed_content", None)
            if not callable(embed_content):
                raise EmbeddingError("embedding client has no callable 'models.embed_content'")
            response = embed_content(model=resolved_model, contents=content)
            embeddings = getattr(response, "embeddings", None)
            if not embeddings:
                raise EmbeddingError("empty embedding response")
            first = embeddings[0]
            values = getattr(first, "values", None)
            if values is None:
                raise EmbeddingError("empty embedding response")
            try:
                vector = [float(x) for x in values]
            except (TypeError, ValueError) as exc:
                raise EmbeddingError(f"invalid embedding values: {exc}") from exc
            if not vector:
                raise EmbeddingError("empty embedding response")
            return vector
        except EmbeddingError:
            raise
        except Exception as exc:
            last_error = exc
            is_transient = _is_transient(exc)
            is_last = attempt >= attempts - 1
            if not is_transient or is_last:
                raise EmbeddingError(str(exc) or exc.__class__.__name__) from exc
            delay = base_delay * (2**attempt)
            try:
                sleep_fn(delay)
            except Exception:
                pass
    # Unreachable in practice, but keeps type-checkers happy.
    raise EmbeddingError(str(last_error) if last_error else "embedding failed")
