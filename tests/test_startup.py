"""Offline tests for startup validation (tmp_path + monkeypatch env only)."""

import os

from note124 import startup


def _set_env(monkeypatch, *, token="dummy-token", gemini="dummy-gemini"):
    if token is None:
        monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    else:
        monkeypatch.setenv("DISCORD_BOT_TOKEN", token)
    if gemini is None:
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    else:
        monkeypatch.setenv("GEMINI_API_KEY", gemini)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_EMBED_MODEL", raising=False)
    monkeypatch.delenv("NOTE124_DB_PATH", raising=False)


def test_missing_token_reports_error(tmp_path, monkeypatch):
    _set_env(monkeypatch, token=None, gemini="dummy-gemini")
    db = tmp_path / "db.sqlite"
    errors, _warnings = startup.validate_startup(db_path=db)
    assert errors, "expected an error when DISCORD_BOT_TOKEN is missing"
    assert any("DISCORD_BOT_TOKEN" in e for e in errors)


def test_empty_token_reports_error(tmp_path, monkeypatch):
    _set_env(monkeypatch, token="   ", gemini="dummy-gemini")
    errors, _warnings = startup.validate_startup(db_path=tmp_path / "db.sqlite")
    assert errors
    assert any("DISCORD_BOT_TOKEN" in e for e in errors)


def test_missing_gemini_key_warns_not_errors(tmp_path, monkeypatch):
    _set_env(monkeypatch, token="dummy-token", gemini=None)
    errors, warnings = startup.validate_startup(db_path=tmp_path / "db.sqlite")
    assert errors == []
    assert any("GEMINI_API_KEY" in w for w in warnings)


def test_all_set_writable_returns_clean(tmp_path, monkeypatch):
    _set_env(monkeypatch, token="dummy-token", gemini="dummy-gemini")
    db = tmp_path / "sub" / "db.sqlite"
    errors, warnings = startup.validate_startup(db_path=db)
    assert errors == []
    assert warnings == []
    assert (tmp_path / "sub").is_dir()


def test_bad_db_parent_reports_error(tmp_path, monkeypatch):
    _set_env(monkeypatch, token="dummy-token", gemini="dummy-gemini")
    blocker = tmp_path / "f"
    blocker.write_text("x")
    bad_db = blocker / "sub" / "db.sqlite"
    errors, _warnings = startup.validate_startup(db_path=bad_db)
    assert errors, "expected an error when db parent is not creatable"
    assert any(str(bad_db.parent) in e or str(blocker) in e for e in errors)


def test_images_dir_unwritable_reports_error(tmp_path, monkeypatch):
    _set_env(monkeypatch, token="dummy-token", gemini="dummy-gemini")
    blocker = tmp_path / "f"
    blocker.write_text("x")
    bad_images = blocker / "sub" / "images"
    errors, _warnings = startup.validate_startup(
        db_path=tmp_path / "db.sqlite",
        images_dir=bad_images,
    )
    assert errors, "expected an error when images_dir is not creatable"
    assert any("images_dir" in e for e in errors)


def test_images_dir_none_skipped(tmp_path, monkeypatch):
    _set_env(monkeypatch, token="dummy-token", gemini="dummy-gemini")
    errors, warnings = startup.validate_startup(
        db_path=tmp_path / "db.sqlite",
        images_dir=None,
    )
    assert (errors, warnings) == ([], [])


def test_never_raises_on_uncreatable_paths(monkeypatch):
    _set_env(monkeypatch, token="dummy-token", gemini="dummy-gemini")
    blocker = os.devnull  # makedirs under a non-directory always fails
    errors, _warnings = startup.validate_startup(
        db_path=f"{blocker}/sub/db.sqlite",
        images_dir=f"{blocker}/sub/images",
    )
    assert errors, "expected errors, never an exception"
