"""Round 8 offline checks (no Claude, no mic, no audio, no screen, throwaway data dirs).

  .venv/bin/python tests/round8_test.py              # every group
  .venv/bin/python tests/round8_test.py context      # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import asyncio
import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r8-test-"))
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


# ------------------------------------------------------------------ 8.1 Settings > Context

def group_context():
    import engine
    import prompts

    old = 5200          # round 7's append with screen control off (voice rules, vocab, about block, screen note)
    check("8.1 default context is a third of round 7's or less", len(prompts.DEFAULT_CONTEXT) <= old / 3,
          len(prompts.DEFAULT_CONTEXT))
    check("8.1 default helper text is short", len(prompts.DEFAULT_HELPER) < 700, len(prompts.DEFAULT_HELPER))
    low = prompts.DEFAULT_CONTEXT.lower()
    check("8.1 default keeps voice rules, typing rule, never-quit", all(w in low for w in
          ("speak tool", "short", "typing mode", "never quit", "cva")), "")
    check("8.1 default doesn't describe tools or servers", not re.search(r"mcp__|kokoro|connector", low), "")
    st = {**engine.DEFAULT_SETTINGS}
    check("8.1 settings keys exist, empty = default", st["context_prompt"] == "" and st["helper_prompt"] == ""
          and prompts.context_text(st) == prompts.DEFAULT_CONTEXT and prompts.helper_text(st) == prompts.DEFAULT_HELPER)
    fake = SimpleNamespace(settings={**st, "context_prompt": "MY TEXT", "helper_prompt": "MY HELPER"},
                           chat={"cwd": "/tmp/ws8"})
    a = prompts.main_append(fake, typing=False, screen_on=False)
    check("8.1 user's text first, then templated lines", a.startswith("MY TEXT") and "Current mode: voice" in a
          and "/tmp/ws8" in a and "Screen control is off" in a and "Data dir" in a, a[-300:])
    a2 = prompts.main_append(fake, typing=True, screen_on=True)
    check("8.1 typing mode + screen on lines", "Current mode: typing" in a2 and "Screen control is off" not in a2)
    full = prompts.main_append(SimpleNamespace(settings=st, chat={"cwd": "/tmp/ws8"}), False, False)
    check("8.1 whole default append (with templated lines) well under round 7's", len(full) < old / 2, len(full))
    h = prompts.helper_append(fake, "You are helper 'x'.", "# Your role: r\nDo r.")
    check("8.1 helper append: user text, who, role, facts", h.startswith("MY HELPER") and "helper 'x'" in h
          and "Your role" in h and "Data dir" in h, h[:200])
    src = (ROOT / "app" / "engine.py").read_text()
    check("8.1 engine uses prompts.main_append (no more voice/vocab/about/screen blocks)",
          "prompts.main_append" in src and "vocab_prompt(" not in src and "about_block(" not in src
          and "SCREEN_PROMPT" not in src)
    orch = (ROOT / "app" / "orchestrator.py").read_text()
    check("8.1 helpers use prompts.helper_append", "prompts.helper_append" in orch)
    tools = (ROOT / "app" / "app_tools.py").read_text()
    check("8.1 vocabulary + screen guidance moved into tool descriptions",
          "not words that could be meant literally" in tools and "check my screen" in tools.lower())
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("8.1 Context tab: two boxes, token count, save, reset, applies-to-new note",
          'data-stab="context"' in ui and 'id="ctx-main"' in ui and 'id="ctx-helper"' in ui and "tokens" in ui
          and "data-ctx-save" in ui and "data-ctx-reset" in ui and "new chats and new helpers" in ui)
    main_py = (ROOT / "app" / "main.py").read_text()
    web = (ROOT / "app" / "web_server.py").read_text()
    check("8.1 context_info API (desktop + phone)", "def context_info" in main_py and '"context_info"' in web)


# ------------------------------------------------------------------ 8.2 no claude.ai connectors

def group_connectors():
    import engine
    import voice_agent as va

    args = SimpleNamespace(cwd="/tmp", model=None, allow=[], tts_dir=str(va.DEFAULT_TTS_DIR), mute_tts=True)
    opts = va.build_options(args, "/tmp/state.json")
    check("8.2 chats: ENABLE_CLAUDEAI_MCP_SERVERS=false (tool search still off)",
          opts.env.get("ENABLE_CLAUDEAI_MCP_SERVERS") == "false" and opts.env.get("ENABLE_TOOL_SEARCH") == "false", opts.env)
    check("8.2 chats keep the user's own servers (not strict) and setting sources",
          "strict_mcp_config = False" in (ROOT / "app" / "engine.py").read_text()
          and opts.setting_sources == ["user", "project", "local"])
    import agent_runner
    d = Path(tempfile.mkdtemp(prefix="r8-runner-", dir=DATA))
    (d / "spec.json").write_text(json.dumps({"token": "t", "cwd": "/tmp", "id": "a1"}))
    r = agent_runner.Runner.__new__(agent_runner.Runner)
    r.spec, r.state = json.loads((d / "spec.json").read_text()), {"session_id": None}
    o = r.options()
    check("8.2 helpers: ENABLE_CLAUDEAI_MCP_SERVERS=false", o.env.get("ENABLE_CLAUDEAI_MCP_SERVERS") == "false", o.env)
    check("8.2 is_connector", engine.is_connector({"name": "claude.ai Gmail", "scope": "claudeai"})
          and engine.is_connector({"name": "x", "scope": "claude.ai"}) and not engine.is_connector({"name": "kokoro-tts", "scope": "user"}))
    events = []
    fake = SimpleNamespace(emit=events.append, tools_overview=lambda: {}, mcp_status=[])
    engine.Engine._store_mcp(fake, {"mcpServers": [
        {"name": "mine", "scope": "user", "status": "connected", "tools": []},
        {"name": "claude.ai Claude Docs", "scope": "claudeai", "status": "connected", "tools": []}]})
    names = [x["name"] for x in fake.mcp_status]
    check("8.2 Tools tab: connectors never listed, user's own servers are", "mine" in names and "app" in names
          and not any(n.startswith("claude.ai") for n in names), names)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("8.2 Tools tab note", "connectors_note" in ui and "claude.ai connectors are off in CVA"
          in (ROOT / "app" / "engine.py").read_text())


# ------------------------------------------------------------------ 8.3 archive (UI wiring; behaviour is in detached_test.py)

def group_archive():
    js = (ROOT / "app" / "ui" / "agents.js").read_text()
    check("8.3 Agents tab: Archive, Unarchive, Delete (confirm), Archive all finished, Archived filter",
          all(w in js for w in ("archive_agent", "delete_agent", "archive_finished_agents", "confirm(",
                                "Archive all finished", "Archived (", "agentsShown")))
    main_py = (ROOT / "app" / "main.py").read_text()
    check("8.3 API", all(f"def {n}" in main_py for n in ("archive_agent", "archive_finished_agents", "delete_agent")))
    import orchestrator
    import usage
    check("8.3 resume ~3 minutes after the reset, max 3 crash retries, no turn cap",
          usage.RESUME_DELAY == 180 and orchestrator.MAX_RETRIES == 3
          and "max_turns" not in (ROOT / "app" / "agent_runner.py").read_text())
    hub = orchestrator.AgentHub(SimpleNamespace(settings={"auto_resume_after_limit": True}, agents_dir=DATA / "ag"))
    on = hub.limit_activity({"reset": time.time() + 3600})
    hub.engine.settings["auto_resume_after_limit"] = False
    off = hub.limit_activity({"reset": time.time() + 3600})
    check("8.3 status 'waiting for limit reset, resumes ~HH:MM' (or 'then asks you' with auto resume off)",
          on.startswith("waiting for limit reset, resumes ~") and "then asks you" in off, (on, off))


def group_live_connectors():
    """Not run by default: starts the bundled CLI twice (no prompt, no usage) and compares MCP status."""
    async def run(env):
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
        c = ClaudeSDKClient(options=ClaudeAgentOptions(cwd=tempfile.gettempdir(), setting_sources=["user", "project", "local"],
                                                       strict_mcp_config=False, env=env,
                                                       extra_args={"no-session-persistence": None}))
        await c.connect()
        await asyncio.sleep(4)
        st = await c.get_mcp_status()
        await c.disconnect()
        return [(x.get("name"), x.get("scope")) for x in st.get("mcpServers") or []]
    import voice_agent as va
    off = asyncio.run(run(dict(va.CLAUDE_ENV)))
    check("8.2 live: no claudeai-scope servers with CVA's env", not any(s == "claudeai" for _, s in off), off)


GROUPS = {"context": group_context, "connectors": group_connectors, "archive": group_archive}
LIVE = {"live_connectors": group_live_connectors}


def main():
    want = sys.argv[1:] or list(GROUPS)
    for g in want:
        try:
            {**GROUPS, **LIVE}[g]()
        except Exception as e:
            traceback.print_exc()
            check(f"group {g} crashed", False, e)
    bad = [r for r in RESULTS if not r[1]]
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
