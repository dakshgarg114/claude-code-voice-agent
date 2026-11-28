#!/bin/bash
# Starts the detached builder: a separate Claude Code process that works through BUILD_PLAN.md.
# It runs in its own session, so it survives the voice agent app restarting or crashing.
# Log: build/builder.log (stream-json). PID: build/builder.pid. Stop it: kill "$(cat build/builder.pid)"
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
CLAUDE_BIN="${CLAUDE_BIN:-$(ls /Users/daksh/Desktop/Research/voice-agent/.venv/lib/python3*/site-packages/claude_agent_sdk/_bundled/claude)}"
mkdir -p build
HOURS="${HOURS:-2}"
DEADLINE="$(date -v+${HOURS}H '+%H:%M')"

PROMPT="You are the builder for this repo ($REPO). Read BUILD_PLAN.md and follow it exactly, \
including every ground rule. Work through all items in the given order, committing after each one and \
keeping PROGRESS.md current. Do not stop to ask questions: nobody is watching this session. Make sensible \
decisions, note them in PROGRESS.md, and keep going until every item is done or explicitly blocked. \
TIME LIMIT: you have $HOURS hours. Hard deadline $DEADLINE local time (check with the date command). \
Use subagents in parallel to go faster. Keep the app working after every commit. About 15 minutes before \
the deadline, stop starting new items, make sure everything committed runs, and finish PROGRESS.md \
(including the How to test guide and the spoken summary). The process is killed shortly after the deadline."

if [ -n "${RESUME:-}" ]; then
  PROMPT="You stopped because the usage limit was hit; it has reset. Continue the build from where you \
left off: check git status and PROGRESS.md, finish and commit the half-done work first (item 2 voice \
quality and item 4 output side in tts/server.py, items 12 and 13), then continue with the remaining items \
in BUILD_PLAN.md order. Subagents that were running were killed; redo their work. To avoid hitting the \
usage limit again, run at most 2 subagents at a time and avoid needless re-reading of large files. \
TIME LIMIT: hard deadline $DEADLINE local time (check with the date command). About 15 minutes before it, \
stop starting new items, make sure everything committed runs, and finish PROGRESS.md (How to test guide \
and spoken summary). The process is killed shortly after the deadline."
fi

/usr/bin/python3 - "$CLAUDE_BIN" "$REPO" "$PROMPT" "${RESUME:-}" <<'EOF'
import subprocess, sys
claude, repo, prompt, resume = sys.argv[1:5]
log = open(f"{repo}/build/builder.log", "ab")
extra = ["--resume", resume] if resume else []
p = subprocess.Popen(
    [claude, "-p", prompt, *extra, "--dangerously-skip-permissions", "--output-format", "stream-json", "--verbose"],
    cwd=repo, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
)
open(f"{repo}/build/builder.pid", "w").write(str(p.pid))
print(f"builder started, pid {p.pid}")
EOF

# Watchdog: stop the builder's whole process group 10 minutes after the deadline.
LIMIT=$(( HOURS * 3600 + 600 ))
/usr/bin/python3 -c "import subprocess,sys; subprocess.Popen(['/bin/bash','-c',sys.argv[1]], \
stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)" \
  "sleep $LIMIT; kill -TERM -\$(cat '$REPO/build/builder.pid') 2>/dev/null"
echo "deadline $DEADLINE, hard stop after $(( LIMIT / 60 )) minutes"
