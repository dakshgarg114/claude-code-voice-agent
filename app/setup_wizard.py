"""R6: backend of the first-run setup wizard (UI in app/ui/wizard.js, Api methods in app/main.py).

- workspace: app/workspace.init_workspace() fills a chosen folder from the template, never overwriting
- models: which speech models are in the Hugging Face cache, and downloading the missing ones in a
  subprocess (the app itself runs with HF_HUB_OFFLINE=1), with progress from the cache's blob sizes
- microphone permission status (a query only, it never asks) and opening its System Settings pane
- Claude Code sign-in (round 3): `claude auth status` with the CLI that claude-agent-sdk bundles, and a
  "Sign in" button that opens Terminal running that CLI's `auth login` (a browser sign-in)
- voice test: the next utterance is shown in the wizard instead of being sent to Claude, then the
  app's own voice says a short reply
- the settings migration rule for installs from before the wizard existed

Everything that touches the network, the mic, the speakers or the screen is injectable, so tests stub it.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import paths
import workspace

MODELS = [
    # approx_bytes: fallback when the Hub can't be asked (measured from the cache, Nov 2026)
    {"id": "stt", "name": "Parakeet speech recognition", "repo": "mlx-community/parakeet-tdt-0.6b-v2",
     "approx_bytes": 2_471_600_000},
    {"id": "tts", "name": "Kokoro voice", "repo": "mlx-community/Kokoro-82M-bf16",
     "approx_bytes": 389_400_000},
]

MIC_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
# 9.4: the permissions step: one System Settings pane per permission
PANES = {
    "mic": MIC_PANE,
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
}
VAD_ROW = {"id": "vad", "name": "Silero voice detection", "repo": "included in the app", "bundled": True}
TEST_VOICE = "Hi, I'm CVA. This is how I sound. If you can hear me, the voice works."
RECOMMENDED = {"mute": False, "auto_listen": True, "barge_in": False, "full_access": False,
               "record_voice": False, "smart_turn": False, "auto_approve_helpers": False}
# settings keys wizard_finish may change (plus setup_completed, which it always sets)
FINISH_KEYS = set(RECOMMENDED)


# ---------------------------------------------------------------- migration

def setup_done_by_migration(saved) -> bool:
    """Settings loaded from a file that predates the wizard: count setup as done if a workspace is
    already configured (its `cwd` is an existing folder). A missing or unreadable file (a fresh
    install) means the wizard runs. Only decides; the caller never writes the file for this."""
    if not isinstance(saved, dict) or "setup_completed" in saved:
        return False
    cwd = saved.get("cwd")
    return isinstance(cwd, str) and bool(cwd) and Path(cwd).expanduser().is_dir()


# ---------------------------------------------------------------- models

def hf_cache_dir() -> Path:
    from huggingface_hub import constants
    return Path(constants.HF_HUB_CACHE)


def repo_cache_dir(repo: str, cache_dir=None) -> Path:
    return Path(cache_dir or hf_cache_dir()) / ("models--" + repo.replace("/", "--"))


def cached_bytes(repo: str, cache_dir=None) -> int:
    """Bytes of this repo in the cache so far, partial downloads (*.incomplete) included."""
    total = 0
    blobs = repo_cache_dir(repo, cache_dir) / "blobs"
    try:
        for f in blobs.iterdir():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


def is_cached(repo: str, cache_dir=None) -> bool:
    """True if a complete snapshot of `repo` is in the HF cache (no network)."""
    try:
        from huggingface_hub import snapshot_download
        path = Path(snapshot_download(repo, local_files_only=True, cache_dir=cache_dir))
    except Exception:
        return False
    if not path.is_dir() or not any(path.iterdir()):
        return False
    return not any((repo_cache_dir(repo, cache_dir) / "blobs").glob("*.incomplete"))


_DOWNLOAD_SCRIPT = r"""
import json, sys
repo = sys.argv[1]
from huggingface_hub import HfApi, snapshot_download
try:
    info = HfApi().model_info(repo, files_metadata=True)
    total = sum((s.size or 0) for s in (info.siblings or []))
    print(json.dumps({"total": total or None}), flush=True)
except Exception as e:
    print(json.dumps({"total": None, "warning": str(e)[:200]}), flush=True)
