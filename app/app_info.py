"""R2: an "About this app" block for the orchestrator's system prompt (and a short one for helpers),
so the voice agent knows what it is running in: name, version, source code, how to build and run it,
where its data, log, settings and models live, and the current workspace.

Everything is detected at runtime. The source path can be overridden with the `source_dir` setting.
P3 (round 3): in the release build ("CVA.app") there's no source folder: the block says it's a
release build, gives the bundle path and the GitHub repo as the source.
"""

import os
import subprocess
from pathlib import Path

import paths

APP_NAME = paths.APP_NAME
APP_VERSION = paths.APP_VERSION
REPO_DIR = paths.ROOT          # the repo (dev) or CVA.app/Contents/Resources (release)
LOG_FILE = paths.LOG_FILE
RELEASE = paths.RELEASE
STT_MODEL = "mlx-community/parakeet-tdt-0.6b-v2"
TTS_MODEL = "mlx-community/Kokoro-82M-bf16"

_rev_cache: dict = {}


def source_dir(settings: dict | None = None) -> Path | None:
    """The source folder: the `source_dir` setting, else this repo (dev). None in a release build
    without the setting (the code is inside the .app; the source is on GitHub)."""
    override = (settings or {}).get("source_dir")
    if override:
        return Path(str(override)).expanduser()
    return None if RELEASE else REPO_DIR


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
    rev = git_rev(src) if src else None
    return {
        "name": APP_NAME,
        "full_name": paths.FULL_NAME,
        "version": APP_VERSION + (f" (git {rev})" if rev else ""),
        "release": RELEASE,
        "bundle_path": str(paths.BUNDLE_PATH) if paths.BUNDLE_PATH else None,
        "github_repo": paths.GITHUB_REPO,
        "source_dir": str(src) if src else paths.GITHUB_REPO,
        "data_dir": str(eng_mod.DATA_DIR),
        "log_file": str(LOG_FILE),
        "settings_file": str(eng_mod.SETTINGS_FILE),
        "custom_words_file": str(eng_mod.CUSTOM_WORDS_FILE),
        "chats_dir": str(eng_mod.CHATS_DIR),
        "workspace": str(engine.chat.get("cwd") or s.get("cwd")),
        "claude_model": s.get("model") or "Claude Code's default model",
        "stt_model": _stt(engine),
        "stt_dir": str(_model_dir(_stt(engine))),
        "tts_model": TTS_MODEL,
        "tts_dir": str(_model_dir(TTS_MODEL)),
        "tts_server": str(paths.TTS_SERVER),
    }


def _release_lines(f: dict) -> str:
    where = f["bundle_path"] or str(paths.ROOT)
    local = (f"\n- A local copy of the source is configured: {f['source_dir']}"
             if not f["source_dir"].startswith("https://") else "")
    return f"""- This is the release build: a self-contained app at {where} (its code, a bundled Python,
  the kokoro-tts server and the workspace template are inside the bundle, under Contents/Resources).
  Source code: {f['github_repo']} (GitHub). To change the app, clone that repo; the release is built
  there with `./build_release.sh` (writes dist/CVA.app and dist/CVA.dmg). Never quit,
  kill or modify the running app or its bundle yourself: you run inside it.{local}"""


def _dev_lines(f: dict) -> str:
    return f"""- Source code: {f['source_dir']} (app/main.py window + API, app/engine.py session/mic/chats,
  app/orchestrator.py helper agents, app/app_tools.py your mcp__app__ tools, app/ui/ the web UI,
  tts/server.py the voice, workspace-template/ the default workspace, README.md, CHANGELOG.md and docs/; the build history is in docs/dev-history).
- Set up: `./setup.sh` in the source folder (venv, packages, models, workspace). Build the .app:
  `./build_app.sh` (writes dist/{f['name']}.app; the user must quit the running app first). Run from
  source: `.venv/bin/python app/main.py`. Never quit, kill or rebuild the running app yourself: you
  run inside it."""


def _stt(engine) -> str:
    """10.3: the speech model in use (Settings > Models)."""
    fn = getattr(engine, "stt_repo", None)
    try:
        return fn() if callable(fn) else STT_MODEL
    except Exception:
        return STT_MODEL


