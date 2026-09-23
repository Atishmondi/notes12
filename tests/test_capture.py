"""Offline tests for the capture orchestrator (stub AI/embed fns)."""

import os
import sqlite3
import stat

import pytest

from note124 import store
from note124.capture import (
    AI_UNAVAILABLE_NOTE,
    backfill_missing_embeddings,
    capture_image,
    capture_text,
    format_confirmation,
)
from note124.models import MAX_TEXT_CHARS, AIResult, note_to_dict


@pytest.fixture()
def conn():
    c = store.init_db(":memory:")
    try:
        yield c
    finally:
        c.close()


def _process(title="Cap Title", tags=("Ab", "#cd"), note_type="idea", extracted=""):
    def _fn(text_or_bytes, **_kw):
        return AIResult(
            title=title,
            summary="Cap summary",
            tags=list(tags),
            note_type=note_type,
            extracted_text=extracted,
        )

    return _fn


def _embed(vec=(0.1, 0.2)):
    def _fn(_text):
        return list(vec)

    return _fn


def test_capture_text_success(conn):
    res = capture_text(conn, "alice", "hello world", process_fn=_process(), embed_fn=_embed())
    assert res["note_id"] > 0
    assert res["title"] == "Cap Title"
    assert res["tags"] == ["ab", "cd"]  # normalized through the store
    assert res["note_type"] == "idea"
    assert res["ai_ok"] is True and res["embed_ok"] is True
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    assert row["original_content"] == "hello world"
    assert row["tags"] == ["ab", "cd"]
    assert dict(store.get_all_embeddings(conn, "alice"))[res["note_id"]] == [0.1, 0.2]


def test_capture_text_ai_failure_still_saves_original(conn):
    def _boom(_text, **_kw):
        raise RuntimeError("AI down")

    text = "my original words here"
    res = capture_text(conn, "alice", text, process_fn=_boom, embed_fn=_embed())
    assert res["ai_ok"] is False
    assert res["note_id"] > 0
    assert res["title"] == text[:60]  # degraded title falls back to content
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    assert row["original_content"] == text


def test_capture_text_embed_failure_saves_without_embedding(conn):
    def _boom(_text):
        raise RuntimeError("embed down")

    res = capture_text(conn, "alice", "hello", process_fn=_process(), embed_fn=_boom)
    assert res["embed_ok"] is False
    assert res["note_id"] > 0
    assert store.get_all_embeddings(conn, "alice") == []


def test_capture_text_empty_and_oversize_raise(conn):
    with pytest.raises(ValueError):
        capture_text(conn, "alice", "   ", process_fn=_process())
    with pytest.raises(ValueError):
        capture_text(conn, "alice", "x" * (MAX_TEXT_CHARS + 1), process_fn=_process())


def test_capture_text_db_error_propagates(conn):
    conn.close()  # every subsequent DB op raises ProgrammingError
    with pytest.raises(sqlite3.Error):
        capture_text(conn, "alice", "hello", process_fn=_process(), embed_fn=_embed())
    # i.e. no dict with a note_id is ever returned on DB failure


def test_capture_image_stores_fields(conn):
    res = capture_image(
        conn,
        "alice",
        b"1234567",
        mime_type="image/png",
        text_hint="lunch menu",
        process_fn=_process(title="Menu", extracted="SOUP 5.99"),
        embed_fn=_embed(),
    )
    assert res["note_id"] > 0
    assert res["extracted_text"] == "SOUP 5.99"
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    assert row["source_type"] == "image"
    assert row["original_content"] == "lunch menu"
    assert row["extracted_text"] == "SOUP 5.99"
    assert row["image_reference"] == "image/png;7bytes"


def test_capture_image_blank_hint_uses_placeholder(conn):
    res = capture_image(
        conn,
        "alice",
        b"1234567",
        mime_type="image/png",
        process_fn=_process(title="Pic"),
        embed_fn=_embed(),
    )
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    assert row["original_content"] == "[image: image/png]"


def test_capture_image_validation(conn):
    with pytest.raises(ValueError):
        capture_image(conn, "alice", b"", process_fn=_process())
    with pytest.raises(ValueError):
        capture_image(conn, "alice", b"xx", mime_type="image/tiff", process_fn=_process())


def test_format_confirmation_exact_shape():
    text = format_confirmation({"note_id": 5, "title": "T", "tags": ["a", "b"], "ai_ok": True})
    assert text == "✅ Saved\n\n**T**\n\n#a #b\n\n`/note view 5`"


def test_format_confirmation_no_tags_and_degraded():
    text = format_confirmation({"note_id": 3, "title": "T", "tags": [], "ai_ok": True})
    assert text == "✅ Saved\n\n**T**\n\n`/note view 3`"
    degraded = format_confirmation({"note_id": 3, "title": "T", "tags": ["x"], "ai_ok": False})
    assert degraded.endswith(AI_UNAVAILABLE_NOTE)
    assert "`/note view 3`" in degraded


# --- filesystem image persistence (images_dir) ---


