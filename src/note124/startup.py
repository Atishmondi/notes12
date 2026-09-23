"""Startup validation: offline, never raises, never logs secrets."""

import os
from pathlib import Path

from note124 import config


def _check_dir(path: Path, *, label: str) -> str | None:
    """Return an error string if *path* cannot be created/written, else None."""
    try:
        os.makedirs(path, exist_ok=True)
    except Exception as exc:  # noqa: BLE001 - intentional, never raises
        return f"{label} directory is not creatable: {path}: {exc.__class__.__name__}: {exc}"
    try:
        if not os.access(path, os.W_OK):
            return f"{label} directory is not writable: {path}"
    except Exception as exc:  # noqa: BLE001 - intentional, never raises
        return (
            f"{label} directory writability check failed: {path}: {exc.__class__.__name__}: {exc}"
        )
    return None


def validate_startup(
    *,
    db_path: str | Path | None = None,
    images_dir: str | Path | None = None,
) -> tuple[list[str], list[str]]:
    """Validate startup prerequisites without network calls.

    Returns (errors, warnings). Never raises: unexpected failures are
    collected into errors. No secrets are ever included in messages.
    """
    errors: list[str] = []
    warnings: list[str] = []
    try:
        try:
            config.resolve_discord_token()
        except RuntimeError as exc:
            errors.append(str(exc))
        except Exception as exc:  # noqa: BLE001 - intentional, never raises
            errors.append(f"DISCORD_BOT_TOKEN check failed: {exc.__class__.__name__}: {exc}")

        try:
            resolved = Path(db_path) if db_path is not None else config.default_db_path()
            if str(resolved) != ":memory:":
                parent = resolved.expanduser().parent
                err = _check_dir(parent, label="db_path")
                if err is not None:
                    errors.append(err)
        except Exception as exc:  # noqa: BLE001 - intentional, never raises
            errors.append(f"db_path check failed: {exc.__class__.__name__}: {exc}")

        try:
            if not (os.getenv("GEMINI_API_KEY") or "").strip():
                warnings.append(
                    "GEMINI_API_KEY is not set — captures will save "
                    "without AI titles/tags and search will be keyword-only."
                )
        except Exception:  # noqa: BLE001 - intentional, never raises
            warnings.append(
                "GEMINI_API_KEY check failed — proceeding without AI "
                "titles/tags; search will be keyword-only."
            )

        try:
            if not config.gemini_model().strip():
                warnings.append(
                    "GEMINI_MODEL is not set or empty — "
                    "proceeding with fallback model configuration."
                )
        except Exception as exc:  # noqa: BLE001 - intentional, never raises
            warnings.append(
                "GEMINI_MODEL check failed "
                f"({exc.__class__.__name__}) — "
                "proceeding with fallback model configuration."
            )

        try:
            if not config.gemini_embed_model().strip():
                warnings.append(
                    "GEMINI_EMBED_MODEL is not set or empty — "
                    "proceeding with fallback embed model configuration."
                )
        except Exception as exc:  # noqa: BLE001 - intentional, never raises
            warnings.append(
                "GEMINI_EMBED_MODEL check failed "
                f"({exc.__class__.__name__}) — "
                "proceeding with fallback embed model configuration."
            )

        if images_dir is not None:
            try:
                err = _check_dir(Path(images_dir).expanduser(), label="images_dir")
                if err is not None:
                    errors.append(err)
            except Exception as exc:  # noqa: BLE001 - intentional, never raises
                errors.append(f"images_dir check failed: {exc.__class__.__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001 - intentional, never raises
        errors.append(f"startup validation failed: {exc.__class__.__name__}: {exc}")
    return errors, warnings
