"""Offline tests for the AI module (fake Gemini client, no network)."""

import json

import pytest

from note124.ai import AIError, process_image, process_text
from note124.models import MAX_TEXT_CHARS

GOOD_JSON = json.dumps(
    {
        "title": "Shopping List",
        "summary": "Buy milk and eggs.",
        "tags": ["groceries", "errands"],
        "note_type": "task",
        "extracted_text": "",
    }
)


class ApiError(Exception):
    def __init__(self, msg, code):
        super().__init__(msg)
        self.code = code


class FakeResponse:
    def __init__(self, text):
        self.text = text


class FakeModels:
    def __init__(self, handler):
        self._handler = handler
        self.calls = 0
        self.last_kwargs = None

    def generate_content(self, **kwargs):
        self.calls += 1
        self.last_kwargs = kwargs
        return self._handler(kwargs, self.calls)


class FakeClient:
    def __init__(self, handler):
        self.models = FakeModels(handler)


def _ok_handler(payload=GOOD_JSON):
    def _handle(_kwargs, _call):
        return FakeResponse(payload)

    return _handle


def test_process_text_happy_path():
    client = FakeClient(_ok_handler())
    result = process_text("buy milk and eggs", client=client)
    assert result.title == "Shopping List"
    assert result.summary == "Buy milk and eggs."
    assert result.tags == ["groceries", "errands"]
    assert result.note_type == "task"
    assert client.models.calls == 1


def test_process_text_existing_tags_hint_does_not_break():
    seen = {}

    def _handle(kwargs, _call):
        seen["contents"] = kwargs.get("contents")
        return FakeResponse(GOOD_JSON)

    client = FakeClient(_handle)
    result = process_text("buy milk", client=client, existing_tags=["groceries"])
    assert result.tags == ["groceries", "errands"]
    assert "groceries" in seen["contents"]


def test_process_image_happy_path():
    payload = json.dumps(
        {
            "title": "Lunch Menu",
            "summary": "Soup and salad.",
            "tags": ["food"],
            "note_type": "note",
            "extracted_text": "SOUP 5.99",
        }
    )
    client = FakeClient(_ok_handler(payload))
    result = process_image(b"fake-bytes", mime_type="image/png", client=client)
    assert result.title == "Lunch Menu"
    assert result.extracted_text == "SOUP 5.99"
    assert result.tags == ["food"]


def test_process_text_validation_errors():
    client = FakeClient(_ok_handler())
    with pytest.raises(AIError):
        process_text("   ", client=client)
    with pytest.raises(AIError):
        process_text(None, client=client)  # type: ignore[arg-type]
    with pytest.raises(AIError):
        process_text("x" * (MAX_TEXT_CHARS + 1), client=client)
    assert client.models.calls == 0  # validation happens before any API call


def test_process_image_validation_errors(monkeypatch):
    client = FakeClient(_ok_handler())
    with pytest.raises(AIError):
        process_image(b"", client=client)
    with pytest.raises(AIError):
        process_image(b"abc", mime_type="image/tiff", client=client)
    monkeypatch.setattr("note124.ai.MAX_IMAGE_BYTES", 10)
    with pytest.raises(AIError):
        process_image(b"x" * 11, mime_type="image/png", client=client)
    assert client.models.calls == 0


def test_malformed_json_raises_aierror():
    client = FakeClient(_ok_handler("definitely not json {{{"))
    with pytest.raises(AIError):
        process_text("hello", client=client)


def test_empty_response_raises_aierror():
    client = FakeClient(_ok_handler("   "))
    with pytest.raises(AIError):
        process_text("hello", client=client)


def test_transient_503_retried_then_succeeds():
    delays = []

    def _handle(_kwargs, call):
        if call == 1:
            raise ApiError("Service Unavailable", 503)
        return FakeResponse(GOOD_JSON)

    client = FakeClient(_handle)
    result = process_text(
        "hello", client=client, max_retries=2, retry_base_delay=0.5, sleep=delays.append
    )
    assert result.title == "Shopping List"
    assert client.models.calls == 2
    assert delays == [0.5]


def test_400_not_retried():
    delays = []

    def _handle(_kwargs, _call):
        raise ApiError("Bad Request", 400)

    client = FakeClient(_handle)
    with pytest.raises(AIError):
        process_text("hello", client=client, max_retries=3, sleep=delays.append)
    assert client.models.calls == 1
    assert delays == []


def test_transient_exhausted_raises_aierror():
    def _handle(_kwargs, _call):
        raise ApiError("Unavailable", 503)

    client = FakeClient(_handle)
    with pytest.raises(AIError):
        process_text("hello", client=client, max_retries=1, sleep=lambda _d: None)
    assert client.models.calls == 2  # initial + 1 retry


def test_missing_key_raises_aierror(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(AIError):
        process_text("hello")  # no client, no env key
    with pytest.raises(AIError):
        process_text("hello", api_key="  ")
