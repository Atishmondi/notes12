"""Central error codes, user-facing messages, and classification helpers."""

from enum import Enum


class ErrorCode(str, Enum):
    CAPTURE_ERROR = "CAPTURE_ERROR"
    AI_ERROR = "AI_ERROR"
    EMBEDDING_ERROR = "EMBEDDING_ERROR"
    DATABASE_ERROR = "DATABASE_ERROR"
    DISCORD_ERROR = "DISCORD_ERROR"
    SCHEDULER_ERROR = "SCHEDULER_ERROR"


USER_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.CAPTURE_ERROR: "⚠️ I couldn't process that message — please try again.",
    ErrorCode.AI_ERROR: "AI enrichment failed — your note was still saved.",
    ErrorCode.EMBEDDING_ERROR: (
        "Embedding failed — your note was still saved and stays keyword-searchable."
    ),
    ErrorCode.DATABASE_ERROR: "⚠️ I couldn't save that — please try again in a moment.",
    ErrorCode.DISCORD_ERROR: "⚠️ I couldn't send that reply — please try again.",
    ErrorCode.SCHEDULER_ERROR: "Digest delivery failed — I'll retry on the next cycle.",
}


class Note124Error(Exception):
    """Base exception carrying a machine-readable code and a message."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message: str = message

    def __str__(self) -> str:
        return f"{self.code.value}: {self.message}"


def user_message(code: ErrorCode) -> str:
    """Return the user-facing message for *code*.

    Unknown or garbage input falls back to DATABASE_ERROR; never raises.
    """
    try:
        return USER_MESSAGES[code]
    except Exception:  # noqa: BLE001 - intentional fallback, never raises
        return USER_MESSAGES[ErrorCode.DATABASE_ERROR]


def classify(exc: BaseException) -> ErrorCode:
    """Map *exc* to an ErrorCode via module/class-name heuristics.

    No imports of ai/embeddings packages (avoids hard deps). Never raises.
    """
    try:
        cls = exc.__class__
        name = cls.__name__
        module = getattr(cls, "__module__", "") or ""
        if "Embedding" in name:
            return ErrorCode.EMBEDDING_ERROR
        if "AI" in name:
            return ErrorCode.AI_ERROR
        if module.startswith("sqlite3") or any(
            token in name for token in ("Database", "Integrity", "Operational")
        ):
            return ErrorCode.DATABASE_ERROR
        if module.startswith("discord"):
            return ErrorCode.DISCORD_ERROR
        return ErrorCode.CAPTURE_ERROR
    except Exception:  # noqa: BLE001 - intentional fallback, never raises
        return ErrorCode.CAPTURE_ERROR