def test_capture_image_legacy_none_keeps_string(conn):
    res = capture_image(
        conn,
        "alice",
        b"1234567",
        mime_type="image/png",
        text_hint="legacy",
        process_fn=_process(title="Legacy"),
        embed_fn=_embed(),
        images_dir=None,
    )
    assert res["image_ok"] is True
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    assert row["image_reference"] == "image/png;7bytes"


def test_capture_image_writes_file_and_relative_ref(conn, tmp_path):
    data = b"\x89PNG-fake-bytes-123"
    res = capture_image(
        conn,
        "alice",
        data,
        mime_type="image/png",
        text_hint="lunch",
        process_fn=_process(title="Menu"),
        embed_fn=_embed(),
        images_dir=tmp_path,
    )
    assert res["image_ok"] is True
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    expected_rel = f"alice/{res['note_id']}.png"
    assert row["image_reference"] == expected_rel
    dest = tmp_path / expected_rel
    assert dest.is_file()
    assert dest.read_bytes() == data
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(dest).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(tmp_path / "alice").st_mode) == 0o700


def test_capture_image_mime_ext_map(conn, tmp_path):
    cases = [
        ("image/png", "png"),
        ("image/jpeg", "jpg"),
        ("image/webp", "webp"),
        ("image/gif", "gif"),
    ]
    for mime, ext in cases:
        res = capture_image(
            conn,
            "alice",
            b"xx",
            mime_type=mime,
            process_fn=_process(),
            embed_fn=_embed(),
            images_dir=tmp_path,
        )
        assert res["image_ok"] is True
        row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
        assert row["image_reference"] == f"alice/{res['note_id']}.{ext}"
        assert (tmp_path / f"alice/{res['note_id']}.{ext}").read_bytes() == b"xx"


