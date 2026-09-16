"""Deterministic offline tests for V2 image input.

No Discord connection, no bot token, no Gemini API calls.
Image bytes are tiny synthetic fixtures (never sent anywhere).
"""

import asyncio
import json
import logging
from typing import Any, cast

import discord
import pytest

from note124 import extract_notes_from_image
from note124.discord_bot import (
    FAILURE_MESSAGE,
    USAGE_MESSAGE,
    _first_image_attachment,
    _guess_mime_type,
    create_bot,
    handle_notes_image,
)
from note124.extractor import GeminiExtractionError
from note124.schema import Note124Document

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde"
)


def make_image_payload():
    # Representative image-derived response: a timeline distilled from a slide.
    return {
        "title": "Web Milestones",
        "summary": "Key milestones in early web history from the slide.",
        "map_type": "timeline",
        "nodes": [
            {
                "id": "www_1990",
                "label": "World Wide Web 1990",
                "type": "milestone",
                "description": "Tim Berners-Lee proposes the World Wide Web.",
            },
            {
                "id": "mosaic_1993",
                "label": "Mosaic 1993",
                "type": "milestone",
                "description": "Mosaic browser popularizes the graphical web.",
            },
            {
                "id": "js_1995",
                "label": "JavaScript 1995",
                "type": "milestone",
                "description": "JavaScript adds interactivity to web pages.",
            },
        ],
        "relationships": [
            {
                "source": "www_1990",
                "target": "mosaic_1993",
                "type": "followed_by",
                "directed": True,
            },
            {"source": "mosaic_1993", "target": "js_1995", "type": "followed_by", "directed": True},
        ],
    }


class FakeResponse:
    def __init__(self, text):
        self.text = text


class FakeModels:
    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._response


class FakeClient:
    def __init__(self, response=None, error=None):
        self.models = FakeModels(response=response, error=error)


def make_doc() -> Note124Document:
    return Note124Document.model_validate(make_image_payload())


# --- extractor: multimodal input -------------------------------------------------


def test_image_bytes_sent_as_multimodal_part():
    client = FakeClient(FakeResponse(json.dumps(make_image_payload())))
    doc = extract_notes_from_image(TINY_PNG, mime_type="image/png", api_key="k", client=client)
    assert doc.title == "Web Milestones"
    assert len(client.models.calls) == 1
    call = client.models.calls[0]
    assert call["model"] == "gemini-3.6-flash"
    contents = call["contents"]
    assert isinstance(contents, list) and len(contents) == 2
    prompt, part = contents
    for term in ("title", "summary", "nodes", "relationships", "map_type"):
        assert term in prompt
    assert part.inline_data.data == TINY_PNG
    assert part.inline_data.mime_type == "image/png"
    config = call["config"]
    assert config["response_mime_type"] == "application/json"
    assert set(config["response_schema"]["properties"]) == {
        "title",
        "summary",
        "map_type",
        "nodes",
        "relationships",
    }


def test_image_text_hint_used_as_context_only():
    client = FakeClient(FakeResponse(json.dumps(make_image_payload())))
    extract_notes_from_image(
        TINY_PNG, mime_type="image/png", text_hint="focus on dates", api_key="k", client=client
    )
    prompt = client.models.calls[0]["contents"][0]
    assert "focus on dates" in prompt


def test_image_derived_response_validated_against_locked_schema():
    client = FakeClient(FakeResponse(json.dumps(make_image_payload())))
    doc = extract_notes_from_image(TINY_PNG, api_key="k", client=client)
    assert doc.map_type == "timeline"
    assert [n.id for n in doc.nodes] == ["www_1990", "mosaic_1993", "js_1995"]
    assert len(doc.relationships) == 2
    assert all(r.directed for r in doc.relationships)


@pytest.mark.parametrize("bad_bytes", [b"", bytearray(), None, "not-bytes", 123])
def test_image_empty_or_invalid_bytes_rejected(bad_bytes):
    client = FakeClient(FakeResponse(json.dumps(make_image_payload())))
    with pytest.raises(GeminiExtractionError):
        extract_notes_from_image(bad_bytes, api_key="k", client=client)
    assert client.models.calls == []


def test_image_unsupported_mime_type_rejected():
    client = FakeClient(FakeResponse(json.dumps(make_image_payload())))
    with pytest.raises(GeminiExtractionError, match="unsupported image mime_type"):
        extract_notes_from_image(TINY_PNG, mime_type="image/tiff", api_key="k", client=client)
    assert client.models.calls == []


