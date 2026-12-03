"""Round 9 offline checks (no Claude, no mic, no audio, no screen, throwaway data dirs).

  .venv/bin/python tests/round9_test.py              # every group
  .venv/bin/python tests/round9_test.py mcp safeio   # just some groups

The update flow itself (retries, closed stdout) is in tests/update_test.py.
Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import asyncio
import io
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r9-test-"))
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


# ------------------------------------------------------------------ 9.1 updater / logging

def group_mcp():
    import engine

    calls = []

    class Client:
        async def toggle_mcp_server(self, name, on):
            calls.append(name)
            raise RuntimeError(f"Server not found: {name}")

    fake = SimpleNamespace(settings={"disabled_mcp": ["claude.ai Notion", "claude.ai Slack", "claude.ai Gmail",
                                                      "mine", "other"]})

    async def refresh(client):
        pass
    fake.refresh_mcp = refresh
    buf = io.StringIO()
    old, sys.stdout = sys.stdout, buf
    try:
        asyncio.run(engine.Engine._apply_mcp(fake, Client()))
    finally:
        sys.stdout = old
    lines = [ln for ln in buf.getvalue().splitlines() if ln.startswith("mcp:")]
    check("9.1 claude.ai connectors are skipped when turning disabled servers off", calls == ["mine", "other"], calls)
    check("9.1 failures are one log line", len(lines) == 1 and "2 server(s)" in lines[0], lines)


def group_safeio():
    import safeio

    class Broken:
        def write(self, s):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            raise BrokenPipeError(32, "Broken pipe")
    s = safeio.SafeStream(Broken())
    try:
        print("hello", file=s, flush=True)
        safeio.log("x", stream=Broken())
        ok = True
    except Exception as e:
        ok = e
    check("9.1 SafeStream and log() swallow BrokenPipeError", ok is True, ok)
    log = DATA / "logs" / "CVA.log"
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import safeio; time.sleep(0.3); "
            "m = safeio.install(sys.argv[2]); print('after', m, flush=True); "
            "print('err', file=sys.stderr, flush=True)")
    p = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "app"), str(log)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdout.close()
    p.stderr.close()
    rc = p.wait(30)
    text = log.read_text() if log.exists() else ""
    check("9.1 a closed stdout/stderr pipe is redirected to the log at launch", rc == 0 and "after [1, 2]" in text
          and "err" in text, (rc, text))
    p = subprocess.run([sys.executable, "-c", code, str(ROOT / "app"), str(DATA / "logs" / "file.log")],
                       stdout=open(DATA / "out.txt", "w"), stderr=subprocess.STDOUT)
    check("9.1 a regular-file stdout (the launcher's log) is left alone", "after []" in (DATA / "out.txt").read_text())
    main_src = (ROOT / "app" / "main.py").read_text()
    check("9.1 main() installs safe stdio before the first print", main_src.index("safeio.install(")
          < main_src.index('starting: code'))


GROUPS = {"mcp": group_mcp, "safeio": group_safeio}


def main():
    want = sys.argv[1:] or list(GROUPS)
    for g in want:
        try:
            GROUPS[g]()
        except Exception as e:
            traceback.print_exc()
            check(f"group {g} crashed", False, e)
    bad = [r for r in RESULTS if not r[1]]
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
