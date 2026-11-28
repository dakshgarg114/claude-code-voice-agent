"""Unit tests for app/library.py (R5: Agents & Skills) and its app tools, in temp workspaces.
Nothing goes to the real Trash (library.TRASH is replaced).

  .venv/bin/python tests/library_test.py      (or pytest tests/library_test.py)
"""
import asyncio
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))

import library  # noqa: E402

TRASHED = []


def fake_trash(path):
    TRASHED.append(Path(path).name)
    if Path(path).is_dir():
        shutil.rmtree(path)
    else:
        Path(path).unlink()


library.TRASH = fake_trash


def workspace() -> Path:
    d = Path(tempfile.mkdtemp(prefix="lib-test-"))
    shutil.copytree(ROOT / "workspace-template", d / "ws")
    return d / "ws"


def names(root, kind):
    return [it["id"] for it in library.list_items(root)[kind]]


def test_list_template():
    root = workspace()
    r = library.list_items(root)
    assert [a["id"] for a in r["agents"]] == ["coder", "researcher", "reviewer"]
    assert [s["id"] for s in r["skills"]] == ["delegate-task", "status-report"]
    coder = r["agents"][0]
    assert coder["tools"] == ["Read", "Edit", "Write", "Bash", "Grep", "Glob"]
    assert coder["description"].startswith("Implements") and coder["enabled"]
    assert r["skills"][0]["description"].startswith("Turn a spoken request")


def test_frontmatter_parser():
    meta, body = library.parse_frontmatter(
        '---\nname: x\ndescription: "Has: a colon"\ntools:\n  - Read\n  - Bash\nnote: >\n  folded\n  text\n---\n\nBody\n')
    assert meta == {"name": "x", "description": "Has: a colon", "tools": ["Read", "Bash"], "note": "folded text"}
    assert body == "Body\n"
    assert library.parse_frontmatter("no header")[0] == {}
    assert library.parse_frontmatter("---\ntools: [Read, Grep]\n---\n")[0]["tools"] == ["Read", "Grep"]


def test_create_agent_and_skill():
    root = workspace()
    it = library.create_agent(root, "Test Runner!", "Runs the tests: reports failures.", "You run tests.",
                              "Read, Bash")
    assert it["id"] == "test-runner" and it["tools"] == ["Read", "Bash"]
    text = (root / ".claude/agents/test-runner.md").read_text()
    meta, body = library.parse_frontmatter(text)
    assert meta == {"name": "test-runner", "description": "Runs the tests: reports failures.", "tools": "Read, Bash"}
    assert body.strip() == "You run tests."
    try:   # valid YAML too, if PyYAML happens to be installed
        import yaml
        assert yaml.safe_load(text.split("---")[1])["description"] == "Runs the tests: reports failures."
    except ImportError:
        pass
    assert library.create_agent(root, "plain", "Does things.")["tools"] == library.DEFAULT_TOOLS
    assert library.create_agent(root, "everything", "All tools.", tools="all")["tools"] == []
    assert "tools:" not in (root / ".claude/agents/everything.md").read_text()
    s = library.create_skill(root, "Weekly Summary", "Summarise the week.", "1. Look\n2. Say")
    assert s["id"] == "weekly-summary"
    meta, body = library.parse_frontmatter((root / ".claude/skills/weekly-summary/SKILL.md").read_text())
    assert meta == {"name": "weekly-summary", "description": "Summarise the week."}
    assert "1. Look" in body
    assert "weekly-summary" in names(root, "skills")


def test_create_refuses_bad_input_and_overwrite():
    root = workspace()
    before = (root / ".claude/agents/coder.md").read_text()
    for call in (lambda: library.create_agent(root, "Coder", "x"),
                 lambda: library.create_skill(root, "status report", "x")):
        try:
            call()
            raise AssertionError("overwrote")
        except FileExistsError:
            pass
    assert (root / ".claude/agents/coder.md").read_text() == before
    for bad in (lambda: library.create_agent(root, "!!!", "x"), lambda: library.create_agent(root, "ok", ""),
                lambda: library.create_agent(root, "ok2", "d", tools="Read\nBash"),
                lambda: library.create_skill(root, "disabled", "d")):
        try:
            bad()
            raise AssertionError("accepted bad input")
        except ValueError:
            pass
    # a disabled item with the same name also blocks creation
    library.set_enabled(root, "agent", "reviewer", False)
    try:
        library.create_agent(root, "reviewer", "x")
        raise AssertionError("overwrote disabled")
    except FileExistsError:
        pass