def about_block(engine) -> str:
    f = facts(engine)
    build = _release_lines(f) if f["release"] else _dev_lines(f)
    return f"""
# About this app
You are running inside {f['name']} ({f['full_name']}) {f['version']}, a Mac app (Python + pywebview)
that lets the user talk to you by voice. (Before round 4 it was called "Voice Agent".) Speech-to-text, the chat window, popups and helper agents are the app; your
voice is its kokoro-tts MCP server.
{build}
- Helper agents run as detached processes (app/agent_runner.py), so they keep working when the app
  quits; the next launch reattaches to them, and asks before continuing any that were interrupted.
  Reminders and scheduled tasks (mcp__app__schedule_*) run while the app is open.
- Data dir: {f['data_dir']} (settings: {f['settings_file']}; custom words: {f['custom_words_file']};
  chats: {f['chats_dir']}). Log file: {f['log_file']}.
- Current workspace folder (your working directory): {f['workspace']}
- Models: Claude: {f['claude_model']}. Speech recognition: {f['stt_model']} (MLX; Settings > Models) in
  {f['stt_dir']}. Voice: {f['tts_model']} (Kokoro, MLX) in {f['tts_dir']}. Voice activity: Silero
  VAD (bundled with the silero_vad package).
Use these facts when the user asks about the app itself (where its code or log is, how to rebuild it,
which models it uses). Don't read them out unprompted.
"""


def helper_block(engine) -> str:
    f = facts(engine)
    src = (f"a release build at {f['bundle_path'] or paths.ROOT} (source: {f['source_dir']})"
           if f["release"] else f"from source; its source code is {f['source_dir']}")
    return (f"# About the app you run in\n"
            f"You were started by {f['name']} {f['version']}, a voice assistant app running {src}. "
            f"Its data dir {f['data_dir']}, its log {f['log_file']}. The workspace is {f['workspace']}. Never quit, kill or rebuild the running app.")


# ------------------------------------------------------------------ 9.3: Settings > About

ABOUT_ME = ("I'm Daksh Garg, an indie developer building native Mac tools, secure systems and AI agents, with a "
            "focus on security, agent design and developer experience.")
WEBSITE = "https://dakshgarg.dev"
WHY = ("To get developers back into flow. You talk, listen and read at the same time: speak your intent, hear "
       "the answer, read the details on screen. More of your senses work on the problem at once, and your hands "
       "stay free.")
LICENSE = "MIT"


def build_number() -> str:
    """CFBundleVersion of the release app; the commit count in a source checkout; else "dev"."""
    if paths.BUNDLE_PATH:
        try:
            import plistlib
            info = plistlib.loads((paths.BUNDLE_PATH / "Contents" / "Info.plist").read_bytes())
            return str(info.get("CFBundleVersion") or "?")
        except (OSError, ValueError):
            return "?"
    try:
        import subprocess
        p = subprocess.run(["git", "-C", str(REPO_DIR), "rev-list", "--count", "HEAD"], capture_output=True,
                           text=True, timeout=5, stdin=subprocess.DEVNULL)
        return p.stdout.strip() or "dev"
    except (OSError, subprocess.SubprocessError):
        return "dev"


def about_info() -> dict:
    return {"name": APP_NAME, "full_name": paths.FULL_NAME, "version": APP_VERSION, "build": build_number(),
            "release": RELEASE, "license": LICENSE, "about_me": ABOUT_ME, "website": WEBSITE,
            "repo": paths.GITHUB_REPO, "why": WHY, "icon": icon_data_url()}


_ICON_URL = None


def icon_data_url() -> str:
    """10.1: the app icon as a data: URL. The page can't load ../icon.png (WKWebView only reads the ui folder),
    so the About tab and the notch widget get it from here: app/icon.png, else the bundle's AppIcon.icns."""
    global _ICON_URL
    if _ICON_URL is not None:
        return _ICON_URL
    import base64
    data = b""
    try:
        data = paths.ICON_PNG.read_bytes()
    except OSError:
        icns = (paths.BUNDLE_PATH / "Contents" / "Resources" / "AppIcon.icns") if paths.BUNDLE_PATH else None
        if icns and icns.exists():
            try:
                import subprocess, tempfile
                out = Path(tempfile.gettempdir()) / "cva-about-icon.png"
                subprocess.run(["sips", "-s", "format", "png", "-Z", "256", str(icns), "--out", str(out)],
                               capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
                data = out.read_bytes()
            except (OSError, Exception):
                data = b""
    _ICON_URL = ("data:image/png;base64," + base64.b64encode(data).decode()) if data else ""
    return _ICON_URL
