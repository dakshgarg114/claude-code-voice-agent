"""Round 3, P1: production identity and paths (offline, no mic, no audio).

  .venv/bin/python tests/release_paths_test.py

- dev identity is unchanged (Voice Agent Dev, its data dir and log) when run from source
- VOICE_AGENT_RELEASE=1 gives the release identity (Voice Agent, local.voice-agent, its data dir/log)
- the release About block says it's a release build, names the GitHub repo, and has no repo path
- code paths (tts server, template, UI, icon) resolve next to the code, wherever it is
- a fake .app layout (code copied under X.app/Contents/Resources) is detected as a release bundle
- Claude Code sign-in: status parsing and the Terminal login script (stubbed runner / opener)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT))

PROBE = r"""
import json, sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1] + "/app"); sys.path.insert(0, sys.argv[1])
import paths, app_info, engine
fake = SimpleNamespace(settings={**engine.DEFAULT_SETTINGS, "model": "claude-haiku-5-5"}, chat={"cwd": "/tmp/ws"})
print(json.dumps({
    "name": paths.APP_NAME, "id": paths.BUNDLE_ID, "release": paths.RELEASE, "bundle": paths.IN_BUNDLE,
    "bundle_path": str(paths.BUNDLE_PATH), "version": paths.APP_VERSION,
    "data": str(paths.DATA_DIR), "engine_data": str(engine.DATA_DIR), "log": str(paths.LOG_FILE),
    "tts": str(paths.TTS_SERVER), "tts_exists": paths.TTS_SERVER.exists(),
    "template_exists": paths.TEMPLATE_DIR.is_dir(), "ui_exists": (paths.UI_DIR / "index.html").exists(),
    "icon_exists": paths.ICON_PNG.exists(),
    "about": app_info.about_block(fake), "helper": app_info.helper_block(fake),
}))
"""


def probe(code_root: Path, **env) -> dict:
    e = {k: v for k, v in os.environ.items()
         if k not in ("VOICE_AGENT_DEV", "VOICE_AGENT_RELEASE", "VOICE_AGENT_DATA_DIR")}
    e.update(env)
    e["HF_HUB_OFFLINE"] = "1"
    out = subprocess.run([sys.executable, "-c", PROBE, str(code_root)], env=e, capture_output=True,
                         text=True, cwd=tempfile.gettempdir(), timeout=120)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-2000:])
    return json.loads(out.stdout.strip().splitlines()[-1])


def main() -> int:
    home = Path.home()
    checks = {}

    dev = probe(ROOT)
    checks["dev: name, id, data dir, log unchanged"] = (
        dev["name"] == "Voice Agent Dev" and dev["id"] == "local.research.voice-agent-dev"
        and dev["data"] == str(home / "Library/Application Support/Voice Agent Dev")
        and dev["engine_data"] == dev["data"] and dev["log"] == str(home / "Library/Logs/Voice Agent Dev.log")
        and not dev["release"] and dev["version"] == "0.3")
    checks["dev: About block has the repo path and build_app.sh"] = (
        str(ROOT) in dev["about"] and "./build_app.sh" in dev["about"])
    checks["dev env var forces dev"] = probe(ROOT, VOICE_AGENT_DEV="1", VOICE_AGENT_RELEASE="1")["name"] == "Voice Agent Dev"

    rel = probe(ROOT, VOICE_AGENT_RELEASE="1")
    checks["release: name, id, data dir, log"] = (
        rel["name"] == "Voice Agent" and rel["id"] == "local.voice-agent" and rel["release"]
        and rel["data"] == str(home / "Library/Application Support/Voice Agent")
        and rel["engine_data"] == rel["data"] and rel["log"] == str(home / "Library/Logs/Voice Agent.log"))
    checks["release: About block says release + GitHub, no source path or setup.sh"] = (
        "release build" in rel["about"] and "github.com/dakshgarg114/claude-code-voice-agent" in rel["about"]
        and "Source code: " + str(ROOT) not in rel["about"] and "./setup.sh" not in rel["about"]
        and "release build" in rel["helper"])
    checks["VOICE_AGENT_DATA_DIR overrides"] = probe(ROOT, VOICE_AGENT_RELEASE="1",
                                                    VOICE_AGENT_DATA_DIR="/tmp/va-x")["data"] == "/tmp/va-x"
    checks["code paths resolve next to the code"] = all(dev[k] for k in (
        "tts_exists", "template_exists", "ui_exists", "icon_exists")) and dev["tts"] == str(ROOT / "tts/server.py")

    # a fake bundle: the code copied under Fake Agent.app/Contents/Resources, anywhere on disk
    tmp = Path(tempfile.mkdtemp(prefix="va-fake-bundle-")).resolve()
    try:
        res = tmp / "some folder" / "Fake Agent.app" / "Contents" / "Resources"
        ign = shutil.ignore_patterns("__pycache__", ".venv", "*.pyc")
        for d in ("app", "tts", "workspace-template"):
            shutil.copytree(ROOT / d, res / d, ignore=ign, symlinks=False)
        shutil.copy2(ROOT / "voice_agent.py", res / "voice_agent.py")
        (res / "VERSION").write_text("9.8.7\n")
        b = probe(res)
        checks["fake bundle: detected as release, bundle path, VERSION"] = (
            b["bundle"] and b["release"] and b["name"] == "Voice Agent" and b["version"] == "9.8.7"
            and b["bundle_path"] == str(res.parent.parent))
        checks["fake bundle: paths inside the bundle, About has the bundle path, not the repo"] = (
            b["tts"] == str(res / "tts/server.py") and b["tts_exists"] and b["template_exists"]
            and b["ui_exists"] and str(res.parent.parent) in b["about"] and str(ROOT) not in b["about"])
        checks["fake bundle with VOICE_AGENT_DEV=1 is dev"] = probe(res, VOICE_AGENT_DEV="1")["name"] == "Voice Agent Dev"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # Claude Code sign-in
    import setup_wizard as sw

    class R:
        def __init__(self, rc, out, err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    yes = sw.claude_auth_status("/x/claude", runner=lambda *a, **k: R(0, json.dumps(
        {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro", "email": "a@b"})))
    no = sw.claude_auth_status("/x/claude", runner=lambda *a, **k: R(1, json.dumps({"loggedIn": False})))
    txt = sw.claude_auth_status("/x/claude", runner=lambda *a, **k: R(1, "Not logged in. Run claude auth login"))
    checks["claude status parsing (yes / no / text), no email kept"] = (
        yes["logged_in"] is True and yes["plan"] == "pro" and "email" not in json.dumps(yes)
        and no["logged_in"] is False and txt["logged_in"] is False)
    real = sw.claude_auth_status()
    checks["real bundled CLI answers auth status"] = real["logged_in"] in (True, False)
    sd = Path(tempfile.mkdtemp(prefix="va-login-"))
    try:
        opened = []
        res = sw.open_claude_login("/A B.app/Contents/claude", opener=opened.append, script_dir=sd)
        script = Path(res["script"]).read_text()
        checks["login opens Terminal with a quoted auth login script"] = (
            opened and opened[0][:3] == ["open", "-a", "Terminal"] and os.access(res["script"], os.X_OK)
            and "'/A B.app/Contents/claude' auth login" in script)
    finally:
        shutil.rmtree(sd, ignore_errors=True)

    fails = [k for k, v in checks.items() if not v]
    for k, v in checks.items():
        print(("PASS " if v else "FAIL ") + k)
    print(f"{len(checks) - len(fails)}/{len(checks)} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