def test_read_and_save():
    root = workspace()
    r = library.read_item(root, "agent", "coder")
    assert r["content"].startswith("---\nname: coder")
    library.write_item(root, "agent", "coder", r["content"].replace("You are a coding helper", "You code"))
    assert "You code" in (root / ".claude/agents/coder.md").read_text()
    try:
        library.write_item(root, "agent", "coder", "no header any more")
        raise AssertionError("saved a file without frontmatter")
    except ValueError:
        pass
    assert "You code" in (root / ".claude/agents/coder.md").read_text()


def test_duplicate():
    root = workspace()
    d = library.duplicate(root, "agent", "coder")
    assert d["id"] == "coder-copy" and d["name"] == "coder-copy"
    assert library.duplicate(root, "agent", "coder")["id"] == "coder-copy-2"
    s = library.duplicate(root, "skill", "delegate-task")
    assert s["id"] == "delegate-task-copy"
    assert library.parse_frontmatter((root / ".claude/skills/delegate-task-copy/SKILL.md").read_text())[0]["name"] \
        == "delegate-task-copy"
    assert library.read_item(root, "agent", "coder")["name"] == "coder"


def test_disable_enable():
    root = workspace()
    a = library.set_enabled(root, "agent", "coder", False)
    assert not a["enabled"]
    assert not (root / ".claude/agents/coder.md").exists()
    assert (root / ".claude/agents/disabled/coder.md.disabled").is_file()
    # nothing in .claude/agents/ matches *.md recursively any more (Claude Code scans recursively)
    assert "coder.md" not in [p.name for p in (root / ".claude/agents").rglob("*.md")]
    items = library.list_items(root)["agents"]
    assert [(i["id"], i["enabled"]) for i in items][-1] == ("coder", False)
    s = library.set_enabled(root, "skills", "status-report", False)
    assert not s["enabled"]
    assert (root / ".claude/skills/disabled/status-report/SKILL.md.disabled").is_file()
    assert not (root / ".claude/skills/status-report").exists()
    assert all("disabled" not in str(p) for p in (root / ".claude/skills").rglob("SKILL.md"))
    library.set_enabled(root, "agent", "coder", True)
    library.set_enabled(root, "skill", "status-report", True)
    assert (root / ".claude/agents/coder.md").is_file()
    assert (root / ".claude/skills/status-report/SKILL.md").is_file()
    assert all(i["enabled"] for k in ("agents", "skills") for i in library.list_items(root)[k])


def test_delete_uses_trash():
    root = workspace()
    TRASHED.clear()
    library.delete(root, "agent", "reviewer")
    library.set_enabled(root, "skill", "delegate-task", False)
    library.delete(root, "skill", "delegate-task")
    assert TRASHED == ["reviewer.md", "delegate-task"]
    assert "reviewer" not in names(root, "agents") and "delegate-task" not in names(root, "skills")
    try:
        library.delete(root, "agent", "reviewer")
        raise AssertionError("deleted twice")
    except FileNotFoundError:
        pass


def test_path_escape_refused():
    root = workspace()
    (root / "CLAUDE.md").write_text("keep me")
    outside = root.parent / "outside.md"
    outside.write_text("---\nname: x\ndescription: y\n---\n")
    for bad in ("../../CLAUDE", "../outside", "/etc/passwd", "a/b", "..", "", ".hidden"):
        for fn in (lambda: library.read_item(root, "agent", bad),
                   lambda: library.write_item(root, "agent", bad, "---\nname: a\ndescription: b\n---\n"),
                   lambda: library.delete(root, "skill", bad),
                   lambda: library.set_enabled(root, "agent", bad, False)):
            try:
                fn()
                raise AssertionError(f"accepted {bad!r}")
            except (ValueError, FileNotFoundError):
                pass
    # a symlink in .claude/agents pointing outside is refused too
    (root / ".claude/agents/link.md").symlink_to(outside)
    try:
        library.write_item(root, "agent", "link", "---\nname: a\ndescription: b\n---\n")
        raise AssertionError("followed a symlink out")
    except ValueError:
        pass
    try:
        library._kind("CLAUDE")
        raise AssertionError("bad kind")
    except ValueError:
        pass
    assert (root / "CLAUDE.md").read_text() == "keep me"
    assert outside.read_text() == "---\nname: x\ndescription: y\n---\n"


