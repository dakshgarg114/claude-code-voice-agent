"""Custom Words: names and terms the speech recogniser should get right (10.4; item 17 had
"mis-heard -> correct" pairs, dropped in 10.4).

custom_words.json in the data folder holds ``{"words": ["Claude Code", "Tailscale", ...]}``. The file is
re-read when its mtime changes, so edits by the user or by Claude take effect without a restart.
Whisper models also get the words as their initial prompt (app/stt_models.py).

5.10: near-misses of the custom words are corrected with fuzzy
matching, adapted from the open-source dictation app Handy (github.com/cjpais/Handy, MIT,
src-tauri/src/audio_toolkit/text.rs `apply_custom_words`): every run of 1-3 words is reduced to a
key (lowercase letters and digits, joined: "C V A" -> "cva", "clawed code" -> "clawedcode") and
scored against each known term's key by Levenshtein distance divided by the longer length; when
both keys share a Soundex code (untruncated: see `soundex`) the score is multiplied by 0.3; the best score under the threshold
(0.18, Handy's default) wins; candidates whose length differs by more than 25% (at least 2 letters)
are skipped, matches never cross punctuation, and punctuation around the match is kept. The known
terms are the custom words (a new file starts with Claude Code, Tailscale and CVA). Safeguards added here against over-correcting ordinary speech: a single word that is in the
system dictionary (/usr/share/dict/words) is never changed, a run made only of dictionary words
needs a far closer match (score below 0.10, i.e. it must sound alike and differ by at most
three letters), and words of fewer than 3 letters on their own are left alone.
6.4: Soundex alone missed "clot code" (two dictionary words, so the strict threshold applied, and
0.4 x 0.3 = 0.12 is just over it). A run now also matches when it has the same number of words as
the term and each word has the same `phonetic` key (a sound key that keeps vowel positions, so
"cold code" does not match), with the same first letter and at most 45% of the letters different.

Stdlib only.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

BUILTIN_TERMS = ["Claude Code", "Tailscale", "CVA"]   # a new custom_words.json starts with these
MAX_WORD_LEN = 60
MAX_WORDS = 500
FUZZY_THRESHOLD = 0.18          # Handy's default word_correction_threshold
STRICT_THRESHOLD = 0.10         # for runs made only of ordinary dictionary words
DICT_PATH = "/usr/share/dict/words"
_DICT: set | None = None
_DICT_LOCK = threading.Lock()


def _dictionary() -> set:
    global _DICT
    with _DICT_LOCK:
        if _DICT is None:
            words = set()
            try:
                with open(DICT_PATH, encoding="utf-8", errors="ignore") as f:
                    words = {w.strip().lower() for w in f if w.strip()}
            except OSError:
                pass
            words |= {"a", "i", "the", "and", "to", "of", "in", "it", "is", "on", "for", "you", "that", "with",
                      "code", "data", "plot", "cloud", "scale", "tail", "see", "be", "we", "are", "this"}
            _DICT = words
        return _DICT


def _key(word: str) -> str:
    return "".join(ch for ch in word.lower() if ch.isalnum())


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


_SOUNDEX = {**dict.fromkeys("bfpv", "1"), **dict.fromkeys("cgjkqsxz", "2"), **dict.fromkeys("dt", "3"),
            "l": "4", **dict.fromkeys("mn", "5"), "r": "6"}


def soundex(word: str, full: bool = True) -> str:
    """American Soundex (letters only). full=True keeps every code instead of the usual 4 characters:
    the keys here join several words, and 4-character codes made "Claude stops" sound like
    "Claude Code" (both C432); untruncated they differ (C43213 vs C4323)."""
    w = "".join(ch for ch in word.lower() if ch.isalpha())
    if not w:
        return ""
    out, last = w[0].upper(), _SOUNDEX.get(w[0], "")
    for ch in w[1:]:
        code = _SOUNDEX.get(ch, "")
        if code and code != last:
            out += code
        if ch not in "hw":
            last = code
    return out if full else (out + "000")[:4]


def phonetic(word: str) -> str:
    """6.4: a rough sound key for one word that keeps vowel positions (unlike Soundex): letters are
    folded to sound classes (c/k/q -> k, soft c -> s, d -> t, b -> p, v -> f, z -> s, ph -> f, x -> ks),
    each vowel group becomes "a", a silent final vowel is dropped, h is dropped and repeats collapse.
    "clot", "claude", "clawed", "cloud" and "clod" all give "klat"; "cold" gives "kalt"."""
    w = "".join(ch for ch in word.lower() if ch.isalpha())
    if not w:
        return ""
    w = w.replace("ph", "f").replace("ck", "k").replace("x", "ks").replace("qu", "kw")
    out = []
    for i, ch in enumerate(w):
        nxt = w[i + 1] if i + 1 < len(w) else ""
        prev_vowel = bool(out) and out[-1] == "a"
        if ch in "aeiou" or (ch in "wy" and prev_vowel) or (ch == "y" and i > 0):
            code = "a"
        elif ch == "c":
            code = "s" if nxt in ("e", "i", "y") else "k"
        else:
            code = {"q": "k", "d": "t", "b": "p", "v": "f", "z": "s", "h": ""}.get(ch, ch)
        if code and (not out or out[-1] != code):
            out.append(code)
    if len(out) > 1 and out[-1] == "a" and w[-1] == "e":
        out.pop()                      # silent final e
    return "".join(out)


def phrase_phonetic(words) -> str:
    return " ".join(phonetic(w) for w in words if phonetic(w))


def _split_punct(word: str) -> tuple[str, str, str]:
    """(leading punctuation, core, trailing punctuation incl. a possessive 's)."""
    i, j = 0, len(word)
    while i < j and not word[i].isalnum():
        i += 1
    while j > i and not word[j - 1].isalnum():
        j -= 1
    core = word[i:j]
    for poss in ("'s", "’s"):
        if core.lower().endswith(poss) and len(core) > 3:
            return word[:i], core[:-2], core[-2:] + word[j:]
    return word[:i], core, word[j:]


_WORD_OK = set("'’-")


def _wordlike(token: str) -> bool:
    pre, core, post = _split_punct(token)
    if "`" in pre or "`" in post or "/" in pre or "~" in pre:
        return False
    return bool(core) and all(ch.isalnum() or ch in _WORD_OK for ch in core)


SOUND_ALIKE_MAX = 0.45         # 6.4: a run that sounds exactly like a term (same words, same phonetic
                               # keys) may differ in up to 45% of its letters ("clot code" -> Claude Code)


def best_term(candidate: str, terms: list, threshold: float, sound: str | None = None,
              nwords: int | None = None) -> tuple[str, float] | None:
    """(term, score) of the closest known term to a candidate key, Handy-style. 6.4: when `sound`
    (phrase_phonetic of the candidate's words) is given and equals the term's, word for word, the
    candidate also matches if its letters differ by at most SOUND_ALIKE_MAX (score just under the
    threshold, so a closer spelling still wins)."""
    if not candidate or len(candidate) > 50 or not candidate.isalnum():
        return None
    best = None
    for item in terms:
        term, key = item[0], item[1]
        tsound = item[2] if len(item) > 2 else None
        n, m = len(candidate), len(key)
        longest = max(n, m)
        if abs(n - m) > max(longest * 0.25, 2.0):
            continue
        lev = levenshtein(candidate, key) / longest
        score = lev
        if candidate.isalpha() and key.isalpha() and soundex(candidate) == soundex(key):
            score *= 0.3
        if (score >= threshold and sound and tsound and sound == tsound and nwords == len(term.split())
                and lev <= SOUND_ALIKE_MAX and key[0] == candidate[0]):
            score = threshold * 0.99
        if score < threshold and (best is None or score < best[1]):
            best = (term, score)
    return best


def fuzzy_correct(text: str, terms, threshold: float = FUZZY_THRESHOLD) -> str:
    """Correct near-misses of known terms (see the module docstring)."""
    terms = [(t, _key(t), phrase_phonetic(t.split())) for t in dict.fromkeys(terms) if len(_key(t)) >= 3]
    if not text or not terms:
        return text
    parts = re.split(r"(\s+)", text)        # words at even indexes, the original spacing between them
    words = parts[0::2]
    gaps = parts[1::2]
    if words and words[0] == "":
        lead, words, gaps = gaps[0] if gaps else "", words[1:], gaps[1:]
    else:
        lead = ""
    trail = ""
    if words and words[-1] == "":
        words, trail = words[:-1], (gaps[-1] if gaps else "")
        gaps = gaps[:-1]
    dictionary = _dictionary()
    out, i = [lead], 0
    while i < len(words):
        best = None
        for n in (3, 2, 1):
            if i + n > len(words):
                continue
            run = words[i:i + n]
            if any(_split_punct(w)[2] for w in run[:-1]) or any(_split_punct(w)[0] for w in run[1:]):
                continue                     # never across punctuation
            cores = [_split_punct(w)[1] for w in run]
            if not all(cores) or any(not _wordlike(w) for w in run):
                continue                     # paths, code, URLs, `quoted` names are left alone
            cand = "".join(_key(c) for c in cores)
            ordinary = all(c.lower() in dictionary for c in cores)
            if n == 1 and (ordinary or len(cand) < 3):
                continue                     # a real word on its own is never changed
            hit = best_term(cand, terms, STRICT_THRESHOLD if ordinary else threshold,
                            sound=phrase_phonetic(cores), nwords=n)
            if hit and (best is None or hit[1] < best[2]):
                best = (n, hit[0], hit[1])
        if best:
            n, term, _ = best
            run = words[i:i + n]
            pre = _split_punct(run[0])[0]
            post = _split_punct(run[-1])[2]
            if " ".join(_split_punct(w)[1] for w in run) == term:
                piece = "".join(w + (gaps[i + k] if k < n - 1 else "") for k, w in enumerate(run))
            else:
                piece = f"{pre}{term}{post}"
            out.append(piece)
            i += n
        else:
            out.append(words[i])
            i += 1
        if i - 1 < len(gaps) and i <= len(words) - 1:
            out.append(gaps[i - 1])
    out.append(trail)
    return "".join(out)


# Between the words of a key we accept whitespace, or one of - _ , . (with optional spaces).
_SEP = r"(?:\s*[-_,.]\s*|\s+)"


def _key_pattern(key: str) -> str:
    words = [re.escape(w) for w in re.split(r"[\s\-_]+", key.strip()) if w]
    return _SEP.join(words)


class CustomWords:
    """10.4: the Custom Words list. apply() corrects near-misses of the words (fuzzy, if on)."""

    def __init__(self, path, defaults=None, fuzzy: bool = True, on_change=None):
        self.path = Path(path)
        self.fuzzy = fuzzy
        self.defaults = list(BUILTIN_TERMS if defaults is None else defaults)
        self.on_change = on_change       # called (no args) when the list changes (Whisper's prompt follows it)
        self._lock = threading.RLock()
        self._words: list[str] = []
        self._mtime = None

    @staticmethod
    def clean(word) -> str:
        w = re.sub(r"\s+", " ", str(word or "")).strip().strip(",;")
        if not w:
            raise ValueError("Type a word or name first.")
        if len(w) > MAX_WORD_LEN:
            raise ValueError(f"That's too long for a custom word (max {MAX_WORD_LEN} characters).")
        return w

    def load(self) -> list[str]:
        """Load the file (creating it with the defaults if missing). Re-reads only if mtime changed."""
        changed = False
        with self._lock:
            if not self.path.exists():
                self._write(self.defaults)
            try:
                mtime = self.path.stat().st_mtime_ns
            except OSError:
                return list(self._words)
            if mtime != self._mtime:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
                except (OSError, ValueError):
                    data = None  # half-written or invalid: keep the previous words
                words = data.get("words") if isinstance(data, dict) else data if isinstance(data, list) else None
                if isinstance(words, list):
                    out = []
                    for w in words:
                        if not isinstance(w, str):
                            continue
                        try:
                            w = self.clean(w)
                        except ValueError:
                            continue
                        if w.lower() not in (x.lower() for x in out):
                            out.append(w)
                    changed = out != self._words
                    self._words = out[:MAX_WORDS]
                    self._mtime = mtime
            words = list(self._words)
        if changed and self.on_change:
            try:
                self.on_change()
            except Exception:
                pass
        return words

    def _write(self, words) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".words-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"words": list(words)}, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def words(self) -> list[str]:
        return self.load()

    def terms(self) -> list[str]:
        return self.load()

    def add(self, word) -> bool:
        """Add a word (case-insensitive duplicates are ignored). True if it was added."""
        w = self.clean(word)
        with self._lock:
            words = self.load()
            if w.lower() in (x.lower() for x in words):
                return False
            if len(words) >= MAX_WORDS:
                raise ValueError(f"The list is full ({MAX_WORDS} words).")
            self._write(words + [w])
        self.load()
        return True

    def remove(self, word) -> bool:
        key = str(word or "").strip().lower()
        with self._lock:
            words = self.load()
            keep = [x for x in words if x.lower() != key]
            if len(keep) == len(words):
                return False
            self._write(keep)
        self.load()
        return True

    def apply(self, text: str) -> str:
        """Correct near-misses of the custom words (when fuzzy matching is on)."""
        if not text or not self.fuzzy:
            return text
        terms = self.load()
        return fuzzy_correct(text, terms) if terms else text


def retire_vocabulary(old_file, new_file) -> bool:
    """10.4: the old "mis-heard -> correct" pairs are dropped (the user decided; no migration). Move
    vocabulary.json aside to vocabulary.old.json once. True if it moved."""
    old_file, new_file = Path(old_file), Path(new_file)
    aside = old_file.with_name("vocabulary.old.json")
    if old_file.exists() and not aside.exists():
        try:
            os.replace(old_file, aside)
            return True
        except OSError:
            return False
    return False
