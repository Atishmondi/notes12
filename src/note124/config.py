"""Note124 configuration: environment resolution. No secrets are ever logged."""

import os
from pathlib import Path


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_db_path() -> Path:
    return Path(os.environ.get("NOTE124_DB_PATH", str(repo_root() / "data" / "note124.db")))


def resolve_gemini_key(explicit: str | None = None) -> str:
    key = (explicit if explicit is not None else os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set. Export it or pass it explicitly.")
    return key


def resolve_discord_token(explicit: str | None = None) -> str:
    token = (explicit if explicit is not None else os.getenv("DISCORD_BOT_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("DISCORD_BOT_TOKEN is not set. Export it or pass it explicitly.")
    return token


def gemini_model() -> str:
    return os.environ.get("GEMINI_MODEL", "gemini-3.6-flash").strip() or "gemini-3.6-flash"


def gemini_embed_model() -> str:
    return (
        os.environ.get("GEMINI_EMBED_MODEL", "gemini-embedding-001").strip()
        or "gemini-embedding-001"
    )
