"""Offline tests for note124.errors — no network, no DB."""

import sqlite3

from note124.errors import (
    USER_MESSAGES,
    ErrorCode,
    Note124Error,
    classify,
    user_message,
)


def test_error_code_values_exact() -> None:
    assert ErrorCode.CAPTURE_ERROR.value == "CAPTURE_ERROR"
    assert ErrorCode.AI_ERROR.value == "AI_ERROR"
    assert ErrorCode.EMBEDDING_ERROR.value == "EMBEDDING_ERROR"
    assert ErrorCode.DATABASE_ERROR.value == "DATABASE_ERROR"
    assert ErrorCode.DISCORD_ERROR.value == "DISCORD_ERROR"
    assert ErrorCode.SCHEDULER_ERROR.value == "SCHEDULER_ERROR"
    assert len(list(ErrorCode)) == 6


def test_user_messages_cover_all_codes_non_empty_no_format_leftovers() -> None:
    assert set(USER_MESSAGES.keys()) == set(ErrorCode)
    for code in ErrorCode:
        msg = USER_MESSAGES[code]
        assert isinstance(msg, str)
        assert msg.strip() != ""
        assert "{" not in msg and "}" not in msg


def test_user_messages_exact_text() -> None:
    assert USER_MESSAGES[ErrorCode.DATABASE_ERROR] == (
        "⚠️ I couldn't save that — please try again in a moment."
    )
    assert USER_MESSAGES[ErrorCode.CAPTURE_ERROR] == (
        "⚠️ I couldn't process that message — please try again."
    )
    assert USER_MESSAGES[ErrorCode.AI_ERROR] == (
        "AI enrichment failed — your note was still saved."
    )
    assert USER_MESSAGES[ErrorCode.EMBEDDING_ERROR] == (
        "Embedding failed — your note was still saved and stays keyword-searchable."
    )
    assert USER_MESSAGES[ErrorCode.DISCORD_ERROR] == (
        "⚠️ I couldn't send that reply — please try again."
    )
    assert USER_MESSAGES[ErrorCode.SCHEDULER_ERROR] == (
        "Digest delivery failed — I'll retry on the next cycle."
    )


def test_user_message_returns_mapped_and_falls_back_on_garbage() -> None:
    for code in ErrorCode:
        assert user_message(code) == USER_MESSAGES[code]
    fallback = USER_MESSAGES[ErrorCode.DATABASE_ERROR]
    assert user_message("NOPE") == fallback  # type: ignore[arg-type]
    assert user_message(None) == fallback  # type: ignore[arg-type]
    assert user_message(123) == fallback  # type: ignore[arg-type]


def test_note124_error_attrs_and_str() -> None:
    err = Note124Error(ErrorCode.AI_ERROR, "boom")
    assert err.code is ErrorCode.AI_ERROR
    assert err.message == "boom"
    assert str(err) == "AI_ERROR: boom"
    assert isinstance(err, Exception)


def _make_exc(name: str, module: str) -> BaseException:
    cls = type(name, (Exception,), {"__module__": module})
    return cls("x")


def test_classify_ai_error() -> None:
    assert classify(_make_exc("FakeAIError", "mymod")) == ErrorCode.AI_ERROR


def test_classify_embedding_error() -> None:
    assert classify(_make_exc("FakeEmbeddingError", "mymod")) == ErrorCode.EMBEDDING_ERROR


def test_classify_embedding_wins_over_ai() -> None:
    assert classify(_make_exc("AIEmbeddingError", "mymod")) == ErrorCode.EMBEDDING_ERROR


def test_classify_sqlite3_operational_error() -> None:
    assert classify(sqlite3.OperationalError("db locked")) == ErrorCode.DATABASE_ERROR


def test_classify_sqlite3_module_prefix() -> None:
    assert classify(_make_exc("SomeError", "sqlite3.dbapi2")) == ErrorCode.DATABASE_ERROR


def test_classify_discord_error() -> None:
    exc = _make_exc("FakeDiscordHTTPException", "discord.errors")
    assert classify(exc) == ErrorCode.DISCORD_ERROR


def test_classify_fallback_capture_error() -> None:
    assert classify(ValueError("nope")) == ErrorCode.CAPTURE_ERROR
    assert classify(RuntimeError("nope")) == ErrorCode.CAPTURE_ERROR
