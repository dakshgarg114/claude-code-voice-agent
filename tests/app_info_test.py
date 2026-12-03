"""R2: the orchestrator knows its own app.

  .venv/bin/python tests/app_info_test.py          # unit checks + one live haiku question
  .venv/bin/python tests/app_info_test.py --offline

Throwaway data dir, muted TTS, no mic (engine_test sets these up).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
import engine_test  # noqa: E402  (temp data dir + sys.path)

import app_info  # noqa: E402


def unit_checks() -> dict:
    from types import SimpleNamespace

    import engine as eng_mod

    fake = SimpleNamespace(settings={**eng_mod.DEFAULT_SETTINGS, "model": "claude-haiku-5-5"},
                           chat={"cwd": "/tmp/ws-x"})
    block = app_info.about_block(fake)
    repo = str(app_info.REPO_DIR)
    over = SimpleNamespace(settings={**fake.settings, "source_dir": "/tmp/elsewhere"}, chat=fake.chat)
    helper = app_info.helper_block(fake)

    # the helper's options carry the short block
    from orchestrator import Agent, AgentHub
    hub_eng = SimpleNamespace(settings=fake.settings, chat=fake.chat)
    hub = AgentHub(hub_eng)
    a = Agent("a1", "t", "root", 1, "task", "why")
    append = hub._system_append(a)     # 4.3: the detached runner's system prompt (spec.json "append")
    return {
        "block has the source path": repo in block,
        "block has build/run commands": all(x in block for x in ("./setup.sh", "./build_app.sh",
                                                                  ".venv/bin/python app/main.py")),
        "block has data dir, log, settings, custom words": all(x in block for x in (
            str(eng_mod.DATA_DIR), str(app_info.LOG_FILE), str(eng_mod.SETTINGS_FILE), str(eng_mod.CUSTOM_WORDS_FILE))),
        "block has workspace and models": all(x in block for x in (
            "/tmp/ws-x", "claude-haiku-5-5", app_info.STT_MODEL, app_info.TTS_MODEL)),
        "source_dir setting overrides": "/tmp/elsewhere" in app_info.about_block(over) and
                                        repo not in app_info.about_block(over).split("Data dir")[0],
        "helper block is short and has the source": repo in helper and len(helper) < 600,
        "helper options include the helper block": repo in append,
    }


def live_check() -> dict:
    eng, events = engine_test.run([
        "Where is your own app's source code folder? Answer in writing with just the absolute path, "
        "and don't use any tools."])
    texts = " ".join(m["text"] for m in eng.chat["messages"] if m.get("role") == "assistant")
    return {"orchestrator named its source folder": str(app_info.REPO_DIR) in texts}


if __name__ == "__main__":
    results = unit_checks()
    if "--offline" not in sys.argv:
        results.update(live_check())
    failed = 0
    for k, v in results.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
        failed += not v
    print("ALL PASS" if not failed else f"{failed} FAILED", flush=True)
    os._exit(1 if failed else 0)
