"""Token caps and safe full-text queries."""

import re
from collections.abc import Iterable

CHARS_PER_TOKEN = 4
MAX_TOKENS = 4000
_SEPARATOR = "\n\n"
_MIN_PARTIAL = 80  # a cut-off item shorter than this isn't worth showing


def truncate(text: str, limit: int) -> str:
    """Cut to at most `limit` characters, at a word boundary where possible."""
    if len(text) <= limit:
        return text
    if limit < 2:
        return text[: max(limit, 0)]
    cut = text[: limit - 1]
    boundary = max(cut.rfind(" "), cut.rfind("\n"))
    if boundary > limit // 2:
        cut = cut[:boundary]
    return cut.rstrip() + "…"


def pack(items: Iterable[str], max_tokens: int) -> str:
    """Join items in order until the token budget is spent."""
    budget = min(max(max_tokens, 1), MAX_TOKENS) * CHARS_PER_TOKEN
    out = ""
    for item in items:
        separator = _SEPARATOR if out else ""
        room = budget - len(out) - len(separator)
        if len(item) <= room:
            out += separator + item
            continue
        if not out or room >= _MIN_PARTIAL:
            out += separator + truncate(item, room)
        break
    return out


def fts_query(text: str, max_terms: int = 16) -> str | None:
    """Turn free text into an FTS5 query matching any word.

    Each word is quoted, so FTS5 operators in the input have no effect.
    Returns None when there is nothing to search for.
    """
    words = dict.fromkeys(re.findall(r"\w+", text.lower()))
    return " OR ".join(f'"{word}"' for word in list(words)[:max_terms]) or None
