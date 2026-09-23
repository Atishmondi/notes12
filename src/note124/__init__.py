"""Note124: personal knowledge capture bot for Discord.

Capture -> Understand -> Tag -> Store -> Rediscover.
"""

from note124.models import AIResult, normalize_tag, normalize_tags

__all__ = ["AIResult", "__version__", "normalize_tag", "normalize_tags"]

__version__ = "0.2.0"
