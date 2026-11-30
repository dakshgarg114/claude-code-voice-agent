#!/usr/bin/env python3
"""Runs the round-5 builder unattended and restarts it after usage-limit stops.

  /usr/bin/python3 scripts/supervise_builder.py --plan BUILD_PLAN_5.md --done build/round5.done --hours 14

Starts `claude -p` (Opus, high effort, full permissions) in this repo. When the process exits:
  - if the done file exists, stop;
  - if it stopped on a usage limit ("... limit · resets 7:30pm"), sleep until a few minutes after the
    reset, then resume the same session;
  - otherwise resume after a short pause (at most --max-runs runs in total).
Stops for good at the hard deadline. Run it detached (see start_round5.sh).
Logs: build/round5.log (claude stream-json), build/supervisor.log (this script). PID: build/supervisor.pid.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BUILD = REPO / "build"
CLAUDE = next((REPO / ".venv" / "lib").glob("python3*/site-packages/claude_agent_sdk/_bundled/claude"))

RESET_RE = re.compile(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)", re.I)
LIMIT_RE = re.compile(r"hit your [^.\n]*limit|usage limit|weekly limit|rate.?limit|limit\s*·\s*resets", re.I)

child: subprocess.Popen | None = None


def log(msg: str):
    with open(BUILD / "supervisor.log", "a") as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def run_claude(prompt: str, session: str | None, out_log: Path) -> tuple[str | None, str]:
    """Runs one claude process to completion. Returns (session_id, text of the last result/assistant)."""
    global child
    cmd = [str(CLAUDE), "-p", prompt, "--model", "opus", "--effort", "high",
           "--dangerously-skip-permissions", "--output-format", "stream-json", "--verbose"]
    if session:
        cmd += ["--resume", session]
    start = out_log.stat().st_size if out_log.exists() else 0
    with open(out_log, "ab") as out:
        child = subprocess.Popen(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 start_new_session=True)
        (BUILD / "builder.pid").write_text(str(child.pid))
        log(f"claude started pid={child.pid} resume={session}")
        code = child.wait()
    child = None
    sid, tail = session, ""
    with open(out_log, "rb") as f:
        f.seek(start)
        for raw in f:
            try:
                ev = json.loads(raw)
            except ValueError:
                tail += raw.decode(errors="replace")[-300:]
                continue
            if ev.get("session_id") and ev.get("type") == "system" and ev.get("subtype") == "init":
                sid = ev["session_id"]
            if ev.get("type") == "result":
                tail = str(ev.get("result") or "")
            elif ev.get("type") == "assistant":
                for b in ev.get("message", {}).get("content", []):
                    if b.get("type") == "text" and LIMIT_RE.search(b.get("text", "")):
                        tail = b["text"]
    log(f"claude exited code={code} session={sid} last={tail[:200]!r}")
    return sid, tail


def seconds_until_reset(text: str) -> float | None:
    m = RESET_RE.search(text)
    if not m:
        return None
    hour, minute, ampm = int(m.group(1)) % 12, int(m.group(2) or 0), m.group(3).lower()
    if ampm == "pm":
        hour += 12
    now = dt.datetime.now()
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if at <= now:
        at += dt.timedelta(days=1)
    return (at - now).total_seconds()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", default="BUILD_PLAN_5.md")
    ap.add_argument("--done", default="build/round5.done")
    ap.add_argument("--round", default="5", help="round number used in prompts and log names")
    ap.add_argument("--hours", type=float, default=14)
    ap.add_argument("--max-runs", type=int, default=12)
    ap.add_argument("--session", help="resume this builder session instead of starting a new one")
    ap.add_argument("--wait-pid", type=int, help="first wait for this already-running claude process to exit")
    args = ap.parse_args()

    BUILD.mkdir(exist_ok=True)
    (BUILD / "supervisor.pid").write_text(str(os.getpid()))
    done = REPO / args.done
    deadline = time.time() + args.hours * 3600
    out_log = BUILD / f"round{args.round}.log"

    def stop(*_):
        log("supervisor stopping (signal)")
        if child and child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    end = dt.datetime.fromtimestamp(deadline).strftime("%H:%M")
    first = (f"You are the builder for this repo ({REPO}). Read {args.plan} and follow it exactly, including "
             f"every ground rule. Work through all items in order, committing after each one and keeping the "
             f"Round {args.round} section of PROGRESS.md current. Nobody is watching: don't ask questions, make sensible "
             f"decisions and note them. A supervisor restarts you after usage-limit stops, so commit often. "
             f"Stop starting new items after {end} local time (check with `date`). When everything is done "
             f"or blocked, finish PROGRESS.md and create {args.done}.")
    resume = (f"You were stopped (usage limit or exit) and have been restarted. Continue the round-{args.round} build from "
              f"where you left off: check `git status`, `git log` and the Round {args.round} section of PROGRESS.md, commit "
              f"or finish any half-done work first, then continue {args.plan} in order. Subagents that were "
              f"running were killed, so redo their unfinished work. Stop starting new items after {end}. When "
              f"everything is done or blocked, finish PROGRESS.md and create {args.done}.")

    session, runs = args.session, 0
    log(f"supervisor started; deadline {end}; session={session}; claude={CLAUDE}")
    if args.wait_pid:
        log(f"waiting for running claude pid {args.wait_pid} to exit")
        while True:
            try:
                os.kill(args.wait_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(20)
        log("previous claude exited")
        resume = ("The deadline has been EXTENDED: ignore any earlier instruction to stop at 12:31. " + resume +
                  " If you already marked items as blocked only because of the old deadline, do them now.")
    while time.time() < deadline and runs < args.max_runs and not done.exists():
        runs += 1
        session, tail = run_claude(first if session is None else resume, session, out_log)
        if done.exists():
            break
        wait = seconds_until_reset(tail) if LIMIT_RE.search(tail) else None
        if wait is not None:
            wait += 180                      # a few minutes after the reset
            log(f"usage limit; sleeping {wait / 60:.0f} min until after the reset")
        elif LIMIT_RE.search(tail):
            wait = 1800                      # limit without a parsable time (e.g. weekly): retry every 30 min
            runs -= 1                        # waiting on a limit doesn't use up a run
            log("usage limit without a reset time; retrying in 30 min")
        else:
            wait = 60
        if time.time() + wait >= deadline:
            log("next start would be past the deadline; stopping")
            break
        time.sleep(wait)
    log(f"supervisor finished: runs={runs} done={done.exists()}")


if __name__ == "__main__":
    main()