def test_image_oversize_rejected(monkeypatch):
    import note124.extractor as extractor_mod

    monkeypatch.setattr(extractor_mod, "MAX_IMAGE_BYTES", 10)
    client = FakeClient(FakeResponse(json.dumps(make_image_payload())))
    with pytest.raises(GeminiExtractionError, match="limit"):
        extract_notes_from_image(TINY_PNG, api_key="k", client=client)
    assert client.models.calls == []


def test_image_path_reuses_transient_retry():
    class TransientThenOk(Exception):
        code = 503

        def __str__(self):
            return "Service Unavailable"

    sleeps: list[float] = []

    class SeqModels(FakeModels):
        def __init__(self):
            super().__init__(response=FakeResponse(json.dumps(make_image_payload())))
            self.attempts = 0

        def generate_content(self, **kwargs):
            self.calls.append(kwargs)
            self.attempts += 1
            if self.attempts == 1:
                raise TransientThenOk()
            return self._response

    class SeqClient:
        def __init__(self):
            self.models = SeqModels()

    client = SeqClient()
    doc = extract_notes_from_image(TINY_PNG, api_key="k", client=client, sleep=sleeps.append)
    assert doc.title == "Web Milestones"
    assert len(client.models.calls) == 2
    assert sleeps == [1.0]


def test_image_malformed_output_rejected():
    client = FakeClient(FakeResponse("{not valid json"))
    with pytest.raises(GeminiExtractionError):
        extract_notes_from_image(TINY_PNG, api_key="k", client=client)


def test_injected_client_needs_no_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = FakeClient(FakeResponse(json.dumps(make_image_payload())))
    doc = extract_notes_from_image(TINY_PNG, client=client)
    assert doc.title == "Web Milestones"