def test_resolve():
    root = workspace()
    assert library.resolve(root, "skill", "Status Report") == "status-report"
    assert library.resolve(root, "agents", "Coder") == "coder"


# ---------------------------------------------------------------- app tools

class FakeEngine:
    def __init__(self, root, confirm=True):
        self.root, self.confirm, self.events, self.prompts = root, confirm, [], []

    def _ws_root(self):
        return self.root

    def emit(self, ev):
        self.events.append(ev)

    async def _open_prompt(self, data):
        self.prompts.append(data)
        return self.confirm


def app_tools_for(engine):
    import app_tools
    captured = {}
    real = app_tools.create_sdk_mcp_server
    app_tools.create_sdk_mcp_server = lambda name, tools: captured.setdefault("tools", tools)
    try:
        app_tools.build_app_server(engine)
    finally:
        app_tools.create_sdk_mcp_server = real
    return {t.name: t.handler for t in captured["tools"]}


def run(coro):
    return asyncio.run(coro)


def test_app_tools():
    root = workspace()
    eng = FakeEngine(root)
    t = app_tools_for(eng)
    for name in ("create_agent_type", "create_skill", "list_agent_types", "list_skills",
                 "set_agent_or_skill_enabled", "delete_agent_or_skill", "open_panel"):
        assert name in t, name
    r = run(t["create_agent_type"]({"name": "Doc Writer", "description": "Writes docs.",
                                    "instructions": "You write docs.", "tools": "Read, Write"}))
    assert not r.get("is_error") and (root / ".claude/agents/doc-writer.md").is_file()
    assert {"type": "library"} in eng.events
    r = run(t["create_agent_type"]({"name": "doc writer", "description": "again", "instructions": "", "tools": ""}))
    assert r.get("is_error")
    r = run(t["create_skill"]({"name": "Morning brief", "description": "Morning summary.", "instructions": "Do it."}))
    assert not r.get("is_error") and (root / ".claude/skills/morning-brief/SKILL.md").is_file()
    assert "doc-writer" in run(t["list_agent_types"]({}))["content"][0]["text"]
    assert "morning-brief" in run(t["list_skills"]({}))["content"][0]["text"]
    r = run(t["set_agent_or_skill_enabled"]({"kind": "agent", "name": "Doc Writer", "enabled": False}))
    assert "disabled" in r["content"][0]["text"]
    assert "(disabled)" in run(t["list_agent_types"]({}))["content"][0]["text"]
    TRASHED.clear()
    eng.confirm = False
    run(t["delete_agent_or_skill"]({"kind": "skill", "name": "morning brief"}))
    assert (root / ".claude/skills/morning-brief").is_dir() and len(eng.prompts) == 1
    eng.confirm = True
    run(t["delete_agent_or_skill"]({"kind": "skill", "name": "morning brief"}))
    assert not (root / ".claude/skills/morning-brief").exists() and TRASHED == ["morning-brief"]
    for alias, want in (("files", "agents_skills"), ("library", "agents_skills"), ("Skills", "agents_skills"),
                        ("agents", "agents"), ("usage", "usage")):
        eng.events.clear()
        assert not run(t["open_panel"]({"panel": alias})).get("is_error")
        assert eng.events == [{"type": "ui", "action": "open_panel", "panel": want}]
    assert run(t["open_panel"]({"panel": "nope"})).get("is_error")


def test_phone_cannot_write():
    import web_server
    assert {"lib_list", "lib_read"} <= web_server.ALLOWED
    for m in ("lib_save", "lib_create", "lib_duplicate", "lib_set_enabled", "lib_delete", "lib_start_agent",
              "ws_write", "ws_new"):
        assert m not in web_server.ALLOWED, m


if __name__ == "__main__":
    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            print(f"FAIL  {name}: {e!r}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
