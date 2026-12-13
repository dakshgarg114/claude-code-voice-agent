"""R6: workspace init, setup-wizard backend (models, voice test, finish) and the settings migration.
No network, no mic, no audio: downloads, the mic and the voice are stubs; data dirs are temp folders.

  .venv/bin/python tests/wizard_test.py        (or: .venv/bin/python -m pytest tests/wizard_test.py)
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import setup_wizard as sw  # noqa: E402
import workspace  # noqa: E402

TEMPLATE_FILES = sorted(str(p.relative_to(workspace.TEMPLATE_DIR)) for p in workspace.TEMPLATE_DIR.rglob("*")
                        if p.is_file() and ".DS_Store" not in p.name)


# ---------------------------------------------------------------- workspace

def test_default_workspace_is_desktop():
    assert workspace.DEFAULT_WORKSPACE == Path.home() / "Desktop" / "Orchestrator"


def test_init_new_folder_copies_template_and_git_inits():
    with tempfile.TemporaryDirectory() as d:
        target = Path(d) / "a" / "Orchestrator"
        res = workspace.init_workspace(target)
        assert res["created_folder"] and res["path"] == str(target)
        for rel in TEMPLATE_FILES:
            assert (target / rel).is_file(), rel
            assert (target / rel).read_bytes() == (workspace.TEMPLATE_DIR / rel).read_bytes()
            assert rel in res["created"]
        assert (target / ".claude" / "agents").is_dir() and (target / ".claude" / "skills").is_dir()
        assert res["kept"] == []
        if res["git"]:
            assert (target / ".git").is_dir()


def test_init_existing_folder_never_overwrites():
    with tempfile.TemporaryDirectory() as d:
        target = Path(d)
        (target / "CLAUDE.md").write_text("my own instructions")
        (target / ".claude" / "agents").mkdir(parents=True)
        (target / ".claude" / "agents" / "coder.md").write_text("my coder")
        (target / "notes.txt").write_text("keep me")
        res = workspace.init_workspace(target)
        assert not res["created_folder"] and not res["git"]
        assert not (target / ".git").exists()              # git init only for new folders
        assert (target / "CLAUDE.md").read_text() == "my own instructions"
        assert (target / ".claude" / "agents" / "coder.md").read_text() == "my coder"
        assert (target / "notes.txt").read_text() == "keep me"
        assert set(res["kept"]) == {"CLAUDE.md", ".claude/agents/coder.md"}
        assert (target / ".claude" / "agents" / "researcher.md").is_file()     # missing ones are added
        assert (target / ".claude" / "skills" / "status-report" / "SKILL.md").is_file()
        assert (target / "README.md").is_file()
        again = workspace.init_workspace(target)           # idempotent
        assert again["created"] == [] and len(again["kept"]) == len(TEMPLATE_FILES)


def test_init_rejects_a_file():
    with tempfile.NamedTemporaryFile() as f:
        try:
            workspace.init_workspace(f.name)
        except NotADirectoryError:
            return
        raise AssertionError("expected NotADirectoryError")


# ---------------------------------------------------------------- migration rule

def test_migration_rule():
    with tempfile.TemporaryDirectory() as d:
        assert sw.setup_done_by_migration(None) is False                  # fresh install
        assert sw.setup_done_by_migration({}) is False
        assert sw.setup_done_by_migration({"cwd": d + "/missing"}) is False
        assert sw.setup_done_by_migration({"cwd": d}) is True             # workspace configured
        assert sw.setup_done_by_migration({"cwd": d, "setup_completed": False}) is False
        assert sw.setup_done_by_migration(["not", "a", "dict"]) is False


ENGINE_PROBE = textwrap.dedent("""
    import json, sys
    sys.path.insert(0, sys.argv[1] + "/app"); sys.path.insert(0, sys.argv[1])
    import engine, voice_agent as va
    started = []
    class FakeListener:
        def __init__(self, *a, **k): self.stream = None; self.hearing = False; self.level = 0.0
        def start(self): started.append(1)
        def stop(self): pass
    class FakeSTT:
        def transcribe(self, audio): return "hello"
    va.Transcriber, va.Listener = FakeSTT, FakeListener
    e = engine.Engine(lambda ev: None)
    e._load_models()
    print(json.dumps({"setup_completed": e.settings.get("setup_completed"), "mic_opened": bool(started),
                      "cwd": e.settings.get("cwd")}))
