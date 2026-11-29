"""Understand spoken answers to popups: yes/no and pick-an-option (item 14). Stdlib only."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

FILLERS = {"uh", "um", "umm", "uhm", "er", "erm", "ah", "hmm", "mm", "well", "oh", "so",
           "like", "okay so", "hey", "claude"}

# Phrases checked before single words (longest first). Neutral = unclear.
_NEUTRAL = ["i don't know", "i dont know", "don't know", "not sure", "i'm not sure", "maybe",
            "let me think", "hold on", "wait", "what", "huh", "repeat that", "say again",
            "one second", "hang on"]
_YES_PHRASES = ["no problem", "no worries", "why not", "of course", "go ahead", "do it",
                "please do", "sounds good", "that's fine", "thats fine", "that's okay",
                "fine by me", "i don't mind", "don't mind", "yes please", "let's do it",
                "lets do it", "go for it", "make it so", "all right", "alright", "absolutely",
                "definitely", "for sure", "i approve", "allow it", "you can", "you may",
                "do that", "proceed", "carry on", "confirm", "confirmed", "affirmative",
                "correct", "that's right", "right"]
_NO_PHRASES = ["don't do it", "do not", "don't", "dont", "no thanks", "no thank you",
               "not now", "not yet", "never mind", "nevermind", "hold off", "please don't",
               "no way", "i said no", "skip it", "skip", "leave it", "negative", "abort"]
_YES_WORDS = {"yes", "yeah", "yea", "yep", "yup", "ya", "sure", "ok", "okay", "allow",
              "approve", "approved", "accept", "fine", "agreed", "certainly", "aye", "k"}
_NO_WORDS = {"no", "nope", "nah", "deny", "denied", "stop", "cancel", "reject", "never",
             "decline", "refuse", "disallow", "dismiss", "wrong"}


def _clean(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[^\w'\s#]+", " ", t)
    return " ".join(t.split())


def _find(phrase: str, text: str) -> int:
    m = re.search(rf"(?<![\w']){re.escape(phrase)}(?![\w'])", text)
    return m.start() if m else -1


def parse_yes_no(text) -> bool | None:
    """True for yes-ish, False for no-ish, None if unclear. The earliest decisive phrase wins."""
    t = _clean(text)
    if not t:
        return None
    words = [w for w in t.split() if w not in FILLERS]
    if not words:
        return None
    t = " ".join(words)
    hits: list[tuple[int, int, bool | None]] = []   # (position, -length, verdict)
    masked = t
    groups = [(p, None) for p in _NEUTRAL] + [(p, True) for p in _YES_PHRASES] + \
             [(p, False) for p in _NO_PHRASES]
    groups.sort(key=lambda x: -len(x[0]))
    for phrase, verdict in groups:
        while True:
            i = _find(phrase, masked)
            if i < 0:
                break
            hits.append((i, -len(phrase), verdict))
            masked = masked[:i] + "\x00" * len(phrase) + masked[i + len(phrase):]
    for m in re.finditer(r"[\w']+", masked):
        w = m.group(0)
        if w in _YES_WORDS:
            hits.append((m.start(), -len(w), True))
        elif w in _NO_WORDS:
            hits.append((m.start(), -len(w), False))
    if not hits:
        return None
    hits.sort()
    verdict = hits[0][2]
    if verdict is None:
        # "wait, yes" -> yes; "not sure" alone -> None
        rest = [h[2] for h in hits[1:] if h[2] is not None]
        return rest[0] if rest else None
    return verdict


_CARDINALS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
              "eight": 8, "nine": 9, "ten": 10, "won": 1, "to": 2, "too": 2, "for": 4,
              "free": 3, "tree": 3}
_STRICT_CARDINALS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                     "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
             "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
             "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5, "6th": 6, "7th": 7, "8th": 8,
             "9th": 9, "10th": 10}
_LAST = {"last", "final", "bottom"}
_OPTION_WORDS = {"option", "number", "choice", "item", "#", "no"}


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _label_match(t: str, options: list[str]) -> int | None:
    labels = [_clean(o) for o in options]
    # exact
    for i, l in enumerate(labels):
        if l and t == l:
            return i
    # label fully contained in what was said (prefer the longest label)
    contained = [(len(l), i) for i, l in enumerate(labels)
                 if l and len(l) >= 3 and _find(l, t) >= 0]
    if contained:
        contained.sort(reverse=True)
        if len(contained) == 1 or contained[0][0] > contained[1][0]:
            return contained[0][1]
    # fuzzy: string ratio blended with token overlap
    tt = set(t.split()) - FILLERS - {"the", "a", "an", "one", "option", "please", "i", "want",
                                     "pick", "choose", "use", "go", "with", "let's", "lets"}
    if tt:
        subset = [i for i, l in enumerate(labels) if l and tt <= set(l.split())]
        if len(subset) == 1:
            return subset[0]
    scores = []
    for i, l in enumerate(labels):
        if not l:
            scores.append(0.0)
            continue
        lt = set(l.split())
        overlap = len(tt & lt) / len(lt) if lt else 0.0
        prec = len(tt & lt) / len(tt) if tt else 0.0
        r = max(_ratio(t, l), max((_ratio(w, l) for w in t.split()), default=0.0))
        scores.append(max(r, 0.6 * overlap + 0.4 * prec))
    if not scores:
        return None
    best = max(range(len(scores)), key=lambda i: scores[i])
    second = max((s for i, s in enumerate(scores) if i != best), default=0.0)
    if scores[best] >= 0.6 and scores[best] - second >= 0.1:
        return best
    return None


def parse_option(text, options: list[str]) -> int | None:
    """Return the 0-based index of the option the user picked, or None if unclear."""
    options = list(options or [])
    n = len(options)
    t = _clean(text)
    if not t or not n:
        return None
    words = [w for w in t.split() if w not in FILLERS]
    if not words:
        return None
    t = " ".join(words)

    def ok(k: int | None) -> int | None:
        return k - 1 if k is not None and 1 <= k <= n else None

    labels = [_clean(o) for o in options]
    if t in labels:
        return labels.index(t)

    # "option two", "number 2", "choice three", "#2"
    m = re.search(r"(?<![\w'])(?:option|number|choice|item|no)\s*#?\s*(\w+)", t) or \
        re.search(r"#\s*(\d+)", t)
    if m:
        tok = m.group(1)
        k = int(tok) if tok.isdigit() else _CARDINALS.get(tok, _ORDINALS.get(tok))
        if ok(k) is not None:
            return ok(k)

    # "second to last", "last", "first", "the third one"
    if re.search(r"\b(?:second|next)\s+(?:to|from)\s+(?:the\s+)?last\b", t) or \
            "penultimate" in words:
        return n - 2 if n >= 2 else None
    for i, w in enumerate(words):
        if w in _ORDINALS:
            if w == "second" and i > 0 and words[i - 1] in {"a", "one", "just"}:
                continue  # "wait a second"
            return ok(_ORDINALS[w])
        if w in _LAST:
            return n - 1
    if "middle" in words and n % 2 == 1:
        return n // 2

    # Label text (before bare numbers, so a label like "Python 3" can be said directly).
    li = _label_match(t, options)
    if li is not None:
        return li

    # Bare numbers in short answers: "two", "2", "the 2 please"
    if len(words) <= 4:
        for w in words:
            if w.isdigit():
                return ok(int(w))
        for w in words:
            if w in _STRICT_CARDINALS:
                if w == "one" and len(words) > 1 and words[words.index(w) - 1] in {
                        "that", "this", "the", "which", "other", "same", "another"}:
                    continue
                return ok(_STRICT_CARDINALS[w])
    return None


# 4.3: confirm popups with their own button labels ("Continue" / "Discard", "Resume" / "Not now",
# "Run" / "Skip"): the label words count first (earliest one wins), then plain yes/no.
_CONFIRM_YES = ("continue", "carry on", "keep going", "resume", "go ahead", "run it", "run", "restart",
                "pick up")
_CONFIRM_NO = ("discard", "drop it", "throw it away", "not now", "skip", "cancel", "forget it", "leave it",
               "later", "don't")


def parse_confirm(text, yes_label=None, no_label=None) -> bool | None:
    t = _clean(text)
    if not t:
        return None
    yes = [w for w in [(_clean(yes_label) if yes_label else "")] + list(_CONFIRM_YES) if w]
    no = [w for w in [(_clean(no_label) if no_label else "")] + list(_CONFIRM_NO) if w]
    hits = []
    for phrases, verdict in ((no, False), (yes, True)):
        for p in phrases:
            m = re.search(r"(?<![\w'])" + re.escape(p) + r"(?![\w'])", t)
            if m:
                hits.append((m.start(), -len(p), verdict))
    if hits:
        hits.sort()
        return hits[0][2]
    return parse_yes_no(text)