path = snapshot_download(repo)
print(json.dumps({"done": path}), flush=True)
"""


def subprocess_downloader(repo: str, on_progress, cache_dir=None, poll_s: float = 0.5, cancel=None):
    """Download `repo` into the HF cache in a child python with a clean env (no HF_HUB_OFFLINE).
    Calls on_progress(bytes_done, bytes_total_or_None) while it runs; raises on failure.
    10.3: cancel (a threading.Event) stops the child and raises RuntimeError("cancelled")."""
    env = {k: v for k, v in os.environ.items() if k not in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")}
    env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    if cache_dir:
        env["HF_HUB_CACHE"] = str(cache_dir)
    # -I ignores PYTHONPYCACHEPREFIX: pass the prefix explicitly so the release app's bundled Python
    # never writes __pycache__ into the (signed) bundle
    pre = ["-X", f"pycache_prefix={sys.pycache_prefix}"] if getattr(sys, "pycache_prefix", None) else []
    proc = subprocess.Popen([paths.python_exe(), "-I", *pre, "-c", _DOWNLOAD_SCRIPT, repo], env=env,
                            cwd=tempfile.gettempdir(), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    total = [None]
    err_tail: list[str] = []

    def read_out():
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("total"):
                total[0] = int(msg["total"])

    def read_err():
        for line in proc.stderr:
            err_tail.append(line.rstrip())
            del err_tail[:-20]

    threading.Thread(target=read_out, daemon=True).start()
    threading.Thread(target=read_err, daemon=True).start()
    while proc.poll() is None:
        if cancel is not None and cancel.is_set():
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise RuntimeError("cancelled")
        on_progress(cached_bytes(repo, cache_dir), total[0])
        time.sleep(poll_s)
    on_progress(cached_bytes(repo, cache_dir), total[0])
    if proc.returncode != 0:
        last = next((ln for ln in reversed(err_tail) if ln.strip()), "")
        raise RuntimeError(last or f"download exited with code {proc.returncode}")


class ModelManager:
    """Status of each model (checking / missing / downloading / done / error) and its download."""

    def __init__(self, downloader=None, is_cached=is_cached, on_done=None, models=MODELS):
        self.downloader = downloader or subprocess_downloader
        self.is_cached = is_cached
        self.on_done = on_done            # on_done(model_id) after a successful download
        self.models = [dict(m) for m in models]
        self.lock = threading.Lock()
        self.state = {m["id"]: {"status": "checking", "done": 0, "total": m["approx_bytes"],
                                "error": None, "cached": False} for m in self.models}
        self.threads: dict[str, threading.Thread] = {}
        self._checked = False

    def _model(self, model_id):
        return next((m for m in self.models if m["id"] == model_id), None)

    def refresh(self):
        """Look in the cache again (models that are downloading are left alone)."""
        for m in self.models:
            with self.lock:
                if self.state[m["id"]]["status"] == "downloading":
                    continue
            try:
                ok = bool(self.is_cached(m["repo"]))
            except Exception:
                ok = False
            with self.lock:
                st = self.state[m["id"]]
                if st["status"] == "downloading":
                    continue
                if ok:
                    st.update(status="done", cached=st["cached"] or st["status"] == "checking",
                              done=st["total"], error=None)
                elif st["status"] != "error":
                    st.update(status="missing", done=0)
        self._checked = True

    def status(self) -> list[dict]:
        if not self._checked:
            self.refresh()
        with self.lock:
            return [{**{k: m[k] for k in ("id", "name", "repo")}, **self.state[m["id"]]}
                    for m in self.models]

    def start(self, model_id: str) -> bool:
        m = self._model(model_id)
        if not m:
            return False
        with self.lock:
            st = self.state[model_id]
            if st["status"] in ("downloading", "done"):
                return st["status"] == "downloading"
            st.update(status="downloading", error=None, done=0)
        t = threading.Thread(target=self._run, args=(m,), daemon=True, name=f"download-{model_id}")
        self.threads[model_id] = t
        t.start()
        return True

    def _run(self, m):
        mid = m["id"]

        def progress(done, total=None):
            with self.lock:
                st = self.state[mid]
                if total:
                    st["total"] = int(total)
                st["done"] = min(int(done), st["total"]) if st["total"] else int(done)

        try:
            self.downloader(m["repo"], progress)
            if not self.is_cached(m["repo"]):
                raise RuntimeError("the download finished but the model isn't complete in the cache")
        except Exception as e:
            with self.lock:
                self.state[mid].update(status="error", error=friendly_error(e))
            return
        with self.lock:
            st = self.state[mid]
            st.update(status="done", done=st["total"], error=None)
        if self.on_done:
            try:
                self.on_done(mid)
            except Exception:
                traceback.print_exc()

    def wait(self, model_id: str, timeout: float = 10) -> bool:
        t = self.threads.get(model_id)
        if t:
            t.join(timeout)
        return not (t and t.is_alive())


# ---------------------------------------------------------------- permissions

_MIC_STATUS = {0: "not_determined", 1: "restricted", 2: "denied", 3: "authorized"}


def mic_permission_status() -> str:
    """The app's microphone permission, read with AVCaptureDevice.authorizationStatusForMediaType_
    (a query: it never shows the macOS prompt). "unknown" if AVFoundation can't be loaded."""
    try:
        try:
            from AVFoundation import AVCaptureDevice, AVMediaTypeAudio
        except ImportError:
            import objc
            objc.loadBundle("AVFoundation", {}, scan_classes=False,
                            bundle_path="/System/Library/Frameworks/AVFoundation.framework")
            AVCaptureDevice, AVMediaTypeAudio = objc.lookUpClass("AVCaptureDevice"), "soun"
        return _MIC_STATUS.get(int(AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)),
                               "unknown")
    except Exception:
        return "unknown"


