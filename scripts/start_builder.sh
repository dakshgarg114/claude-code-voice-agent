#!/bin/bash
# Starts the detached builder: a separate Claude Code process that works through BUILD_PLAN.md.
# It runs in its own session, so it survives the voice agent app restarting or crashing.
# Log: build/builder.log (stream-json). PID: build/builder.pid. Stop it: kill "$(cat build/builder.pid)"
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
CLAUDE_BIN="${CLAUDE_BIN:-$(ls /Users/daksh/Desktop/Research/voice-agent/.venv/lib/python3*/site-packages/claude_agent_sdk/_bundled/claude)}"
mkdir -p build

PROMPT="You are the builder for this repo ($REPO). Read BUILD_PLAN.md and follow it exactly, \
including every ground rule. Work through all items in the given order, committing after each one and \
keeping PROGRESS.md current. Do not stop to ask questions: nobody is watching this session. Make sensible \
decisions, note them in PROGRESS.md, and keep going until every item is done or explicitly blocked."

/usr/bin/python3 - "$CLAUDE_BIN" "$REPO" "$PROMPT" <<'EOF'
import subprocess, sys
claude, repo, prompt = sys.argv[1:4]
log = open(f"{repo}/build/builder.log", "ab")
p = subprocess.Popen(
    [claude, "-p", prompt, "--dangerously-skip-permissions", "--output-format", "stream-json", "--verbose"],
    cwd=repo, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
)
open(f"{repo}/build/builder.pid", "w").write(str(p.pid))
print(f"builder started, pid {p.pid}")
EOF
