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


# ------------------------------------------------------------------ 10.2 Context tab / built-in agents

def group_agents():
    import shutil
    import library
    library.TRASH = lambda p: shutil.rmtree(p) if Path(p).is_dir() else Path(p).unlink()
    ws = DATA / "ws-agents"
    shutil.copytree(ROOT / "workspace-template", ws)
    r = library.list_items(ws, builtin=True)
    check("10.2 built-in agent types are marked and default", [(a["id"], a.get("builtin"), a.get("is_default"))
          for a in r["agents"]] == [("coder", True, True), ("researcher", True, True), ("reviewer", True, True)], r["agents"])
    check("10.2 plain list (Claude's tools) is unchanged", all("builtin" not in a for a in library.list_items(ws)["agents"]))
    md = ws / ".claude/agents/coder.md"
    md.write_text(md.read_text() + "\nExtra line.\n")
    library.delete(ws, "agent", "reviewer")
    library.create_agent(ws, "mine", "My own type.")
    r = {a["id"]: a for a in library.list_items(ws, builtin=True)["agents"]}
    check("10.2 edited built-in shows as edited", r["coder"]["builtin"] and not r["coder"]["is_default"])
    check("10.2 removed built-in is listed as missing, last", r["reviewer"].get("missing") and
          list(r)[-1] == "reviewer" and "reviewer" not in [a["id"] for a in library.list_items(ws)["agents"]])
    check("10.2 a workspace type isn't built in", "builtin" not in r["mine"])
    library.restore_builtin(ws, "agent", "coder")
    library.restore_builtin(ws, "agent", "reviewer")
    r = {a["id"]: a for a in library.list_items(ws, builtin=True)["agents"]}
    check("10.2 restore resets text and adds a removed one back", r["coder"]["is_default"] and r["reviewer"]["is_default"]
          and not r["reviewer"].get("missing") and r["reviewer"]["enabled"])
    try:
        library.restore_builtin(ws, "agent", "mine")
        check("10.2 restore refuses a non-built-in type", False)
    except ValueError:
        check("10.2 restore refuses a non-built-in type", True)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    lib = (ROOT / "app" / "ui" / "library.js").read_text()
    check("10.2 Context tab has only the main agent box", 'id="ctx-main"' in ui and "ctx-helper" not in ui)
    check("10.2 helper prompt + restore in the sidebar library", "__helper__" in lib and "helper_prompt" in lib
          and "lib_restore" in lib and "def lib_restore" in (ROOT / "app" / "main.py").read_text())


GROUPS = {"about": group_about, "agents": group_agents}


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