def open_privacy_pane(opener=subprocess.Popen, kind: str = "mic") -> str:
    pane = PANES.get(kind, MIC_PANE)
    opener(["open", pane])
    return pane


_QUARTZ = None


def permissions_status(mic_status=None) -> dict:
    """9.4: read-only checks (none of them shows a macOS prompt): the microphone ("authorized", "denied",
    "not_determined", ...), Accessibility and Screen Recording (True / False / None = couldn't tell)."""
    global _QUARTZ
    out = {"mic": (mic_status or mic_permission_status)(), "accessibility": None, "screen": None}
    try:
        if _QUARTZ is None:
            import screen
            _QUARTZ = screen.QuartzBackend()
        p = _QUARTZ.permissions()
        out["accessibility"], out["screen"] = p.get("accessibility"), p.get("screen_recording")
    except Exception:
        pass
    return out


def vad_row() -> dict:
    """9.4: the voice-activity model ships inside the app (silero_vad's weights, app/vad_np.py)."""
    row = dict(VAD_ROW, status="done", cached=True, done=0, total=0, error=None)
    try:
        import vad_np
        p = vad_np.weights_path()
        row["total"] = row["done"] = p.stat().st_size
    except Exception as e:
        row.update(status="error", error=f"The voice detection model is missing from the app ({e}). "
                                         "Reinstalling CVA fixes this.")
    return row


def friendly_error(e: Exception) -> str:
    """9.4: a download error in plain words (the technical detail stays at the end)."""
    msg = str(e) or e.__class__.__name__
    low = msg.lower()
    if any(w in low for w in ("no space", "errno 28", "disk full")):
        return "There isn't enough free disk space. Free up about 3 GB and press Retry."
    if any(w in low for w in ("connection", "resolve", "timed out", "timeout", "network", "unreachable",
                              "getaddrinfo", "ssl", "offline", "max retries", "temporary failure")):
        return f"Couldn't reach Hugging Face, where the models are downloaded from. Check your internet connection and press Retry. ({msg[:160]})"
    return f"The download didn't finish. Press Retry. ({msg[:200]})"


# ---------------------------------------------------------------- Claude Code sign-in

def claude_auth_status(cli: str | None = None, runner=subprocess.run) -> dict:
    """Is the bundled Claude Code CLI signed in? Runs `claude auth status --json` (read-only, ~0.3 s).
    {"logged_in": True/False/None, "method": ..., "plan": ..., "error": ...}; None = couldn't tell."""
    cli = cli or paths.claude_cli()
    if not cli:
        return {"logged_in": None, "error": "The Claude Code CLI wasn't found."}
    try:
        r = runner([cli, "auth", "status", "--json"], capture_output=True, text=True, timeout=30,
                   cwd=tempfile.gettempdir())
    except (OSError, subprocess.SubprocessError) as e:
        return {"logged_in": None, "error": str(e)[:200]}
    try:
        d = json.loads(r.stdout or "{}")
    except ValueError:
        d = {}
    if "loggedIn" in d:
        return {"logged_in": bool(d["loggedIn"]), "method": d.get("authMethod"),
                "plan": d.get("subscriptionType"), "error": None}
    if r.returncode != 0 and "not logged in" in ((r.stdout or "") + (r.stderr or "")).lower():
        return {"logged_in": False, "error": None}
    return {"logged_in": None, "error": ((r.stderr or r.stdout or "").strip()[:200] or None)}


