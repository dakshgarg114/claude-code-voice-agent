"""R7: changing the workspace folder (copy / move / fresh / cancel), offline.

  .venv/bin/python tests/workspace_change_test.py          # offline checks
  .venv/bin/python tests/workspace_change_test.py --live   # + by voice (haiku, a cent or so)

Everything happens in temp folders: the data dir, the workspaces and the Claude Code projects root
(VOICE_AGENT_CLAUDE_PROJECTS), so ~/.claude and the live workspace are never touched.
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="voice-agent-wschange-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(TMP / "data")
os.environ["VOICE_AGENT_CLAUDE_PROJECTS"] = str(TMP / "projects")
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))

import workspace  # noqa: E402

results = {}


def check(name, ok):
    results[name] = bool(ok)


def make_old(name: str) -> Path:
    old = TMP / name
    (old / ".claude" / "agents").mkdir(parents=True)
    (old / ".claude" / "skills" / "mine").mkdir(parents=True)
    (old / "CLAUDE.md").write_text("my rules")
    (old / ".claude" / "agents" / "helper.md").write_text("---\nname: helper\n---\nhi")
    (old / ".claude" / "skills" / "mine" / "SKILL.md").write_text("---\nname: mine\n---\nsteps")
    (old / "notes.txt").write_text("not part of the setup")
    mem = workspace.memory_dir(old)
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("- remembered")
    return old


def unit():
    check("slug like Claude Code", workspace.project_slug("/Users/x/my.folder") == "-Users-x-my-folder")
    check("memory dir under the temp projects root", str(workspace.memory_dir("/a/b")).startswith(str(TMP)))
    check("needs_setup: missing folder", workspace.needs_setup(TMP / "nope"))

    # copy
    old = make_old("old-copy")
    new = TMP / "new-copy"
    r = workspace.change_workspace(old, new, "copy")
    check("copy: CLAUDE.md, agents, skills copied", (new / "CLAUDE.md").read_text() == "my rules"
          and (new / ".claude/agents/helper.md").is_file() and (new / ".claude/skills/mine/SKILL.md").is_file())
    check("copy: memory copied", (workspace.memory_dir(new) / "MEMORY.md").read_text() == "- remembered")
    check("copy: old folder untouched", (old / "CLAUDE.md").is_file() and workspace.memory_dir(old).is_dir()
          and (old / ".claude/agents/helper.md").is_file())
    check("copy: other files not carried", not (new / "notes.txt").exists())
    check("copy: new folder no longer needs setup", not workspace.needs_setup(new) and r["memory"])

    # copy never overwrites
    old2 = make_old("old-copy2")
    new2 = TMP / "new-copy2"
    new2.mkdir()
    (new2 / "CLAUDE.md").write_text("theirs")
    r = workspace.change_workspace(old2, new2, "copy")
    check("copy: never overwrites", (new2 / "CLAUDE.md").read_text() == "theirs" and "CLAUDE.md" in r["kept"])

    # move
    old3 = make_old("old-move")
    new3 = TMP / "new-move"
    r = workspace.change_workspace(old3, new3, "move")
    check("move: setup now in the new folder", (new3 / "CLAUDE.md").read_text() == "my rules"
          and (new3 / ".claude/skills/mine/SKILL.md").is_file()
          and (workspace.memory_dir(new3) / "MEMORY.md").is_file())
    check("move: gone from the old folder", not (old3 / "CLAUDE.md").exists()
          and not (old3 / ".claude/agents").exists() and not workspace.memory_dir(old3).exists())
    check("move: other files stay", (old3 / "notes.txt").is_file())

    # move with a conflict keeps both copies
    old4 = make_old("old-move2")
    new4 = TMP / "new-move2"
    (new4 / ".claude" / "agents").mkdir(parents=True)
    (new4 / ".claude" / "agents" / "helper.md").write_text("their helper")
    r = workspace.change_workspace(old4, new4, "move")
    check("move: conflict keeps both", (new4 / ".claude/agents/helper.md").read_text() == "their helper"
          and (old4 / ".claude/agents/helper.md").is_file() and "CLAUDE.md" in r["moved"])

    # fresh
    old5 = make_old("old-fresh")
    new5 = TMP / "new-fresh"
    workspace.change_workspace(old5, new5, "fresh")
    check("fresh: template copied", (new5 / ".claude/agents/coder.md").is_file()
          and (new5 / "CLAUDE.md").read_text() == (ROOT / "workspace-template/CLAUDE.md").read_text())
    check("fresh: old untouched", (old5 / "CLAUDE.md").read_text() == "my rules")
    try:
        workspace.change_workspace(old5, new5, "bogus")
        check("bad mode refused", False)
    except ValueError:
        check("bad mode refused", True)


def engine_level():
    """Engine.workspace_choice / change_workspace (the engine isn't started: no Claude, no mic)."""
    data = Path(os.environ["VOICE_AGENT_DATA_DIR"])
    data.mkdir(parents=True, exist_ok=True)
    old = make_old("eng-old")
    (data / "settings.json").write_text(json.dumps({"cwd": str(old), "mute": True, "auto_listen": False}))
    from engine import Engine
    eng = Engine(lambda ev: None)
    new = TMP / "eng-new"
    info = eng.workspace_choice(str(new))
    check("engine: empty folder needs a choice", info["needs_choice"] and info["old_has_setup"])
    r = eng.change_workspace(str(new))
    check("engine: no mode -> asks, nothing changed", not r["ok"] and r["needs_choice"]
          and eng.settings["cwd"] == str(old) and not new.exists())
    r = eng.change_workspace(str(new), "cancel")
    check("engine: cancel changes nothing", r.get("cancelled") and eng.settings["cwd"] == str(old))
    r = eng.change_workspace(str(new), "copy")
    check("engine: copy switches cwd and starts a new chat in it", r["ok"] and eng.settings["cwd"] == str(new)
          and json.loads((data / "settings.json").read_text())["cwd"] == str(new) and (new / "CLAUDE.md").is_file())
    check("engine: same folder is a no-op", eng.change_workspace(str(new)).get("unchanged"))
    ready = make_old("eng-ready")      # a folder that already has a setup: just switch
    r = eng.change_workspace(str(ready))
    check("engine: folder with a setup switches without a choice", r["ok"] and eng.settings["cwd"] == str(ready))
    check("engine: relative path refused", not eng.change_workspace("relative/path")["ok"])

    # the wizard's workspace step offers the same choice
    from setup_wizard import SetupWizard
    wiz = SetupWizard(eng, downloader=lambda *a: None, is_cached=lambda r: True, mic_status=lambda: "unknown",
                      opener=lambda *a: None, open_mic=lambda: True, close_mic=lambda: None, speak=lambda t: None)
    target = TMP / "wiz-new"
    r = wiz.init_workspace(str(target))
    check("wizard: offers the choice", r.get("needs_choice") and not target.exists())
    r = wiz.init_workspace(str(target), "move")
    check("wizard: move carried the setup", (target / "CLAUDE.md").read_text() == "my rules"
          and not (ready / "CLAUDE.md").exists() and eng.settings["cwd"] == str(target))
    blank = TMP / "wiz-blank"
    eng.settings["cwd"] = str(TMP / "empty-home")
    r = wiz.init_workspace(str(blank))
    check("wizard: no setup to carry -> template, no question", not r.get("needs_choice")
          and (blank / ".claude/agents/coder.md").is_file())


def live():
    """By voice: "change the workspace to <folder>" -> question popup answered "Copy the current setup"."""
    sys.path.insert(0, str(ROOT / "tests"))
    import engine_test
    os.environ["VOICE_AGENT_DATA_DIR"] = str(TMP / "data")   # engine.py was imported with this one
    old = make_old("live-old")
    new = TMP / "live-new"
    prompts = []

    def answer(p):
        prompts.append(p)
        if p["kind"] == "question":
            q = p["questions"][0]
            return {q["question"]: "Copy the current setup"}
        return True

    eng, events = engine_test.run([f"Change your workspace folder to {new}. Use the app tool for it."],
                                  linger=8, settings={"cwd": str(old)}, answer=answer)
    q = next((p for p in prompts if p["kind"] == "question"), None)
    labels = [o["label"] for o in q["questions"][0]["options"]] if q else []
    check("live: popup offered copy/move/fresh/cancel", labels == ["Copy the current setup", "Move it",
                                                                   "Start fresh from the template", "Cancel"])
    check("live: popup warns about the restart", bool(q) and "restarts" in q["questions"][0]["question"])
    check("live: copied and switched after the reply", (new / "CLAUDE.md").read_text() == "my rules"
          and eng.settings["cwd"] == str(new) and (old / "CLAUDE.md").is_file())


if __name__ == "__main__":
    unit()
    engine_level()
    if "--live" in sys.argv:
        live()
    failed = 0
    for k, v in results.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
        failed += not v
    print("ALL PASS" if not failed else f"{failed} FAILED", flush=True)
    os._exit(1 if failed else 0)