def test_capture_image_unwritable_dir_keeps_legacy(conn, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_bytes(b"not-a-dir")
    res = capture_image(
        conn,
        "alice",
        b"1234567",
        mime_type="image/png",
        process_fn=_process(title="Pic"),
        embed_fn=_embed(),
        images_dir=blocker,
    )
    assert res["image_ok"] is False
    assert res["note_id"] > 0
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    assert row["image_reference"] == "image/png;7bytes"


def test_capture_image_user_id_traversal_sanitized(conn, tmp_path):
    nasty = "../x"
    res = capture_image(
        conn,
        nasty,
        b"123",
        mime_type="image/png",
        process_fn=_process(title="Trav"),
        embed_fn=_embed(),
        images_dir=tmp_path,
    )
    assert res["image_ok"] is True
    row = note_to_dict(store.get_note(conn, res["note_id"], nasty))
    ref = row["image_reference"]
    assert ".." not in ref
    assert "\\" not in ref
    assert ref.count("/") == 1
    safe, _fname = ref.split("/")
    assert safe and all(ch.isalnum() or ch in "-_" for ch in safe)
    # File stays inside images_dir (no escape).
    dest = tmp_path / ref
    assert dest.is_file()
    assert dest.read_bytes() == b"123"
    assert dest.resolve().is_relative_to(tmp_path.resolve())


# --- embedding backfill ---


def _seed(conn, user, content, *, embedding=None, title="T"):
    return store.save_note(
        conn,
        user_id=user,
        original_content=content,
        title=title,
        embedding=embedding,
    )


def test_backfill_fills_missing_and_skips_embedded(conn):
    missing1 = _seed(conn, "alice", "first note", title="First")
    missing2 = _seed(conn, "alice", "second note", title="Second")
    embedded = _seed(conn, "alice", "has vec", embedding=[1.0, 2.0], title="Vec")
    seen: list[str] = []

    def _fn(text):
        seen.append(text)
        return [0.9, 0.1]

    count = backfill_missing_embeddings(conn, "alice", _fn)
    assert count == 2
    assert len(seen) == 2
    pairs = dict(store.get_all_embeddings(conn, "alice"))
    assert pairs[missing1] == [0.9, 0.1]
    assert pairs[missing2] == [0.9, 0.1]
    assert pairs[embedded] == [1.0, 2.0]  # untouched
    assert store.list_notes_missing_embeddings(conn, "alice") == []


def test_backfill_embed_failure_returns_zero_and_keeps_missing(conn):
    mid = _seed(conn, "alice", "needs vec", title="Need")

    def _boom(_text):
        raise RuntimeError("embed down")

    assert backfill_missing_embeddings(conn, "alice", _boom) == 0
    rows = store.list_notes_missing_embeddings(conn, "alice")
    assert [r["id"] for r in rows] == [mid]
    assert store.get_all_embeddings(conn, "alice") == []


def test_backfill_partial_failure_only_counts_success(conn):
    _seed(conn, "alice", "one", title="One")
    _seed(conn, "alice", "two", title="Two")
    calls = {"n": 0}

    def _flaky(text):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return [0.5]

    assert backfill_missing_embeddings(conn, "alice", _flaky) == 1
    assert len(store.list_notes_missing_embeddings(conn, "alice")) == 1


def test_backfill_scoped_per_user(conn):
    alice_id = _seed(conn, "alice", "alice note", title="A")
    bob_id = _seed(conn, "bob", "bob note", title="B")
    count = backfill_missing_embeddings(conn, "alice", lambda _t: [0.1, 0.2])
    assert count == 1
    assert dict(store.get_all_embeddings(conn, "alice")) == {alice_id: [0.1, 0.2]}
    assert store.get_all_embeddings(conn, "bob") == []
    assert [r["id"] for r in store.list_notes_missing_embeddings(conn, "bob")] == [bob_id]


def test_backfill_limit_respected(conn):
    ids = [_seed(conn, "alice", f"note {i}", title=f"T{i}") for i in range(5)]
    count = backfill_missing_embeddings(conn, "alice", lambda _t: [0.3], limit=2)
    assert count == 2
    remaining = [r["id"] for r in store.list_notes_missing_embeddings(conn, "alice")]
    assert len(remaining) == 3
    # Oldest-first order: first two filled.
    filled = set(ids) - set(remaining)
    assert filled == set(sorted(ids)[:2])


def test_backfill_limit_clamped(conn):
    ids = [_seed(conn, "alice", f"n{i}", title="T") for i in range(3)]
    # limit=0 clamps to 1.
    assert backfill_missing_embeddings(conn, "alice", lambda _t: [0.1], limit=0) == 1
    assert len(store.list_notes_missing_embeddings(conn, "alice")) == 2
    # Huge limit clamps to 200 (fills the rest, no error).
    assert backfill_missing_embeddings(conn, "alice", lambda _t: [0.1], limit=1000) == 2
    assert store.list_notes_missing_embeddings(conn, "alice") == []
    assert len(ids) == 3


# --- conservative exact-duplicate warnings (warn, never block/merge) ---


def test_capture_text_exact_dup_flagged(conn):
    first = capture_text(conn, "alice", "same words", process_fn=_process(), embed_fn=_embed())
    assert first["duplicate_of"] is None
    second = capture_text(conn, "alice", "same words", process_fn=_process(), embed_fn=_embed())
    assert second["duplicate_of"] == first["note_id"]
    # Both rows still saved (never blocked/merged).
    assert second["note_id"] != first["note_id"]
    text = format_confirmation(second)
    assert f"Possible duplicate of #{first['note_id']} — delete one if it was accidental." in text


def test_capture_text_different_text_no_dup(conn):
    capture_text(conn, "alice", "first words", process_fn=_process(), embed_fn=_embed())
    res = capture_text(conn, "alice", "other words", process_fn=_process(), embed_fn=_embed())
    assert res["duplicate_of"] is None
    assert "Possible duplicate" not in format_confirmation(res)


def test_capture_image_with_hint_dup_flagged(conn):
    first = capture_image(
        conn,
        "alice",
        b"1234567",
        mime_type="image/png",
        text_hint="lunch menu",
        process_fn=_process(title="Menu"),
        embed_fn=_embed(),
    )
    assert first["duplicate_of"] is None
    second = capture_image(
        conn,
        "alice",
        b"7654321",
        mime_type="image/png",
        text_hint="lunch menu",
        process_fn=_process(title="Menu"),
        embed_fn=_embed(),
    )
    assert second["duplicate_of"] == first["note_id"]
    assert f"Possible duplicate of #{first['note_id']}" in format_confirmation(second)


def test_capture_image_without_hint_never_queries(conn, monkeypatch):
    import note124.capture as capture_mod

    calls: list = []

    def _fail_on_call(*_a, **_kw):
        calls.append(1)
        raise AssertionError("placeholder images must not query for duplicates")

    monkeypatch.setattr(capture_mod, "find_exact_duplicate", _fail_on_call)
    res = capture_image(
        conn,
        "alice",
        b"1234567",
        mime_type="image/png",
        process_fn=_process(title="Pic"),
        embed_fn=_embed(),
    )
    assert res["duplicate_of"] is None
    assert calls == []
    assert "Possible duplicate" not in format_confirmation(res)


def test_capture_text_dup_check_failure_still_saves(conn, monkeypatch):
    import note124.capture as capture_mod

    def _boom(*_a, **_kw):
        raise sqlite3.OperationalError("dup check down")

    monkeypatch.setattr(capture_mod, "find_exact_duplicate", _boom)
    res = capture_text(conn, "alice", "hello world", process_fn=_process(), embed_fn=_embed())
    assert res["duplicate_of"] is None
    assert res["note_id"] > 0
    row = note_to_dict(store.get_note(conn, res["note_id"], "alice"))
    assert row["original_content"] == "hello world"


def test_capture_text_cross_user_no_dup(conn):
    capture_text(conn, "alice", "shared words", process_fn=_process(), embed_fn=_embed())
    res = capture_text(conn, "bob", "shared words", process_fn=_process(), embed_fn=_embed())
    assert res["duplicate_of"] is None
    assert "Possible duplicate" not in format_confirmation(res)
