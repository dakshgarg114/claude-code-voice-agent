"""Smart end of turn (item 20).

If the transcript so far looks unfinished ("... and um."), wait longer before ending the
user's turn. Stdlib only.
"""

from __future__ import annotations

import re

EXTENDED_SILENCE_S = 3.0

# Words that, when they are the last word, suggest the speaker isn't done.
TRAILING_WORDS = {
    # fillers
    "uh", "um", "umm", "uhm", "erm", "er", "ah", "hmm", "mm",
    # conjunctions / connectors
    "and", "so", "like", "but", "because", "cause", "cuz", "or", "nor", "then", "if", "that",
    "which", "who", "whose", "where", "when", "while", "although", "though", "unless",
    "whether", "than", "plus",
    # articles / determiners / pronoun subjects
    "the", "a", "an", "my", "your", "our", "their", "his", "its", "i", "we",
    # prepositions
    "to", "of", "with", "for", "in", "on", "at", "from", "about", "into", "onto", "by",
    "through", "over", "under", "between", "without", "via", "per", "as", "towards", "toward",
    # auxiliaries / modals
    "is", "are", "was", "were", "am", "be", "been", "being", "can", "could", "should",
    "would", "will", "shall", "may", "might", "must", "do", "does", "did", "have", "has",
    "had", "gonna", "wanna", "let's",
    # 6.6: words that announce what comes next ("the file called", "a message saying", "everything except")
    "called", "named", "titled", "saying", "except", "including", "excluding", "versus", "vs", "until",
    "till", "unlike", "besides", "regarding", "concerning", "against", "among", "across", "along",
    "during", "within", "beyond", "upon", "whereas",
}

# 6.6: speech recognition adds "?" to a paused yes/no question ("Can you check the weather for?"). These
# endings are unfinished even with a "?" ...
STRONG_TRAILING = {
    "uh", "um", "umm", "uhm", "erm", "er", "ah", "hmm", "mm", "and", "or", "but", "because", "so",
    "the", "a", "an", "my", "your", "our", "their", "his", "its", "to", "of", "with", "for", "in", "on",
    "at", "from", "about", "into", "by", "than", "if",
}
# ... unless it's a wh-question, where a final preposition is normal English ("What is it for?")
WH_WORDS = {"what", "what's", "where", "where's", "who", "who's", "whom", "which", "how", "why"}
PREPOSITIONS = {"to", "of", "with", "for", "in", "on", "at", "from", "about", "into", "by"}
# 6.6: "remind me to ..." heard as "remind me too": these verbs + a pronoun + "too" are unfinished
TO_VERBS = {"remind", "ask", "want", "need", "expect", "invite", "teach", "help", "get", "allow",
            "encourage", "tell", "wants", "needs", "asked", "told"}
PRONOUNS = {"me", "him", "her", "them", "us", "you", "it"}

TRAILING_PHRASES = {
    ("you", "know"), ("i", "mean"), ("kind", "of"), ("sort", "of"), ("and", "then"),
    ("as", "well", "as"), ("such", "as"), ("in", "order", "to"), ("so", "that"),
    ("or", "something"), ("let", "me", "see"), ("let", "me", "think"),
    # an auxiliary + "you"/"we"/"I" at the very end: "and can you", "could you", "should we"
    ("can", "you"), ("could", "you"), ("would", "you"), ("will", "you"), ("do", "you"),
    ("did", "you"), ("can", "we"), ("could", "we"), ("should", "we"), ("shall", "we"),
    ("can", "i"), ("could", "i"), ("should", "i"), ("do", "we"), ("are", "you"),
}

