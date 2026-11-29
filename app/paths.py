"""The app's identity and where everything lives, for both builds (round 3 P1; renamed in round 4, 4.10).

The app is **CVA** (Claude Code Voice Agent). Two builds share this code:
- **CVA Dev**: runs from the source folder with its .venv (`build_app.sh` makes `dist/CVA Dev.app`, or
  `.venv/bin/python app/main.py`). Bundle id local.cva-dev, data in ~/Library/Application Support/CVA Dev,
  log ~/Library/Logs/CVA Dev.log.
- **CVA** (release, `build_release.sh`): a self-contained `CVA.app`. The code lives in
  `CVA.app/Contents/Resources/` (app/, tts/, workspace-template/, voice_agent.py, python/). Bundle id
  local.cva, data in ~/Library/Application Support/CVA, log ~/Library/Logs/CVA.log.

Before round 4 they were "Voice Agent Dev" and "Voice Agent". On the first launch of the renamed build,
migrate_legacy_data() COPIES the old data dir to the new one if only the old one exists (never moves or
deletes it), so settings, chats, vocabulary and recordings carry across.

Release mode = the code runs from inside a `.app/Contents/Resources` folder (VOICE_AGENT_DEV=1 forces
dev). VOICE_AGENT_RELEASE=1 forces release identity from source, for tests. VOICE_AGENT_DATA_DIR
overrides the data dir (and turns the migration off). Nothing here depends on where the repo or the
.app is: every path is relative to this file.
"""

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent          # app/
ROOT = APP_DIR.parent                              # the repo, or CVA.app/Contents/Resources

IN_BUNDLE = (ROOT.name == "Resources" and ROOT.parent.name == "Contents"
             and ROOT.parent.parent.suffix == ".app")
BUNDLE_PATH = ROOT.parent.parent if IN_BUNDLE else None   # .../CVA.app

if os.environ.get("VOICE_AGENT_DEV") == "1":
    RELEASE = False
elif os.environ.get("VOICE_AGENT_RELEASE") == "1":
    RELEASE = True
else:
    RELEASE = IN_BUNDLE

APP_NAME = "CVA" if RELEASE else "CVA Dev"
FULL_NAME = "Claude Code Voice Agent"
WINDOW_TITLE = f"{APP_NAME} – {FULL_NAME}"
BUNDLE_ID = "local.cva" if RELEASE else "local.cva-dev"
LEGACY_NAME = "Voice Agent" if RELEASE else "Voice Agent Dev"      # before round 4 (4.10)
DEV_VERSION = "0.4"     # CFBundleShortVersionString in build_app.sh
GITHUB_REPO = "https://github.com/dakshgarg114/claude-code-voice-agent"


def _release_version() -> str:
    """build_release.sh writes Resources/VERSION (same as CFBundleShortVersionString)."""
    try:
        return (ROOT / "VERSION").read_text().strip() or "1.0.0"
    except OSError:
        return "1.0.0"


APP_VERSION = _release_version() if RELEASE else DEV_VERSION

DATA_DIR_OVERRIDDEN = bool(os.environ.get("VOICE_AGENT_DATA_DIR"))
DATA_DIR = Path(os.environ.get("VOICE_AGENT_DATA_DIR")
                or Path.home() / "Library" / "Application Support" / APP_NAME)
LEGACY_DATA_DIR = Path.home() / "Library" / "Application Support" / LEGACY_NAME
LOG_FILE = Path.home() / "Library" / "Logs" / f"{APP_NAME}.log"

CACHE_DIR = Path.home() / "Library" / "Caches" / APP_NAME
if IN_BUNDLE:
    # Never write into the (signed) bundle: Python bytecode and numba's JIT cache (librosa) go to
    # ~/Library/Caches/CVA. Set here, the first app module imported, and inherited by children.
    os.environ.setdefault("NUMBA_CACHE_DIR", str(CACHE_DIR / "numba"))
    os.environ.setdefault("PYTHONPYCACHEPREFIX", str(CACHE_DIR / "pycache"))
    if not sys.pycache_prefix:
        sys.pycache_prefix = os.environ["PYTHONPYCACHEPREFIX"]
    # The bundled Python's OpenSSL doesn't know the Mac's certificate store: point anything that uses
    # the ssl module directly at certifi's bundle (httpx/requests use certifi already).
    try:
        import certifi
        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    except ImportError:
        pass

UI_DIR = APP_DIR / "ui"
ICON_PNG = APP_DIR / "icon.png"
TTS_DIR = ROOT / "tts"
TTS_SERVER = TTS_DIR / "server.py"
TEMPLATE_DIR = ROOT / "workspace-template"


def python_exe() -> str:
    """The Python that runs helper processes (kokoro-tts server, model downloads): the one running
    this app. In the release build that is the bundled Contents/Resources/python."""
    return sys.executable


def claude_cli() -> str | None:
    """The Claude Code CLI that claude-agent-sdk bundles (what every session runs), or None."""
    try:
        import claude_agent_sdk
        p = Path(claude_agent_sdk.__file__).resolve().parent / "_bundled" / "claude"
        return str(p) if p.exists() else None
    except Exception:
        return None


def migrate_legacy_data(new_dir: Path | None = None, old_dir: Path | None = None) -> str:
    """4.10: first launch after the rename. If the new data dir doesn't exist and the old one does, COPY
    the old one over (into a temp folder next to it, then renamed, so a half copy never counts). The old
    folder is never moved, changed or deleted. Returns "copied", "skipped: <why>" or "failed: <error>".
    Without arguments it uses this build's dirs, and does nothing when VOICE_AGENT_DATA_DIR is set."""
    import shutil

    if new_dir is None and old_dir is None and DATA_DIR_OVERRIDDEN:
        return "skipped: VOICE_AGENT_DATA_DIR is set"
    new_dir = Path(new_dir or DATA_DIR)
    old_dir = Path(old_dir or LEGACY_DATA_DIR)
    if new_dir.exists():
        return "skipped: the new data dir exists"
    if not old_dir.is_dir():
        return "skipped: no old data dir"
    tmp = new_dir.with_name(new_dir.name + ".migrating")
    try:
        if tmp.exists():
            shutil.rmtree(tmp)
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(old_dir, tmp, symlinks=True)
        tmp.rename(new_dir)
        return "copied"
    except Exception as e:
        shutil.rmtree(tmp, ignore_errors=True)
        return f"failed: {e}"