def test_missing_key_without_client_still_errors(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(GeminiExtractionError, match="GEMINI_API_KEY"):
        extract_notes_from_image(TINY_PNG, client=None)


# --- offline helper --------------------------------------------------------------


def test_handle_notes_image_formats_and_guards():
    reply = handle_notes_image(TINY_PNG, extract_fn=lambda *a, **k: make_doc())
    assert "Title: Web Milestones" in reply
    assert "Map type: timeline" in reply
    assert handle_notes_image(b"", extract_fn=lambda *a, **k: make_doc()) == USAGE_MESSAGE

    def boom(*args: Any, **kwargs: Any) -> Note124Document:
        raise GeminiExtractionError("internal (must not leak)")

    reply = handle_notes_image(TINY_PNG, extract_fn=boom)
    assert reply == FAILURE_MESSAGE
    assert "internal" not in reply


# --- bot attachment handling -------------------------------------------------------


class FakeAttachment:
    def __init__(
        self,
        filename="slide.png",
        content_type="image/png",
        size=1234,
        data=TINY_PNG,
    ):
        self.filename = filename
        self.content_type = content_type
        self.size = size
        self._data = data
        self.read_calls = 0

    async def read(self):
        self.read_calls += 1
        return self._data


class FakeMessage:
    def __init__(self, attachments=None):
        self.attachments = attachments or []


class FakeCtx:
    def __init__(self, attachments=None):
        self.message = FakeMessage(attachments)
        self.sent: list[str] = []
        self.embeds: list[Any] = []

    async def send(self, content: str | None = None, *, embed: Any = None, **kwargs: Any) -> None:
        if embed is not None:
            self.embeds.append(embed)
        if content is not None:
            self.sent.append(content)


def test_first_image_attachment_selection():
    pdf = FakeAttachment(filename="doc.pdf", content_type="application/pdf")
    img = FakeAttachment(filename="slide.png", content_type="image/png")
    assert _first_image_attachment([pdf, img]) is img
    assert _first_image_attachment([pdf]) is None
    assert _first_image_attachment([]) is None
    assert _first_image_attachment(None) is None
    # Extension fallback when content_type is missing.
    no_ct = FakeAttachment(filename="photo.jpg", content_type="")
    assert _first_image_attachment([no_ct]) is no_ct


def test_guess_mime_type():
    assert _guess_mime_type(FakeAttachment("a.png", "image/png")) == "image/png"
    assert _guess_mime_type(FakeAttachment("a.jpg", "")) == "image/jpeg"
    assert _guess_mime_type(FakeAttachment("a.webp", "")) == "image/webp"
    assert _guess_mime_type(FakeAttachment("a.gif", "")) == "image/gif"
    assert _guess_mime_type(FakeAttachment("odd.bin", "")) == "image/png"


def test_bot_image_only_uses_image_path(caplog):
    caplog.set_level(logging.INFO, logger="note124.discord_bot")
    seen: dict[str, Any] = {}

    def fake_image(image_bytes: bytes, *, mime_type: str, text_hint: str) -> Note124Document:
        seen.update(image_bytes=image_bytes, mime_type=mime_type, text_hint=text_hint)
        return make_doc()

    def boom_text(text: str) -> Note124Document:
        raise AssertionError("text path must not run when an image is present")

    bot = create_bot(extract_fn=boom_text, image_extract_fn=fake_image)
    ctx = FakeCtx(attachments=[FakeAttachment()])
    asyncio.run(cast(Any, bot.all_commands["notes"].callback)(ctx, text=""))
    assert seen["image_bytes"] == TINY_PNG
    assert seen["mime_type"] == "image/png"
    assert seen["text_hint"] == ""
    assert len(ctx.embeds) == 1
    assert ctx.embeds[0].title == "Web Milestones"
    assert "input_kind=image" in caplog.text


def test_bot_image_plus_text_gives_image_priority_with_hint():
    seen: dict[str, Any] = {}

    def fake_image(image_bytes: bytes, *, mime_type: str, text_hint: str) -> Note124Document:
        seen.update(text_hint=text_hint)
        return make_doc()

    def boom_text(text: str) -> Note124Document:
        raise AssertionError("text path must not run when an image is present")

    bot = create_bot(extract_fn=boom_text, image_extract_fn=fake_image)
    ctx = FakeCtx(attachments=[FakeAttachment()])
    asyncio.run(cast(Any, bot.all_commands["notes"].callback)(ctx, text="my caption"))
    assert seen["text_hint"] == "my caption"
    assert len(ctx.embeds) == 1


def test_bot_non_image_attachment_falls_back_to_text(caplog):
    caplog.set_level(logging.INFO, logger="note124.discord_bot")

    def fake_text(text: str) -> Note124Document:
        assert text == "real text"
        return make_doc()

    def boom_image(*args: Any, **kwargs: Any) -> Note124Document:
        raise AssertionError("image path must not run for non-images")

    bot = create_bot(extract_fn=fake_text, image_extract_fn=boom_image)
    ctx = FakeCtx(attachments=[FakeAttachment("doc.pdf", "application/pdf")])
    asyncio.run(cast(Any, bot.all_commands["notes"].callback)(ctx, text="real text"))
    assert len(ctx.embeds) == 1
    assert "input_kind=text" in caplog.text


def test_bot_oversize_image_maps_to_failure(monkeypatch):
    import note124.discord_bot as bot_mod

    monkeypatch.setattr(bot_mod, "MAX_IMAGE_BYTES", 10)
    called: list[bytes] = []

    def fake_image(image_bytes: bytes, **kwargs: Any) -> Note124Document:
        called.append(image_bytes)
        return make_doc()

    bot = create_bot(extract_fn=lambda text: make_doc(), image_extract_fn=fake_image)
    ctx = FakeCtx(attachments=[FakeAttachment(size=9999)])
    asyncio.run(cast(Any, bot.all_commands["notes"].callback)(ctx, text=""))
    assert ctx.sent == [FAILURE_MESSAGE]
    assert called == []


def test_bot_image_error_maps_to_failure():
    def boom(*args: Any, **kwargs: Any) -> Note124Document:
        raise GeminiExtractionError("internal (must not leak)")

    bot = create_bot(extract_fn=lambda text: make_doc(), image_extract_fn=boom)
    ctx = FakeCtx(attachments=[FakeAttachment()])
    asyncio.run(cast(Any, bot.all_commands["notes"].callback)(ctx, text=""))
    assert ctx.sent == [FAILURE_MESSAGE]
    assert "internal" not in ctx.sent[0]


def test_bot_unexpected_extractor_error_maps_to_failure():
    def boom(text: str) -> Note124Document:
        raise RuntimeError("unexpected (must not leak)")

    bot = create_bot(extract_fn=boom)
    ctx = FakeCtx()
    asyncio.run(cast(Any, bot.all_commands["notes"].callback)(ctx, text="real input"))
    assert ctx.sent == [FAILURE_MESSAGE]


def test_bot_send_failure_maps_to_failure():
    class FailingCtx(FakeCtx):
        async def send(
            self, content: str | None = None, *, embed: Any = None, **kwargs: Any
        ) -> None:
            if embed is not None:

                class Resp:
                    status = 400
                    reason = "Bad Request"

                raise discord.HTTPException(cast(Any, Resp()), "embed too large")
            await super().send(content, embed=embed, **kwargs)

    bot = create_bot(extract_fn=lambda text: make_doc())
    ctx = FailingCtx()
    asyncio.run(cast(Any, bot.all_commands["notes"].callback)(ctx, text="real input"))
    assert ctx.sent == [FAILURE_MESSAGE]