# Common complete endings that would otherwise trip the word list.
COMPLETE_ENDINGS = {
    ("think", "so"), ("hope", "so"), ("guess", "so"), ("believe", "so"), ("not", "so"),
    ("do", "so"), ("said", "so"), ("even", "so"), ("and", "so", "on"),
    ("like", "that"), ("about", "that"), ("do", "that"), ("did", "that"), ("is", "that"),
    ("for", "that"), ("with", "that"), ("all", "that"), ("of", "that"), ("on", "that"),
    ("to", "that"), ("try", "that"), ("change", "that"), ("fix", "that"), ("undo", "that"),
    ("remove", "that"), ("delete", "that"), ("read", "that"), ("repeat", "that"),
    ("say", "that"), ("see", "that"), ("know", "that"), ("love", "that"), ("like", "that"),
    ("i", "do"), ("you", "do"), ("we", "do"), ("they", "do"), ("i", "did"), ("i", "can"),
    ("you", "can"), ("i", "will"), ("you", "will"), ("i", "am"), ("i", "have"),
    ("i", "would"), ("i", "could"), ("i", "should"), ("it", "is"), ("that", "is"),
    ("there", "is"), ("here", "it", "is"), ("go", "ahead", "and", "do"), ("i", "was"),
    ("it", "was"), ("you", "are"), ("we", "are"), ("they", "are"), ("it", "does"),
    ("it", "did"), ("it", "will"), ("it", "can"), ("it", "has"), ("i", "had"),
    ("me", "too"), ("what's", "that"), ("what", "is", "that"), ("what", "was", "that"),
    ("who", "is", "that"), ("why", "is", "that"), ("how", "is", "that"), ("we", "have"),
    ("you", "have"), ("they", "have"), ("i", "think", "so"), ("as", "well"), ("look", "into", "it"), ("turn", "it", "on"), ("log", "in"),
    ("sign", "in"), ("come", "in"), ("check", "in"), ("plug", "in"), ("zoom", "in"),
    ("turn", "on"), ("hold", "on"), ("go", "on"), ("carry", "on"), ("move", "on"),
    ("come", "on"), ("switch", "on"), ("log", "on"), ("keep", "going"),
}

SHORT_COMPLETE = {
    "yes", "yeah", "yep", "yup", "no", "nope", "nah", "ok", "okay", "thanks", "thank you",
    "stop", "sure", "right", "correct", "done", "cancel", "go ahead", "do it", "please",
    "never mind", "nevermind", "exactly", "great", "perfect", "cool", "alright", "all right",
    "got it", "sounds good", "not now", "later", "wait", "pause", "continue", "next",
}

_WORD_RX = re.compile(r"[a-z0-9']+")


def seems_unfinished(text: str) -> bool:
    """True when the transcript so far looks like the speaker will keep going."""
    if not text:
        return False
    t = text.strip().lower().replace("’", "'")
    if not t:
        return False
    # Trailing closing quotes/brackets don't change the verdict.
    t = t.rstrip("\"')]} ")
    if not t:
        return False
    if t.endswith("?"):
        qw = _WORD_RX.findall(t)
        if not qw or qw[-1] not in STRONG_TRAILING:
            return False
        if qw[-1] in PREPOSITIONS and any(w in WH_WORDS for w in qw):
            return False                     # "What is it for?", "Who did you go with?"
        return True                          # "Can you check the weather for?"
    if t.endswith("...") or t.endswith("…") or t[-1] in ",-–—:;&+/":
        return True
    t = t.rstrip(".!;\"') ")
    if not t:
        return False
    words = _WORD_RX.findall(t)
    if not words:
        return False
    if " ".join(words) in SHORT_COMPLETE:
        return False
    if len(words) >= 3 and words[-1] == "too" and words[-2] in PRONOUNS and words[-3] in TO_VERBS:
        return True                          # "Remind me too." = "Remind me to ..." (6.6)
    for n in (4, 3, 2):
        if len(words) >= n and tuple(words[-n:]) in COMPLETE_ENDINGS:
            return False
    for n in (3, 2):
        if len(words) >= n and tuple(words[-n:]) in TRAILING_PHRASES:
            return True
    return words[-1] in TRAILING_WORDS


class TurnEndPolicy:
    def __init__(self, silence_s: float, smart: bool = True):
        self.silence_s = float(silence_s)
        self.smart = bool(smart)

    def needed_silence(self, partial_text: str) -> float:
        """Seconds of silence needed to end the turn given the transcript so far."""
        if self.smart and seems_unfinished(partial_text):
            return max(self.silence_s, EXTENDED_SILENCE_S)
        return self.silence_s