def claude_login_script(cli: str) -> str:
    import shlex
    return f"""#!/bin/bash
# Written by {paths.APP_NAME}: signs the bundled Claude Code in (opens your browser).
clear
echo "Signing in to Claude Code for {paths.APP_NAME}."
echo "Your browser opens. Sign in with your Claude account, then come back here."
echo
{shlex.quote(cli)} auth login
echo
echo "Done. Close this window and click 'Check again' in {paths.APP_NAME}."
"""


def open_claude_login(cli: str | None = None, opener=subprocess.Popen, script_dir=None) -> dict:
    """Open Terminal with the bundled CLI's `auth login` (it needs a terminal for its prompts)."""
    cli = cli or paths.claude_cli()
    if not cli:
        return {"ok": False, "error": "The Claude Code CLI wasn't found."}
    d = Path(script_dir or paths.DATA_DIR)
    d.mkdir(parents=True, exist_ok=True)
    script = d / "claude-sign-in.command"
    script.write_text(claude_login_script(cli))
    script.chmod(0o755)
    opener(["open", "-a", "Terminal", str(script)])
    return {"ok": True, "script": str(script)}


# ---------------------------------------------------------------- voice test

class VoiceTest:
    """'Speak a sentence': the next utterance goes to the wizard (engine.utterance_hook), not Claude.
    `open_mic`, `close_mic` and `speak` default to the engine's; tests pass stubs and call feed()."""

    def __init__(self, engine, open_mic=None, close_mic=None, speak=None):
        self.engine = engine
        self.open_mic = open_mic or (lambda: engine.set_listening(True))
        self.close_mic = close_mic or (lambda: engine.set_listening(False))
        self.speak = speak or self._engine_speak
        self.state, self.transcript, self.reply, self.error = "idle", "", "", None
        self._was_listening = False

    def _engine_speak(self, text):
        self.engine._call(self.engine.voice.speak(text, interrupt=True))

    def start(self) -> dict:
        e = self.engine
        if not getattr(e, "models_ready", False):
            self.state, self.error = "error", ("Speech recognition isn't loaded yet. Download the models "
                                               "first, or skip this step.")
            return self.status()
        self.state, self.transcript, self.reply, self.error = "listening", "", "", None
        self._was_listening = bool(e.listening)
        e.utterance_hook = self.feed
        try:
            ok = self.open_mic()
        except Exception as ex:
            ok, self.error = False, str(ex)
        if ok is False:
            e.utterance_hook = None
            self.state = "error"
            self.error = self.error or "The microphone didn't turn on. Check the permission step."
        return self.status()

    def cancel(self) -> dict:
        if self.engine.utterance_hook == self.feed:
            self.engine.utterance_hook = None
        if self.state == "listening":
            self.state = "idle"
            if not self._was_listening:
                self.close_mic()
        return self.status()

    def feed(self, text: str):
        """The transcript of the utterance (from the engine's VAD thread, or a test)."""
        if self.engine.utterance_hook == self.feed:
            self.engine.utterance_hook = None
        if self.state != "listening":
            return
        self.transcript = (text or "").strip()
        self.state = "heard"
        if not self._was_listening:
            try:
                self.close_mic()
            except Exception:
                traceback.print_exc()
        self.reply = (f"I heard: {self.transcript}. Your voice is working." if self.transcript
                      else "Sorry, I didn't catch that. Try again a little louder.")
        try:
            self.speak(self.reply)
        except Exception:
            traceback.print_exc()

    def status(self) -> dict:
        return {"state": self.state, "transcript": self.transcript, "reply": self.reply,
                "error": self.error}


# ---------------------------------------------------------------- the wizard

