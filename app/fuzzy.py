"""Decide whether Claude's written text only repeats what it already said aloud (item 10).

Stdlib only.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

_CODE_FENCE = re.compile(r"```|~~~")
_INDENTED_CODE = re.compile(r"(?m)^(?: {4}|\t)\S.*$")
_BULLET = re.compile(r"(?m)^\s*(?:[-*+•]|\d+[.)])\s+\S")
_TABLE_SEP = re.compile(r"(?m)^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>()\[\]]+")
_PATH = re.compile(
    r"(?<![\w/])(?:~|\.{1,2})?/(?:[\w.@+-]+/)*[\w.@+-]+"          # /abs, ~/x, ./x
    r"|\b[\w.-]+/[\w.@/+-]*[\w]"                                  # dir/file
    r"|\b[\w-]+\.(?:py|js|ts|tsx|jsx|json|md|txt|sh|yml|yaml|toml|html|css|swift|rs|go|"
    r"java|c|h|cpp|rb|ini|cfg|log|csv|wav|flac|png|jpg|pdf|plist|lock|env)\b"
)
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_INLINE_CODE = re.compile(r"`([^`]*)`")


def _norm(s: str) -> str:
    s = _MD_LINK.sub(r"\1", s or "")
    s = _INLINE_CODE.sub(r"\1", s)
    s = s.lower().replace("’", "'")
    s = re.sub(r"[*_#>~`|\\]+", " ", s)
    s = re.sub(r"'s\b", "s", s)
    s = re.sub(r"[^\w\s]+", " ", s)
    return " ".join(s.split())


def _norm_raw(s: str) -> str:
    return " ".join((s or "").lower().split())


def _has_unspoken(pattern: re.Pattern, written: str, spoken: str) -> bool:
    spoken_raw = _norm_raw(spoken)
    for m in pattern.finditer(written):
        frag = m.group(0).rstrip(".,;:!?")
        if frag.lower() not in spoken_raw:
            return True
    return False


def _structural(written: str) -> bool:
    """Written text has structure that speech can't carry: code, list, table."""
    if _CODE_FENCE.search(written) or _INDENTED_CODE.search(written):
        return True
    if len(_BULLET.findall(written)) >= 2:
        return True
    if _TABLE_SEP.search(written):
        return True
    return False


def is_repeat(written: str, spoken: str, threshold: float = 0.75) -> bool:
    """True when `written` adds nothing beyond `spoken` (so it needn't be shown/spoken again).

    Empty/whitespace `written` counts as a repeat (nothing new). Code blocks, bullet lists,
    markdown tables, and URLs/file paths that weren't spoken are never repeats.
    """
    if not written or not written.strip():
        return True
    if not spoken or not spoken.strip():
        return False
    if _structural(written):
        return False
    if _has_unspoken(_URL, written, spoken):
        return False
    if _has_unspoken(_PATH, _URL.sub(" ", written), spoken):
        return False

    w, s = _norm(written), _norm(spoken)
    if not w:
        return True
    if not s:
        return False
    if w == s or SequenceMatcher(None, w, s, autojunk=False).ratio() >= threshold:
        return True

    wt, st = w.split(), set(s.split())
    covered = sum(1 for t in wt if t in st) / len(wt)
    if covered >= 0.85:
        extra_nums = [t for t in wt if any(c.isdigit() for c in t) and t not in st]
        if len(extra_nums) >= 2 or (extra_nums and len(extra_nums) / len(wt) > 0.1):
            return False
        return True
    return False


def is_repeat_of_any(written: str, spoken_list, threshold: float = 0.75) -> bool:
    """True if written repeats any single spoken chunk, or all of them joined together."""
    spoken_list = [s for s in (spoken_list or []) if s and s.strip()]
    if not written or not written.strip():
        return True
    if not spoken_list:
        return False
    if any(is_repeat(written, s, threshold) for s in spoken_list):
        return True
    return len(spoken_list) > 1 and is_repeat(written, " ".join(spoken_list), threshold)
