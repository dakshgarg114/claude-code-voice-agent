"""10.5: remove filler words ("um", "uh", "er", "ah", "hmm") from final transcripts before they're sent.

Whole words only, any case, with repeated letters ("ummm", "hmmm"). Punctuation stays tidy:
"So, um, what was I saying?" -> "So, what was I saying?", "Um, can you help?" -> "Can you help?",
"I think so, um." -> "I think so." A transcript of only fillers becomes "". Stdlib only.
Smart end of turn (app/turn_end.py) still sees the raw text: a trailing "um" means "not finished".
"""

import re

FILLER = re.compile(r"(?i)(?:u+m+|u+h+m*|e+rm*|a+h+|h+m+|m{3,})")   # not "err", not "mm" (millimetres)
_TOKEN = re.compile(r"^([\"'(\[“‘]*)(.*?)([\"')\]”’.,!?;:…-]*)$")
_END = re.compile(r"[.!?]|\?!|!\?")      # a sentence end; "um..." / "um…" is a pause, not an end


def strip_fillers(text: str) -> str:
    if not text or not FILLER.search(text):
        return text
    out: list[str] = []
    cap_next = False
    removed = False
    for tok in text.split():
        lead, core, trail = _TOKEN.match(tok).groups()
        if core and FILLER.fullmatch(core) and not lead:
            removed = True
            end = trail if _END.fullmatch(trail or "") else ""
            if end and out:
                out[-1] = re.sub(r"[,;:]+$", "", out[-1])
                if not re.search(r"[.!?…]$", out[-1]):
                    out[-1] += end
                cap_next = True
            elif not out or re.search(r"[.!?]$", out[-1]):     # it started a sentence
                cap_next = cap_next or core[:1].isupper()
            continue
        if cap_next:
            i = len(lead)
            if i < len(tok) and tok[i].islower():
                tok = tok[:i] + tok[i].upper() + tok[i + 1:]
            cap_next = False
        out.append(tok)
    if not removed:
        return text
    res = " ".join(out).strip()
    return re.sub(r"^[,;:\s]+", "", res)
