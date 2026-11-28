"""Custom vocabulary: fix words the speech recogniser keeps mis-hearing (item 17).

A user-editable JSON file maps mis-heard phrases to the right spelling, for example
``{"cloud code": "Claude Code", "tail scale": "Tailscale"}``. Keys starting with "_" are
treated as comments and ignored. The file is re-read automatically when its mtime
changes, so edits by the user or by Claude take effect without a restart.

Stdlib only.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

DEFAULT_VOCABULARY: dict[str, str] = {
    "cloud code": "Claude Code",
    "plot code": "Claude Code",
    "clod code": "Claude Code",
    "data scale": "Tailscale",
    "DD scale": "Tailscale",
    "TL scale": "Tailscale",
    "tail scale": "Tailscale",
}

# Between the words of a key we accept whitespace, or one of - _ , . (with optional spaces).
_SEP = r"(?:\s*[-_,.]\s*|\s+)"


def _key_pattern(key: str) -> str:
    words = [re.escape(w) for w in re.split(r"[\s\-_]+", key.strip()) if w]
    return _SEP.join(words)


def vocab_prompt(path) -> str:
    """Paragraph to append to the system prompt."""
    return (
        "Speech-to-text note: the user's spoken transcripts are auto-corrected using a custom "
        f"vocabulary file at {path} (JSON mapping of mis-heard phrase -> correct spelling, "
        "matched case-insensitively on word boundaries). When the user corrects a word you "
        "mis-heard, or a mis-hearing is obvious from context (for example a product or name "
        "transcribed as similar-sounding words), call the tool mcp__app__add_vocabulary with "
        "`wrong` (the phrase as it was transcribed) and `right` (the correct spelling) so it is "
        "fixed automatically from then on. Only add phrases that are clearly mis-hearings, not "
        "ordinary words that could be meant literally."
    )


class Vocabulary:
    def __init__(self, path, defaults: dict[str, str] | None = None):
        self.path = Path(path)
        self.defaults = dict(DEFAULT_VOCABULARY if defaults is None else defaults)
        self._lock = threading.RLock()
        self._entries: dict[str, str] = {}
        self._mtime: float | None = None
        self._regex: re.Pattern | None = None
        self._lookup: dict[str, str] = {}

    # ---- file handling -------------------------------------------------------------------

    def load(self) -> dict[str, str]:
        """Load the file (creating it with defaults if missing). Re-reads only if mtime changed."""
        with self._lock:
            if not self.path.exists():
                self._write(self.defaults)
            try:
                mtime = self.path.stat().st_mtime_ns
            except OSError:
                return dict(self._entries)
            if mtime != self._mtime:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
                except (OSError, ValueError):
                    data = None  # half-written or invalid: keep the previous entries
                if isinstance(data, dict):
                    self._set_entries(
                        {str(k): str(v) for k, v in data.items()
                         if not str(k).startswith("_") and isinstance(v, str) and str(k).strip()}
                    )
                    self._mtime = mtime
            return dict(self._entries)

    def _write(self, entries: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".vocab-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(dict(sorted(entries.items(), key=lambda kv: kv[0].lower())),
                          f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _set_entries(self, entries: dict[str, str]) -> None:
        self._entries = entries
        self._lookup = {}
        keys = []
        for k, v in entries.items():
            norm = " ".join(re.split(r"[\s\-_]+", k.strip().lower()))
            if norm:
                self._lookup[norm] = v
                keys.append(norm)
        keys.sort(key=len, reverse=True)  # longest first so "cloud code" wins over "cloud"
        if keys:
            alt = "|".join(_key_pattern(k) for k in keys)
            self._regex = re.compile(rf"(?<!\w)(?:{alt})(?!\w)", re.IGNORECASE)
        else:
            self._regex = None

    # ---- public API ----------------------------------------------------------------------

    def apply(self, text: str) -> str:
        """Return text with all vocabulary corrections applied (single pass, no cascading)."""
        if not text:
            return text
        with self._lock:
            self.load()
            rx, lookup = self._regex, self._lookup
        if rx is None:
            return text

        def repl(m: re.Match) -> str:
            norm = " ".join(w for w in re.split(r"[\s\-_,.]+", m.group(0).lower()) if w)
            return lookup.get(norm, m.group(0))

        return rx.sub(repl, text)

    def add(self, wrong: str, right: str) -> None:
        wrong, right = (wrong or "").strip(), (right or "").strip()
        if not wrong or not right:
            raise ValueError("both 'wrong' and 'right' are required")
        with self._lock:
            entries = self.load()
            for k in [k for k in entries if k.lower() == wrong.lower()]:
                del entries[k]
            entries[wrong] = right
            self._write(entries)
            self.load()

    def remove(self, wrong: str) -> bool:
        """Remove an entry (case-insensitive). Returns True if something was removed."""
        with self._lock:
            entries = self.load()
            hits = [k for k in entries if k.lower() == (wrong or "").strip().lower()]
            for k in hits:
                del entries[k]
            if hits:
                self._write(entries)
                self.load()
            return bool(hits)

    def entries(self) -> dict[str, str]:
        return self.load()