""")


def _engine_probe(settings):
    with tempfile.TemporaryDirectory() as data:
        f = Path(data) / "settings.json"
        if settings is not None:
            f.write_text(json.dumps(settings))
        before = f.read_bytes() if f.exists() else None
        env = {**os.environ, "VOICE_AGENT_DATA_DIR": data, "VOICE_AGENT_TEST_MUTE": "1", "HF_HUB_OFFLINE": "1"}
        out = subprocess.run([sys.executable, "-c", ENGINE_PROBE, str(ROOT)], env=env, capture_output=True,
                             text=True, timeout=120)
        assert out.returncode == 0, out.stderr[-2000:]
        after = f.read_bytes() if f.exists() else None
        assert before == after, "the settings file must not be written at load"
        return json.loads(out.stdout.strip().splitlines()[-1])


def test_engine_migration_and_mic_gate():
    with tempfile.TemporaryDirectory() as ws:
        # fresh install: wizard, and the mic stays closed even though auto_listen defaults to true
        r = _engine_probe(None)
        assert r == {**r, "setup_completed": False, "mic_opened": False}
        # pre-wizard install with an existing workspace: setup counts as done (in memory), mic opens
        r = _engine_probe({"cwd": ws, "auto_listen": True})
        assert r["setup_completed"] is True and r["mic_opened"] is True and r["cwd"] == ws
        # settings file whose cwd is gone: wizard
        r = _engine_probe({"cwd": ws + "/gone", "auto_listen": True})
        assert r["setup_completed"] is False and r["mic_opened"] is False
        # explicit false wins
        r = _engine_probe({"cwd": ws, "auto_listen": True, "setup_completed": False})
        assert r["setup_completed"] is False and r["mic_opened"] is False


# ---------------------------------------------------------------- models

class StubDownloads:
    def __init__(self, cached=(), fail_times=0):
        self.cached = set(cached)
        self.fail_times = fail_times
        self.calls = []

    def is_cached(self, repo):
        return repo in self.cached

    def download(self, repo, on_progress):
        self.calls.append(repo)
        on_progress(100, 1000)
        on_progress(600, 1000)
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("network down")
        on_progress(1000, 1000)
        self.cached.add(repo)


def test_model_status_and_download():
    stt, tts = sw.MODELS[0]["repo"], sw.MODELS[1]["repo"]
    stub, done = StubDownloads(cached=[stt]), []
    mm = sw.ModelManager(downloader=stub.download, is_cached=stub.is_cached, on_done=done.append)
    st = {m["id"]: m for m in mm.status()}
    assert st["stt"]["status"] == "done" and st["stt"]["cached"] is True      # already in the cache
    assert st["tts"]["status"] == "missing" and st["tts"]["total"] == sw.MODELS[1]["approx_bytes"]
    assert mm.start("tts") and mm.wait("tts", 5)
    st = {m["id"]: m for m in mm.status()}
    assert st["tts"]["status"] == "done" and st["tts"]["cached"] is False
    assert st["tts"]["total"] == 1000 and st["tts"]["done"] == 1000
    assert done == ["tts"] and stub.calls == [tts]
    assert mm.start("stt") is False and stub.calls == [tts]                   # done: no re-download
    assert mm.start("nope") is False


def test_model_download_error_and_retry():
    stub = StubDownloads(fail_times=1)
    mm = sw.ModelManager(downloader=stub.download, is_cached=stub.is_cached)
    mm.start("stt"); mm.wait("stt", 5)
    st = {m["id"]: m for m in mm.status()}["stt"]
    assert st["status"] == "error" and "network down" in st["error"]
    mm.refresh()                                                             # error survives a refresh
    assert {m["id"]: m for m in mm.status()}["stt"]["status"] == "error"
    mm.start("stt"); mm.wait("stt", 5)                                       # Retry
    st = {m["id"]: m for m in mm.status()}["stt"]
    assert st["status"] == "done" and st["error"] is None


def test_progress_from_blob_sizes():
    with tempfile.TemporaryDirectory() as cache:
        blobs = sw.repo_cache_dir("org/model", cache) / "blobs"
        blobs.mkdir(parents=True)
        (blobs / "a").write_bytes(b"x" * 300)
        (blobs / "b.incomplete").write_bytes(b"x" * 200)
        assert sw.cached_bytes("org/model", cache) == 500
        assert sw.cached_bytes("org/other", cache) == 0
        assert sw.is_cached("org/model", cache_dir=cache) is False             # no snapshot, offline


# ---------------------------------------------------------------- voice test, permissions, finish

class FakeEngine:
    def __init__(self, models_ready=True):
        self.models_ready = models_ready
        self.listening = False
        self.utterance_hook = None
        self.settings = {"cwd": "/tmp", "auto_listen": True, "setup_completed": False}
        self.listen_calls = []
        self.updates = []

    def set_listening(self, on):
        self.listen_calls.append(on)
        self.listening = on
        return on

    def update_settings(self, changes):
        self.updates.append(dict(changes))
        self.settings.update(changes)
        return self.settings


def test_voice_test_stubbed():
    e, spoken, mic = FakeEngine(), [], []
    vt = sw.VoiceTest(e, open_mic=lambda: mic.append("open") or True, close_mic=lambda: mic.append("close"),
                      speak=spoken.append)
    assert vt.start()["state"] == "listening" and e.utterance_hook == vt.feed and mic == ["open"]
    threading.Thread(target=e.utterance_hook, args=("testing one two three",)).start()
    for _ in range(100):
        if vt.state == "heard":
            break
        threading.Event().wait(0.01)
    s = vt.status()
    assert s["state"] == "heard" and s["transcript"] == "testing one two three"
    assert e.utterance_hook is None and mic == ["open", "close"]
    assert len(spoken) == 1 and "testing one two three" in spoken[0]
    vt.feed("late words")                                   # ignored once heard
    assert vt.transcript == "testing one two three" and len(spoken) == 1
    vt2 = sw.VoiceTest(FakeEngine(models_ready=False), open_mic=lambda: True, speak=spoken.append)
    assert vt2.start()["state"] == "error"


def test_mic_pane_and_status():
    opened = []
    assert sw.open_privacy_pane(opened.append) == sw.MIC_PANE
    assert opened == [["open", sw.MIC_PANE]]
    assert sw.mic_permission_status() in {"authorized", "denied", "restricted", "not_determined", "unknown"}


def test_wizard_init_and_finish():
    e = FakeEngine()
    stub = StubDownloads(cached=[m["repo"] for m in sw.MODELS])
    wz = sw.SetupWizard(e, downloader=stub.download, is_cached=stub.is_cached, mic_status=lambda: "authorized",
                        opener=lambda *a: None, open_mic=lambda: True, close_mic=lambda: None, speak=lambda t: None)
    state = wz.state()
    assert state["setup_completed"] is False and state["mic"] == "authorized"
    assert all(m["status"] == "done" for m in state["models"])
    assert state["default_workspace"] == str(workspace.DEFAULT_WORKSPACE)
    assert "error" in wz.init_workspace("relative/path") and "error" in wz.init_workspace("")
    with tempfile.TemporaryDirectory() as d:
        res = wz.init_workspace(d + "/ws")
        assert res["created_folder"] and e.settings["cwd"] == d + "/ws"
        assert (Path(d) / "ws" / "CLAUDE.md").is_file()
    s = wz.finish({"mute": True, "auto_listen": True, "barge_in": True, "record_voice": False,
                   "cwd": "/evil", "phone_enabled": True})
    assert s["setup_completed"] is True and s["barge_in"] is True and s["mute"] is True
    assert "phone_enabled" not in e.updates[-1] and e.updates[-1].get("cwd") is None
    assert e.listen_calls[-1] is True                      # mic opens after setup when auto_listen


def test_phone_wizard_without_native_dialogs():
    import web_server     # 11.1a: "Run setup again" works from the phone; the folder dialog becomes a typed path
    assert "wizard_pick_folder" in web_server.RPC_DENY and "choose_folder" in web_server.RPC_DENY
    assert "wizard_state" not in web_server.RPC_DENY
    bridge = (ROOT / "app" / "ui" / "phone_bridge.js").read_text()
    assert "wizard_pick_folder: (start) => askPath(start)" in bridge
    tree = ast.parse((ROOT / "app" / "main.py").read_text())
    api = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Api")
    names = {f.name for f in api.body if isinstance(f, ast.FunctionDef)}
    assert {"wizard_state", "wizard_pick_folder", "wizard_init_workspace", "wizard_download",
            "wizard_open_mic_settings", "wizard_voice_test", "wizard_finish"} <= names


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as ex:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"FAIL {name}: {ex}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
