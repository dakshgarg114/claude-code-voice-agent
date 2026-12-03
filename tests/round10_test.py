"""Round 10 offline checks (no Claude, no mic, no audio, no screen, throwaway data dirs).

  .venv/bin/python tests/round10_test.py               # every group
  .venv/bin/python tests/round10_test.py about words   # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r10-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ["VOICE_AGENT_CLAUDE_PROJECTS"] = str(DATA / "claude-projects")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)[:300]))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:200] if detail else ''}", flush=True)


# ------------------------------------------------------------------ 10.1 About

def group_about():
    import base64
    import app_info
    a = app_info.about_info()
    check("10.1 About me is exactly the agreed text", a["about_me"] ==
          "I'm Daksh Garg, an indie developer building native Mac tools, secure systems and AI agents, with a "
          "focus on security, agent design and developer experience.", a["about_me"])
    check("10.1 Why CVA is exactly the agreed text", a["why"] ==
          "To get developers back into flow. You talk, listen and read at the same time: speak your intent, hear "
          "the answer, read the details on screen. More of your senses work on the problem at once, and your hands "
          "stay free.", a["why"])
    check("10.1 no history, no company names", "history" not in a and not any(
        w in json.dumps(a) for w in ("Silence", "CoinDCX", "MetaMask", "ZenGo")))
    icon = a.get("icon", "")
    ok = icon.startswith("data:image/png;base64,")
    check("10.1 icon is a PNG data URL", ok and base64.b64decode(icon.split(",", 1)[1])[:8] == b"\x89PNG\r\n\x1a\n")
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("10.1 the page doesn't load ../icon.png and has no History", "../icon.png" not in ui
          and "about-history" not in ui and 'id="about-icon"' in ui and "ABOUT.icon" in ui)


GROUPS = {"about": group_about}


def main():
    want = sys.argv[1:] or list(GROUPS)
    for g in want:
        try:
            GROUPS[g]()
        except Exception as e:
            traceback.print_exc()
            check(f"group {g} crashed", False, e)
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
