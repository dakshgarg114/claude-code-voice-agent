"""Round 3, P1: the app's identity and where everything lives, for both builds.

Two builds share this code:
- **Voice Agent Dev** (round 1/2): runs from the source folder with its .venv (`build_app.sh`, or
  `.venv/bin/python app/main.py`). Unchanged: data in ~/Library/Application Support/Voice Agent Dev.
- **Voice Agent** (round 3 release, `build_release.sh`): a self-contained .app. The code lives in
  `Voice Agent.app/Contents/Resources/` (app/, tts/, workspace-template/, voice_agent.py, python/).
  Data in ~/Library/Application Support/Voice Agent, log ~/Library/Logs/Voice Agent.log.

Release mode = the code runs from inside a `.app/Contents/Resources` folder (VOICE_AGENT_DEV=1 forces
dev). VOICE_AGENT_RELEASE=1 forces release identity from source, for tests. Nothing here depends on
where the repo or the .app is: every path is relative to this file.
"""

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent          # app/
ROOT = APP_DIR.parent                              # the repo, or Voice Agent.app/Contents/Resources

IN_BUNDLE = (ROOT.name == "Resources" and ROOT.parent.name == "Contents"
             and ROOT.parent.parent.suffix == ".app")
BUNDLE_PATH = ROOT.parent.parent if IN_BUNDLE else None   # .../Voice Agent.app

if os.environ.get("VOICE_AGENT_DEV") == "1":
    RELEASE = False
elif os.environ.get("VOICE_AGENT_RELEASE") == "1":
    RELEASE = True
else:
    RELEASE = IN_BUNDLE

APP_NAME = "Voice Agent" if RELEASE else "Voice Agent Dev"
BUNDLE_ID = "local.voice-agent" if RELEASE else "local.research.voice-agent-dev"
DEV_VERSION = "0.3"     # CFBundleShortVersionString in build_app.sh
GITHUB_REPO = "https://github.com/dakshgarg114/claude-code-voice-agent"


def _release_version() -> str:
    """build_release.sh writes Resources/VERSION (same as CFBundleShortVersionString)."""
    try:
        return (ROOT / "VERSION").read_text().strip() or "1.0.0"
    except OSError:
        return "1.0.0"


APP_VERSION = _release_version() if RELEASE else DEV_VERSION

DATA_DIR = Path(os.environ.get("VOICE_AGENT_DATA_DIR")
                or Path.home() / "Library" / "Application Support" / APP_NAME)
LOG_FILE = Path.home() / "Library" / "Logs" / f"{APP_NAME}.log"

CACHE_DIR = Path.home() / "Library" / "Caches" / APP_NAME
if IN_BUNDLE:
    # Never write into the (signed) bundle: Python bytecode and numba's JIT cache (librosa) go to
    # ~/Library/Caches/Voice Agent. Set here, the first app module imported, and inherited by children.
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
