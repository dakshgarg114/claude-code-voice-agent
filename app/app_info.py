"""R2: an "About this app" block for the orchestrator's system prompt (and a short one for helpers),
so the voice agent knows what it is running in: name, version, source code, how to build and run it,
where its data, log, settings and models live, and the current workspace.

Everything is detected at runtime. The source path can be overridden with the `source_dir` setting.
"""

import os
import subprocess
from pathlib import Path

APP_NAME = "Voice Agent Dev"
APP_VERSION = "0.3"           # round 2 of the build plan (CFBundleShortVersionString in build_app.sh)
REPO_DIR = Path(__file__).resolve().parent.parent
LOG_FILE = Path.home() / "Library" / "Logs" / f"{APP_NAME}.log"
STT_MODEL = "mlx-community/parakeet-tdt-0.6b-v2"
TTS_MODEL = "mlx-community/Kokoro-82M-bf16"

_rev_cache: dict = {}


def source_dir(settings: dict | None = None) -> Path:
    override = (settings or {}).get("source_dir")
    if override:
        return Path(str(override)).expanduser()
    return REPO_DIR


def git_rev(path: Path) -> str | None:
    """Short commit hash of the source tree (cached), or None outside git."""
    key = str(path)
    if key not in _rev_cache:
        try:
            out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=path, capture_output=True,
                                 text=True, timeout=5)
            _rev_cache[key] = (out.stdout.strip() or None) if out.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            _rev_cache[key] = None
    return _rev_cache[key]


def hf_cache() -> Path:
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
    return home / "hub"


def _model_dir(repo: str) -> Path:
    return hf_cache() / ("models--" + repo.replace("/", "--"))


def facts(engine) -> dict:
    """The raw facts, also handy for tests and the UI."""
    import engine as eng_mod

    s = engine.settings
    src = source_dir(s)
    rev = git_rev(src)
    return {
        "name": APP_NAME,
        "version": APP_VERSION + (f" (git {rev})" if rev else ""),
        "source_dir": str(src),
        "data_dir": str(eng_mod.DATA_DIR),
        "log_file": str(LOG_FILE),
        "settings_file": str(eng_mod.SETTINGS_FILE),
        "vocabulary_file": str(eng_mod.VOCAB_FILE),
        "chats_dir": str(eng_mod.CHATS_DIR),
        "workspace": str(engine.chat.get("cwd") or s.get("cwd")),
        "claude_model": s.get("model") or "Claude Code's default model",
        "stt_model": STT_MODEL,
        "stt_dir": str(_model_dir(STT_MODEL)),
        "tts_model": TTS_MODEL,
        "tts_dir": str(_model_dir(TTS_MODEL)),
        "tts_server": str(src / "tts" / "server.py"),
    }


def about_block(engine) -> str:
    f = facts(engine)
    return f"""
# About this app
You are running inside {f['name']} {f['version']}, a Mac app (Python + pywebview) that lets the user
talk to you by voice. Speech-to-text, the chat window, popups and helper agents are the app; your
voice is its kokoro-tts MCP server.
- Source code: {f['source_dir']} (app/main.py window + API, app/engine.py session/mic/chats,
  app/orchestrator.py helper agents, app/app_tools.py your mcp__app__ tools, app/ui/ the web UI,
  tts/server.py the voice, workspace-template/ the default workspace, BUILD_PLAN*.md and PROGRESS.md).
- Set up: `./setup.sh` in the source folder (venv, packages, models, workspace). Build the .app:
  `./build_app.sh` (writes dist/{f['name']}.app; the user must quit the running app first). Run from
  source: `.venv/bin/python app/main.py`. Never quit, kill or rebuild the running app yourself: you
  run inside it.
- Data dir: {f['data_dir']} (settings: {f['settings_file']}; vocabulary: {f['vocabulary_file']};
  chats: {f['chats_dir']}). Log file: {f['log_file']}.
- Current workspace folder (your working directory): {f['workspace']}
- Models: Claude: {f['claude_model']}. Speech recognition: {f['stt_model']} (Parakeet, MLX) in
  {f['stt_dir']}. Voice: {f['tts_model']} (Kokoro, MLX) in {f['tts_dir']}. Voice activity: Silero
  VAD (bundled with the silero_vad package).
Use these facts when the user asks about the app itself (where its code or log is, how to rebuild it,
which models it uses). Don't read them out unprompted.
"""


def helper_block(engine) -> str:
    f = facts(engine)
    return (f"# About the app you run in\n"
            f"You were started by {f['name']} {f['version']}, a voice assistant app. Its source code is "
            f"{f['source_dir']}, its data dir {f['data_dir']}, its log {f['log_file']}. The workspace is "
            f"{f['workspace']}. Never quit, kill or rebuild the running app.")
