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


# ------------------------------------------------------------------ 10.7: Settings > Feedback

FEEDBACK_EMAIL = ""      # the orchestrator fills this in once the user confirms the address; empty hides "Send via email"
FEEDBACK_KINDS = ("Bug", "Idea", "Other")
ISSUE_URL_MAX = 7000     # keep the pre-filled GitHub URL comfortably under browser/GitHub limits


def redact(text: str) -> str:
    """Home folder paths and the user name out of diagnostics."""
    home = str(Path.home())
    user = Path.home().name
    text = (text or "").replace(home, "~")
    if user and len(user) >= 3:
        import re
        text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", "<user>", text)
    return text


def mac_model() -> str:
    try:
        p = subprocess.run(["sysctl", "-n", "hw.model"], capture_output=True, text=True, timeout=3,
                           stdin=subprocess.DEVNULL)
        return p.stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def log_tail(n: int = 50, path=None) -> list[str]:
    p = Path(path or LOG_FILE)
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 64 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return [redact(x)[:400] for x in lines[-n:]]


def diagnostics(log_lines: int = 50, log_path=None) -> dict:
    import platform
    return {"version": f"{APP_VERSION} (build {build_number()})" + ("" if RELEASE else ", from source"),
            "macos": platform.mac_ver()[0] or "?", "model": mac_model(), "arch": platform.machine(),
            "log": log_tail(log_lines, log_path)}


def diagnostics_text(d: dict, log_lines: int | None = None) -> str:
    lines = d.get("log") or []
    if log_lines is not None:
        lines = lines[-log_lines:] if log_lines > 0 else []
    out = [f"- CVA {d.get('version')}", f"- macOS {d.get('macos')}, {d.get('model')} ({d.get('arch')})"]
    if lines:
        out += ["", f"Last {len(lines)} log lines (home paths removed):", "```", *lines, "```"]
    return "\n".join(out)


def feedback_body(kind: str, text: str, diag: dict | None, log_lines: int | None = None) -> str:
    body = (text or "").strip() or "(no text)"
    parts = [body]
    if diag:
        parts += ["", "---", "Diagnostics:", diagnostics_text(diag, log_lines)]
    parts += ["", f"_Sent from CVA's Feedback tab ({kind})._"]
    return "\n".join(parts)


def feedback_title(kind: str, text: str) -> str:
    first = " ".join((text or "").strip().split())[:70] or "Feedback"
    return f"[{kind}] {first}"


def feedback_github_url(kind: str, text: str, diag: dict | None = None) -> str:
    """A pre-filled new-issue URL; log lines are dropped (oldest first) until it's short enough."""
    from urllib.parse import urlencode
    kind = kind if kind in FEEDBACK_KINDS else "Other"
    base = f"{paths.GITHUB_REPO}/issues/new?"
    n = len((diag or {}).get("log") or [])
    while True:
        q = {"title": feedback_title(kind, text), "body": feedback_body(kind, text, diag, n if diag else None)}
        if kind == "Bug":
            q["labels"] = "bug"
        url = base + urlencode(q)
        if len(url) <= ISSUE_URL_MAX or n <= 0:
            break
        n = max(0, n - 5)
    body = q["body"]
    while len(url) > ISSUE_URL_MAX and len(body) > 200:     # very long text: cut it until it fits
        body = body[:len(body) - max(50, (len(url) - ISSUE_URL_MAX) // 3)]
        q["body"] = body + "\n…(cut)"
        url = base + urlencode(q)
    return url


def feedback_mailto(kind: str, text: str, diag: dict | None = None, email: str | None = None) -> str | None:
    from urllib.parse import quote
    email = FEEDBACK_EMAIL if email is None else email
    if not email:
        return None
    kind = kind if kind in FEEDBACK_KINDS else "Other"
    subject = f"CVA feedback: {feedback_title(kind, text)}"
    body = feedback_body(kind, text, diag, 30 if diag else None)
    return f"mailto:{email}?subject={quote(subject)}&body={quote(body)}"
