#!/bin/bash
# One-time setup (safe to re-run; fast when everything is already there):
#   1. find Python 3.12 and create ./.venv
#   2. pip install -r requirements.txt (+ the spaCy English model Kokoro's phonemizer needs)
#   3. pre-download the models: Kokoro TTS, Parakeet STT, Silero VAD
#   4. create the orchestrator workspace (~/Desktop/Orchestrator) from workspace-template/ if missing
#
# Options:
#   --workspace DIR   create the workspace at DIR instead of ~/Desktop/Orchestrator
#   --no-workspace    don't create a workspace
#   --no-models       skip the model downloads
#   --force-pip       run pip install even if requirements.txt hasn't changed
# Nothing here plays audio or opens the microphone.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"
VENV="$HERE/.venv"
PY="$VENV/bin/python"
WORKSPACE="$HOME/Desktop/Orchestrator"
WORKSPACE_SET=0
DO_WORKSPACE=1
DO_MODELS=1
FORCE_PIP=0
SPACY_MODEL_URL="https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"

while [ $# -gt 0 ]; do
  case "$1" in
    --workspace) WORKSPACE="${2:?--workspace needs a folder}"; WORKSPACE_SET=1; shift 2 ;;
    --workspace=*) WORKSPACE="${1#*=}"; WORKSPACE_SET=1; shift ;;
    --no-workspace) DO_WORKSPACE=0; shift ;;
    --no-models) DO_MODELS=0; shift ;;
    --force-pip) FORCE_PIP=1; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)"; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$*"; }

# ---- 1. Python 3.12 + venv ---------------------------------------------------------------------
find_python() {
  local c
  if command -v python3.12 >/dev/null 2>&1; then command -v python3.12; return 0; fi
  for c in "$HOME"/.local/share/uv/python/cpython-3.12*/bin/python3.12; do
    [ -x "$c" ] && { echo "$c"; return 0; }
  done
  if command -v uv >/dev/null 2>&1; then
    c="$(uv python find 3.12 2>/dev/null || true)"
    [ -n "$c" ] && [ -x "$c" ] && { echo "$c"; return 0; }
  fi
  for c in /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
           /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12; do
    [ -x "$c" ] && { echo "$c"; return 0; }
  done
  return 1
}

if [ -x "$PY" ] && "$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)' 2>/dev/null; then
  step "Using existing .venv ($("$PY" --version))"
else
  if [ -e "$VENV" ]; then
    echo "Existing .venv is not Python 3.12 or is broken. Remove it (rm -rf .venv) and re-run."
    exit 1
  fi
  if ! BASE_PY="$(find_python)"; then
    cat <<'EOF'
Python 3.12 was not found. Install it with one of these, then re-run ./setup.sh:
  uv:        curl -LsSf https://astral.sh/uv/install.sh | sh && uv python install 3.12
  Homebrew:  brew install python@3.12
  python.org installer: https://www.python.org/downloads/macos/
EOF
    exit 1
  fi
  step "Creating .venv with $BASE_PY"
  "$BASE_PY" -m venv "$VENV"
fi

# ---- 2. Packages -------------------------------------------------------------------------------
STAMP="$VENV/.requirements.sha256"
REQ_HASH="$(cat requirements.txt requirements-nodeps.txt | shasum -a 256 | cut -d' ' -f1)"
if [ "$FORCE_PIP" = 1 ] || [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$REQ_HASH" ]; then
  step "Installing requirements (first run takes a few minutes)"
  "$PY" -m pip install --upgrade pip -q || true
  "$PY" -m pip install --no-deps -r requirements.txt           # 9.2: the complete pinned list (no torch, ...)
  "$PY" -m pip install --no-deps -r requirements-nodeps.txt    # RNNoise library, Silero VAD weights
  echo "$REQ_HASH" > "$STAMP"
else
  step "Requirements already installed (requirements.txt unchanged)"
fi

if "$PY" -c 'import en_core_web_sm' 2>/dev/null; then
  echo "spaCy model en_core_web_sm: present"
else
  step "Installing spaCy model en_core_web_sm 3.8.0 (used by Kokoro's phonemizer)"
  if ! "$PY" -m pip install "$SPACY_MODEL_URL"; then
    echo "WARNING: could not install en_core_web_sm (no network?). Kokoro will try to download it on"
    echo "first use. Re-run ./setup.sh when online."
  fi
fi

# The kokoro-tts MCP server is started with <tts dir>/.venv/bin/python. Share the repo's venv.
if [ ! -e "$HERE/tts/.venv" ] && [ ! -L "$HERE/tts/.venv" ]; then
  ln -s ../.venv "$HERE/tts/.venv"
  echo "Linked tts/.venv -> ../.venv"
fi

# ---- 3. Models ---------------------------------------------------------------------------------
if [ "$DO_MODELS" = 1 ]; then
  step "Checking models (downloads only what is missing from the Hugging Face cache)"
  "$PY" - <<'EOF'
import os
os.environ.pop("HF_HUB_OFFLINE", None)
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
from huggingface_hub import snapshot_download

for repo in ("mlx-community/Kokoro-82M-bf16", "mlx-community/parakeet-tdt-0.6b-v2"):
    try:
        path = snapshot_download(repo, local_files_only=True)
        print(f"  {repo}: cached")
    except Exception:
        print(f"  {repo}: downloading...", flush=True)
        path = snapshot_download(repo)
        print(f"  {repo}: done")

from silero_vad import load_silero_vad  # model file ships inside the package
load_silero_vad()
print("  Silero VAD: ok (bundled with silero_vad)")
EOF
else
  step "Skipping models (--no-models)"
fi

# ---- 4. Orchestrator workspace -----------------------------------------------------------------
if [ "$DO_WORKSPACE" = 1 ]; then
  step "Orchestrator workspace"
  # installs from before round 2 used ~/claude-orchestrator: keep using it, never move it
  if [ "$WORKSPACE_SET" = 0 ] && [ ! -e "$WORKSPACE" ] && [ -d "$HOME/claude-orchestrator" ]; then
    WORKSPACE="$HOME/claude-orchestrator"
    echo "Keeping your existing workspace ~/claude-orchestrator (the new default is ~/Desktop/Orchestrator)."
  fi
  "$PY" "$HERE/app/workspace.py" "$WORKSPACE"
fi

step "Setup complete"
echo "Run the app:  .venv/bin/python app/main.py      Build the .app:  ./build_app.sh"
echo "CLI test:     .venv/bin/python voice_agent.py --text --mute-tts"