class SetupWizard:
    """What the Api's wizard_* methods call. One per app window, made on first use."""

    def __init__(self, engine, downloader=None, is_cached=is_cached, mic_status=mic_permission_status,
                 opener=subprocess.Popen, open_mic=None, close_mic=None, speak=None,
                 claude_status=claude_auth_status, perm_status=None):
        self.engine = engine
        self.perm_status = perm_status
        self.claude_status = claude_status
        self._claude = None          # cached claude_auth_status() result
        self.models = ModelManager(downloader=downloader, is_cached=is_cached, on_done=self._model_done)
        self.mic_status = mic_status
        self.opener = opener
        self.voice = VoiceTest(engine, open_mic=open_mic, close_mic=close_mic, speak=speak)

    def _model_done(self, model_id):
        reload = getattr(self.engine, "reload_models", None)
        if reload:
            reload(tts=(model_id == "tts"))

    def state(self, refresh: bool = False) -> dict:
        if refresh:
            self.models.refresh()
        if refresh or self._claude is None:
            try:
                self._claude = self.claude_status()
            except Exception as e:
                self._claude = {"logged_in": None, "error": str(e)[:200]}
        s = self.engine.settings
        perms = self.perm_status() if self.perm_status else permissions_status(self.mic_status)
        return {
            "setup_completed": bool(s.get("setup_completed")),
            "default_workspace": str(workspace.DEFAULT_WORKSPACE),
            "cwd": s.get("cwd"),
            "models": self.models.status() + [vad_row()],
            "models_ready": bool(getattr(self.engine, "models_ready", False)),
            "mic": perms["mic"],
            "permissions": perms,
            "mode": s.get("mode") or "voice",
            "claude": dict(self._claude),
            "app_name": paths.APP_NAME,
            "voice": self.voice.status(),
            "recommended": dict(RECOMMENDED),
        }

    def init_workspace(self, path, mode: str | None = None) -> dict:
        path = str(path or "").strip()
        if not path:
            return {"error": "Choose a folder first."}
        p = Path(path).expanduser()
        if not p.is_absolute():
            return {"error": "Use a full path, like ~/Desktop/Orchestrator."}
        old = self.engine.settings.get("cwd")
        # R7: moving away from a folder that has a setup, to one without: ask copy / move / fresh
        offer = bool(old) and Path(old).expanduser().resolve() != p.resolve() and \
            workspace.has_setup(old) and workspace.needs_setup(p)
        if offer and mode is None:
            return {"needs_choice": True, "path": str(p), "from": old, "old_has_setup": True}
        if mode == "cancel":
            return {"cancelled": True}
        try:
            if offer and mode in ("copy", "move"):
                created_folder = not p.exists()
                r = workspace.change_workspace(old, p, mode)
                res = {"path": r["path"], "created_folder": created_folder, "created": r["created"],
                       "kept": r["kept"], "moved": r["moved"], "git": False}
            else:
                res = workspace.init_workspace(p)
        except Exception as e:
            return {"error": f"Couldn't set up that folder: {e}"}
        if self.engine.settings.get("cwd") != res["path"]:
            self.engine.update_settings({"cwd": res["path"]})
        res["settings"] = self.engine.settings
        return res

    def download(self, model_id: str) -> list[dict]:
        self.models.start(str(model_id))
        return self.models.status()

    def open_mic_settings(self) -> str:
        return open_privacy_pane(self.opener)

    def open_pane(self, kind: str) -> str:
        """9.4: "Grant" on the permissions step opens that permission's System Settings pane."""
        return open_privacy_pane(self.opener, kind if kind in PANES else "mic")

    def play_voice(self) -> dict:
        """9.4: "Play test voice": CVA's voice says a short sentence (needs the Kokoro model)."""
        tts = next((m for m in self.models.status() if m["id"] == "tts"), {})
        if tts.get("status") != "done":
            return {"ok": False, "error": "The voice model isn't downloaded yet. Get it on the Models step first."}
        try:
            self.voice.speak(TEST_VOICE)
        except Exception as e:
            return {"ok": False, "error": f"The voice couldn't play: {e}"}
        return {"ok": True, "text": TEST_VOICE}

    def claude_check(self) -> dict:
        self._claude = None
        return self.state()["claude"]

    def claude_login(self) -> dict:
        self._claude = None
        return open_claude_login(opener=self.opener)

    def voice_test(self, on: bool) -> dict:
        return self.voice.start() if on else self.voice.cancel()

    def finish(self, choices: dict | None) -> dict:
        self.voice.cancel()
        changes = {k: bool(v) for k, v in (choices or {}).items() if k in FINISH_KEYS}
        changes["setup_completed"] = True
        e = self.engine
        settings = e.update_settings(changes)
        mode = (choices or {}).get("mode")
        if mode in ("voice", "typing") and mode != settings.get("mode") and hasattr(e, "set_mode"):
            settings = e.set_mode(mode)        # 9.4: the last step picks voice or typing
        # the mic stayed closed while the wizard was open; open it now if the user wants that
        if settings.get("auto_listen") and settings.get("mode") != "typing" and \
                getattr(e, "models_ready", False) and not e.listening:
            e.set_listening(True)
        return settings
