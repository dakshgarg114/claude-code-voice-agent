"""Round 10 offline checks (no Claude, no mic, no audio, no screen, throwaway data dirs).

  .venv/bin/python tests/round10_test.py               # every group
  .venv/bin/python tests/round10_test.py about words   # just some groups

Prints one PASS/FAIL line per check and exits non-zero on any failure.
"""

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(tempfile.mkdtemp(prefix="cva-r10-test-"))
os.environ["VOICE_AGENT_DATA_DIR"] = str(DATA)
os.environ["VOICE_AGENT_TEST_MUTE"] = "1"
os.environ["VOICE_AGENT_CLAUDE_PROJECTS"] = str(DATA / "claude-projects")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)[:300]))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {str(detail)[:200] if detail else ''}", flush=True)


# ------------------------------------------------------------------ 10.1 About

def group_about():
    import base64
    import app_info
    a = app_info.about_info()
    check("10.1 About me is exactly the agreed text", a["about_me"] ==
          "I'm Daksh Garg, an indie developer building native Mac tools, secure systems and AI agents, with a "
          "focus on security, agent design and developer experience.", a["about_me"])
    check("10.1 Why CVA is exactly the agreed text", a["why"] ==
          "To get developers back into flow. You talk, listen and read at the same time: speak your intent, hear "
          "the answer, read the details on screen. More of your senses work on the problem at once, and your hands "
          "stay free.", a["why"])
    check("10.1 no history, no company names", "history" not in a and not any(
        w in json.dumps(a) for w in ("Silence", "CoinDCX", "MetaMask", "ZenGo")))
    icon = a.get("icon", "")
    ok = icon.startswith("data:image/png;base64,")
    check("10.1 icon is a PNG data URL", ok and base64.b64decode(icon.split(",", 1)[1])[:8] == b"\x89PNG\r\n\x1a\n")
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("10.1 the page doesn't load ../icon.png and has no History", "../icon.png" not in ui
          and "about-history" not in ui and 'id="about-icon"' in ui and "ABOUT.icon" in ui)


# ------------------------------------------------------------------ 10.2 Context tab / built-in agents

def group_agents():
    import shutil
    import library
    library.TRASH = lambda p: shutil.rmtree(p) if Path(p).is_dir() else Path(p).unlink()
    ws = DATA / "ws-agents"
    shutil.copytree(ROOT / "workspace-template", ws)
    r = library.list_items(ws, builtin=True)
    check("10.2 built-in agent types are marked and default", [(a["id"], a.get("builtin"), a.get("is_default"))
          for a in r["agents"]] == [("coder", True, True), ("researcher", True, True), ("reviewer", True, True)], r["agents"])
    check("10.2 plain list (Claude's tools) is unchanged", all("builtin" not in a for a in library.list_items(ws)["agents"]))
    md = ws / ".claude/agents/coder.md"
    md.write_text(md.read_text() + "\nExtra line.\n")
    library.delete(ws, "agent", "reviewer")
    library.create_agent(ws, "mine", "My own type.")
    r = {a["id"]: a for a in library.list_items(ws, builtin=True)["agents"]}
    check("10.2 edited built-in shows as edited", r["coder"]["builtin"] and not r["coder"]["is_default"])
    check("10.2 removed built-in is listed as missing, last", r["reviewer"].get("missing") and
          list(r)[-1] == "reviewer" and "reviewer" not in [a["id"] for a in library.list_items(ws)["agents"]])
    check("10.2 a workspace type isn't built in", "builtin" not in r["mine"])
    library.restore_builtin(ws, "agent", "coder")
    library.restore_builtin(ws, "agent", "reviewer")
    r = {a["id"]: a for a in library.list_items(ws, builtin=True)["agents"]}
    check("10.2 restore resets text and adds a removed one back", r["coder"]["is_default"] and r["reviewer"]["is_default"]
          and not r["reviewer"].get("missing") and r["reviewer"]["enabled"])
    try:
        library.restore_builtin(ws, "agent", "mine")
        check("10.2 restore refuses a non-built-in type", False)
    except ValueError:
        check("10.2 restore refuses a non-built-in type", True)
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    lib = (ROOT / "app" / "ui" / "library.js").read_text()
    check("10.2 Context tab has only the main agent box", 'id="ctx-main"' in ui and "ctx-helper" not in ui)
    check("10.2 helper prompt + restore in the sidebar library", "__helper__" in lib and "helper_prompt" in lib
          and "lib_restore" in lib and "def lib_restore" in (ROOT / "app" / "main.py").read_text())


# ------------------------------------------------------------------ 10.3 Models manager

def _fake_repo(cache, repo, files, size=1000):
    d = cache / ("models--" + repo.replace("/", "--"))
    (d / "blobs").mkdir(parents=True, exist_ok=True)
    snap = d / "snapshots" / "abc"
    snap.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(files):
        (d / "blobs" / f"b{i}").write_bytes(b"x" * size)
        (snap / f).write_text("x")
    return d


def group_models():
    import threading
    import time
    import numpy as np
    import stt_models as M
    check("10.3 runnable families", M.family_of("mlx-community/parakeet-tdt-0.6b-v3") == "parakeet"
          and M.family_of("mlx-community/whisper-large-v3-turbo") == "whisper"
          and M.family_of("mlx-community/distil-whisper-large-v3") == "whisper"
          and M.family_of("openai/whisper-large-v3") is None and M.family_of("mlx-community/Kokoro-82M-bf16") is None
          and M.family_of("mlx-community/parakeet-unified-en") is None)
    check("10.3 runnable file check", M.runnable_files("whisper", ["config.json", "weights.npz"])
          and not M.runnable_files("whisper", ["model.gguf", "config.json"])
          and M.runnable_files("parakeet", ["config.json", "model.safetensors"])
          and not M.runnable_files("parakeet", ["model.safetensors"]))
    check("10.3 curated list: v2 default, v3, large-v3-turbo, a small whisper; size/speed/languages/custom words",
          [m["repo"] for m in M.CATALOG][:3] == ["mlx-community/parakeet-tdt-0.6b-v2", "mlx-community/parakeet-tdt-0.6b-v3",
                                                 "mlx-community/whisper-large-v3-turbo"]
          and "small" in M.CATALOG[3]["repo"] and all(m["size"] and m["speed"] and m["languages"] and m["custom_words"]
                                                      for m in M.CATALOG) and M.DEFAULT_REPO == M.CATALOG[0]["repo"])
    # search: only runnable repos, with sizes (a fake Hugging Face)
    calls = []

    def fetch(url):
        calls.append(url)
        if "/api/models?" in url:
            return [{"id": "mlx-community/whisper-tiny"}, {"id": "mlx-community/whisper-gguf-thing"},
                    {"id": "openai/whisper-tiny"}, {"id": "mlx-community/Llama-3"}, {"id": "mlx-community/parakeet-tdt-1.1b"}]
        if "whisper-tiny/tree" in url:
            return [{"path": "config.json", "size": 100}, {"path": "weights.npz", "size": 74_000_000}]
        if "whisper-gguf-thing/tree" in url:
            return [{"path": "model.gguf", "size": 5}]
        if "parakeet-tdt-1.1b/tree" in url:
            return [{"path": "config.json", "size": 1}, {"path": "model.safetensors", "size": 4_000_000_000}]
        return []
    res = M.search("tiny", fetch=fetch)
    check("10.3 search keeps only runnable mlx-community Parakeet/Whisper repos, with download size",
          [(r["repo"], r["size"]) for r in res] == [("mlx-community/whisper-tiny", 74_000_100),
                                                    ("mlx-community/parakeet-tdt-1.1b", 4_000_000_001)]
          and "author=mlx-community" in calls[0], res)
    # installed / delete in a temp cache
    cache = DATA / "hf"
    _fake_repo(cache, "mlx-community/parakeet-tdt-0.6b-v2", ["config.json", "model.safetensors"], 3000)
    _fake_repo(cache, "mlx-community/whisper-tiny.en-mlx", ["config.json", "weights.npz"], 500)
    _fake_repo(cache, "mlx-community/Kokoro-82M-bf16", ["config.json", "kokoro.safetensors"])
    d = _fake_repo(cache, "mlx-community/whisper-base-mlx", ["config.json", "weights.npz"])
    (d / "blobs" / "x.incomplete").write_bytes(b"1")
    inst = M.installed(cache)
    check("10.3 installed: complete STT models only, with disk size", [(m["repo"], m["size"]) for m in inst] ==
          [("mlx-community/parakeet-tdt-0.6b-v2", 6000), ("mlx-community/whisper-tiny.en-mlx", 1000)], inst)
    for repo, why in (("mlx-community/parakeet-tdt-0.6b-v2", "active"), ("mlx-community/whisper-base-mlx", "not installed")):
        try:
            M.delete(repo, "mlx-community/parakeet-tdt-0.6b-v2", cache)
            check(f"10.3 delete refuses the {why} model", False)
        except ValueError:
            check(f"10.3 delete refuses the {why} model", True)
    r = M.delete("mlx-community/whisper-tiny.en-mlx", "mlx-community/parakeet-tdt-0.6b-v2", cache)
    check("10.3 delete removes another model", r["freed"] == 1000 and len(M.installed(cache)) == 1)
    try:
        M.delete("mlx-community/parakeet-tdt-0.6b-v2", "x/y", cache)
        check("10.3 delete refuses the only model", False)
    except ValueError:
        check("10.3 delete refuses the only model", True)
    # downloads: progress, done, cancel
    def fake_dl(repo, progress, cancel=None):
        for i in range(50):
            if cancel is not None and cancel.is_set():
                raise RuntimeError("cancelled")
            progress(i * 10, 500)
            time.sleep(0.02)
    changes = []
    dl = M.Downloads(downloader=fake_dl, on_change=lambda: changes.append(1))
    dl._remove_partial = lambda repo: changes.append("removed")
    dl.start("mlx-community/whisper-tiny")
    dl.start("mlx-community/whisper-small-mlx")
    time.sleep(0.2)
    st = dl.states()["mlx-community/whisper-tiny"]
    check("10.3 download reports progress", st["status"] == "downloading" and st["total"] == 500 and st["done"] > 0, st)
    check("10.3 cancel stops a download", dl.cancel("mlx-community/whisper-small-mlx"))
    time.sleep(1.5)
    sts = dl.states()
    check("10.3 download done / cancelled (partial files removed)", sts["mlx-community/whisper-tiny"]["status"] == "done"
          and sts["mlx-community/whisper-small-mlx"]["status"] == "cancelled" and "removed" in changes, sts)
    try:
        dl.start("openai/whisper-tiny")
        check("10.3 download refuses a model CVA can't run", False)
    except ValueError:
        check("10.3 download refuses a model CVA can't run", True)
    # backends
    check("10.3 make_backend picks the adapter", M.make_backend(None).family == "parakeet"
          and M.make_backend("mlx-community/whisper-large-v3-turbo").supports_prompt
          and not M.make_backend("mlx-community/parakeet-tdt-0.6b-v3").supports_prompt)
    src = (ROOT / "voice_agent.py").read_text()
    check("10.3 Transcriber delegates to one backend (load/transcribe/unload)", "make_backend(self.repo)" in src
          and "self.backend.unload()" in src and "self.backend.transcribe(audio)" in src)
    import sys as _s
    saved = {k: _s.modules.pop(k) for k in list(_s.modules) if k.startswith("mlx_whisper")}
    import importlib.util as U
    orig = U.find_spec
    U.find_spec = lambda n, *a, **k: None if n in ("numba", "scipy") else orig(n, *a, **k)
    try:
        M._whisper_timing_stub()
        check("10.3 mlx_whisper.timing is stubbed when numba/scipy are missing",
              "mlx_whisper.timing" in _s.modules and hasattr(_s.modules["mlx_whisper.timing"], "add_word_timestamps"))
    finally:
        U.find_spec = orig
        _s.modules.pop("mlx_whisper.timing", None)
        _s.modules.update(saved)
    # test models: samples, references, WER
    rec, chats = DATA / "rec", DATA / "chats-t"
    (rec / "c1").mkdir(parents=True)
    chats.mkdir()
    import soundfile as sf
    sf.write(str(rec / "c1" / "20261201-000000-aaaaaa.flac"), (np.random.randn(16000) * 0.1).astype(np.float32), 16000)
    sf.write(str(rec / "c1" / "20261201-000001-bbbbbb.flac"), np.zeros(800, np.float32), 16000)   # too short
    (chats / "c1.json").write_text(json.dumps({"messages": [{"role": "user", "text": "hello world",
                                                             "audio": ["c1/20261201-000000-aaaaaa.flac"]}]}))
    ss = M.samples(rec, chats, ROOT / "app" / "test_audio")
    check("10.3 test uses recordings with the sent text as reference", ss["source"] == "recordings"
          and len(ss["items"]) == 1 and ss["items"][0]["ref"] == "hello world")
    fb = M.samples(DATA / "none", chats, ROOT / "app" / "test_audio")
    check("10.3 no recordings: the bundled test audio, no references", fb["source"] == "test audio"
          and len(fb["items"]) >= 3 and all(i["ref"] is None for i in fb["items"]))
    check("10.3 WER", M.wer("So, um, what was I saying?", "so what was i saying") == 1 / 6
          and M.wer("a b", "a b") == 0)

    class FakeT:
        def __init__(self, out): self.out = out
        def transcribe(self, a, release=False): return self.out
        def unload(self): pass
    r = M.run_test(["a/whisper-x", "b/parakeet-y"], ss, lambda repo: FakeT("hello world" if "whisper" in repo else "yellow world"))
    check("10.3 run_test: speed and agreement per model", r["has_refs"] and r["models"][0]["agreement"] == 100.0
          and r["models"][1]["agreement"] == 50.0 and r["models"][0]["speed"], r["models"])
    # Whisper's guard against reading the prompt back
    words = ["Kubernetes", "ZXQWerdy", "Daksh"]
    check("10.3 prompt echo guard", M.echoes_prompt("Kubernetes, ZXQWerdy, Daksh.", words)
          and M.echoes_prompt("Kubernetes Daksh", words) and not M.echoes_prompt("Deploy it to Kubernetes", words)
          and not M.echoes_prompt("Kubernetes", words) and not M.echoes_prompt("hello", []))
    wb = M.make_backend("mlx-community/whisper-tiny")
    wb.model = object()
    check("10.3 Whisper skips silence without decoding", wb.transcribe(np.zeros(16000, np.float32)) == "")
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    js = (ROOT / "app" / "ui" / "models.js").read_text()
    main = (ROOT / "app" / "main.py").read_text()
    check("10.3 Models tab wired (tab, panel, script, events, api)", 'data-stab="models"' in ui and 'id="models-panel"' in ui
          and 'src="models.js"' in ui and 'case "stt_models"' in ui
          and all(f"def {n}(" in main for n in ("stt_models", "stt_use", "stt_delete", "stt_search", "stt_download",
                                                "stt_cancel", "stt_test"))
          and all(k in js for k in ("data-mdl-use", "data-mdl-del", "data-mdl-get", "data-mdl-cancel", "mdl-test", "mdl-q")))
    req = (ROOT / "requirements.txt").read_text()
    check("10.3 mlx_whisper + its runtime deps pinned (no numba/scipy/torch)", "mlx_whisper==" in req and "tiktoken==" in req
          and "more_itertools==" in req and "\nnumba==" not in req and "\nscipy==" not in req and "\ntorch==" not in req)


def group_models_engine():
    """The engine's Models API with a fake Transcriber and a temp HF cache (no model loads)."""
    import time
    import engine as E
    import stt_models as M
    import voice_agent as va
    cache = DATA / "hf-eng"
    _fake_repo(cache, "mlx-community/parakeet-tdt-0.6b-v2", ["config.json", "model.safetensors"])
    _fake_repo(cache, "mlx-community/whisper-tiny.en-mlx", ["config.json", "weights.npz"])
    os.environ["HF_HUB_CACHE"] = str(cache)
    import setup_wizard
    setup_wizard.hf_cache_dir = lambda: cache
    made = []

    class FakeT:
        def __init__(self, repo=None, load=True):
            self.repo, self.loaded, self.words = repo, load, None
            made.append(self)
        def load(self): self.loaded = True
        def unload(self): self.loaded = False
        def set_custom_words(self, w): self.words = list(w)
        def transcribe(self, a, release=False): return "x"
    va.Transcriber = FakeT
    e = E.Engine(lambda ev: None)
    e.stt = e._make_stt(e.stt_repo())
    ov = e.stt_models_overview()
    check("10.3 overview: active marked, installed with sizes, recommended, disk total", ov["active"] == M.DEFAULT_REPO
          and [m["active"] for m in ov["installed"]] == [True, False] and ov["disk"] == 4000
          and len(ov["recommended"]) == 4 and ov["recommended"][0]["installed"], ov)
    check("10.3 use refuses a model that isn't downloaded", not e.use_stt_model("mlx-community/whisper-large-v3-turbo")["ok"])
    old = e.stt
    r = e.use_stt_model("mlx-community/whisper-tiny.en-mlx")
    for _ in range(50):
        if not e._stt_switching:
            break
        time.sleep(0.05)
    check("10.3 switching unloads the old model and loads the new one", r["ok"] and not old.loaded and e.stt is not old
          and e.stt.repo == "mlx-community/whisper-tiny.en-mlx" and e.stt.loaded
          and e.settings["stt_model"] == "mlx-community/whisper-tiny.en-mlx")
    check("10.3 the new model gets the custom words", e.stt.words is not None)
    check("10.3 delete refuses the active model", not e.delete_stt_model("mlx-community/whisper-tiny.en-mlx")["ok"])


# ------------------------------------------------------------------ 10.4 Custom Words

def group_words():
    import asyncio
    import engine as E
    import voice_agent as va
    E.VOCAB_FILE.parent.mkdir(parents=True, exist_ok=True)
    E.VOCAB_FILE.write_text(json.dumps({"cloud code": "Claude Code", "jira": "JIRA"}))
    got = []

    class FakeT:
        def __init__(self, repo=None, load=True): self.repo, self.loaded = repo, True
        def set_custom_words(self, w): got.append(list(w))
        def load(self): pass
        def unload(self): pass
    va.Transcriber = FakeT
    e = E.Engine(lambda ev: None)
    old = E.VOCAB_FILE.with_name("vocabulary.old.json")
    check("10.4 old vocabulary.json moved aside once, pairs not migrated", not E.VOCAB_FILE.exists() and old.exists()
          and e.custom_words() == ["Claude Code", "Tailscale", "CVA"])
    e.stt = e._make_stt("mlx-community/whisper-tiny.en-mlx")
    check("10.4 the STT model gets the words", got and got[-1] == ["Claude Code", "Tailscale", "CVA"], got)
    r = e.add_custom_word("Kubernetes")
    check("10.4 add: saved, and Whisper's prompt follows", r["ok"] and r["added"] and got[-1][-1] == "Kubernetes"
          and json.loads(E.CUSTOM_WORDS_FILE.read_text())["words"][-1] == "Kubernetes")
    check("10.4 add refuses an empty word", not e.add_custom_word("  ")["ok"])
    check("10.4 remove", e.remove_custom_word("tailscale")["removed"] and "Tailscale" not in got[-1])
    check("10.4 fuzzy correction uses the words", e.vocab.apply("deploy it on kubernetis") == "deploy it on Kubernetes",
          e.vocab.apply("deploy it on kubernetis"))
    E.VOCAB_FILE.write_text("{}")
    E.Engine(lambda ev: None)
    check("10.4 vocabulary.old.json is never overwritten", E.VOCAB_FILE.exists()
          and "cloud code" in old.read_text())
    # Claude's tools
    import app_tools
    app_tools.build_app_server(e)
    src = (ROOT / "app" / "app_tools.py").read_text()
    check("10.4 app tools: add/remove/list_custom_words replace the vocabulary tools",
          all(f'"{n}"' in src for n in ("add_custom_word", "remove_custom_word", "list_custom_words"))
          and "add_vocabulary" not in src and "list_vocabulary" not in src)
    import web_server
    check("10.4 custom words are edited on the Mac (2026-12: the phone page has chat actions only)",
          set(web_server.PHONE_ACTIONS) == {"/send", "/stop", "/chat", "/answer", "/voice", "/audio", "/alive"})
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("10.4 Settings > Audio: text box, Add, chips with ✕; old Edit… button gone", 'id="cw-input"' in ui
          and 'id="cw-add"' in ui and "cw-chip" in ui and "✕" in ui and "set-vocab-btn" not in ui)
    tpl = (ROOT / "workspace-template" / "CLAUDE.md").read_text()
    import prompts
    check("10.4 default texts mention custom words, not vocabulary", "add_custom_word" in tpl and "vocabulary" not in tpl.lower()
          and "vocabulary" not in prompts.DEFAULT_CONTEXT.lower() and "vocabulary" not in prompts.DEFAULT_HELPER.lower())


# ------------------------------------------------------------------ 10.5 filler words

def group_fillers():
    from fillers import strip_fillers as f
    cases = {
        "So, um, what was I saying?": "So, what was I saying?",
        "Um, can you help?": "Can you help?",
        "um can you help": "can you help",
        "I think so, um.": "I think so.",
        "Hmm.": "",
        "Uh, um, yes please": "Yes please",
        "Ummm what time is it": "What time is it",
        "It's um good": "It's good",
        "Is it human? Uh, maybe.": "Is it human? Maybe.",
        "Er what?": "What?",
        "So, um... what was I saying?": "So, what was I saying?",      # Whisper writes pauses as "um..."
        "Well, uh… I guess": "Well, I guess",
        "Ah, I see.": "I see.",
        # left alone: words that only contain the letters, and text without fillers
        "The umbrella and the hummingbird are here.": "The umbrella and the hummingbird are here.",
        "Ahmed sent the err log": "Ahmed sent the err log",
        "It's 5 mm wide, erm, I think": "It's 5 mm wide, I think",
        "Hello there": "Hello there",
        "": "",
    }
    for heard, want in cases.items():
        check(f"10.5 {heard!r} -> {want!r}", f(heard) == want, f(heard))
    import engine as E
    check("10.5 on by default", E.DEFAULT_SETTINGS.get("remove_fillers") is True)
    src = (ROOT / "app" / "engine.py").read_text()
    a = src.index("    def _on_utterance(")
    b = src.index("\n    def ", a + 10)
    final = src[a:b]
    check("10.5 only final transcripts are cleaned; smart end of turn keeps the raw text",
          "fillers.strip_fillers(text)" in final and src.count("fillers.strip_fillers(") == 2   # + Test models' post
          and "strip_fillers" not in src[src.index("def _needed_silence"):src.index("def _needed_silence") + 1500])
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("10.5 Settings > Audio toggle", 'id="set-fillers"' in ui and "remove_fillers" in ui)
    import turn_end
    check("10.5 smart end of turn still treats a trailing 'um' as unfinished", turn_end.seems_unfinished("So what I want is um")
          and not turn_end.seems_unfinished(f("So what I want is um.") + " done."))


def group_fillers_audio():
    """Parakeet on the bundled test clip (needs the model in the local HF cache; skipped otherwise and in CI)."""
    if os.environ.get("CVA_CI"):
        check("10.5 test audio (skipped in CI: Parakeet/MLX)", True)
        return
    import setup_wizard
    import stt_models as M
    if not setup_wizard.is_cached(M.DEFAULT_REPO):
        check("10.5 test audio (skipped: Parakeet isn't downloaded)", True)
        return
    import voice_agent as va
    from fillers import strip_fillers
    stt = va.Transcriber()
    raw = stt.transcribe(M.load_audio(ROOT / "app" / "test_audio" / "turn_um.flac"), release=True)
    stt.unload()
    check("10.5 test audio: 'So, um, what was I saying?' -> 'So, what was I saying?'",
          strip_fillers(raw) == "So, what was I saying?", f"{raw!r} -> {strip_fillers(raw)!r}")


# ------------------------------------------------------------------ 10.6 notch widget

def group_notch():
    import time
    import notch
    import usage
    check("10.6 no notch without a safe-area top inset", notch.notch_geometry((0, 0, 1440, 900), 0) is None)
    g = notch.notch_geometry((0, 0, 1512, 982), 38, (0, 944, 662, 38), (850, 944, 662, 38))
    check("10.6 notch from the auxiliary areas", g == (662, 944, 188, 38), g)
    check("10.6 widget frame = notch + an ear each side", notch.widget_frame(g) == (662 - notch.EAR, 944, 188 + 2 * notch.EAR, 38))
    g2 = notch.notch_geometry((0, 0, 1512, 982), 32)
    check("10.6 a notch without auxiliary areas is centred", g2 and abs(g2[0] + g2[2] / 2 - 756) < 1e-6 and g2[3] == 32)
    now = time.time()
    t = notch.usage_text({"utilization": 0.42, "reset": now + 3600}, now)
    check("10.6 hover text", t.startswith("Usage 42% · resets ") and notch.usage_text({}).startswith("Usage: no data"), t)
    # usage utilization from rate_limit_event
    uw = usage.UsageWindow(DATA / "uw.json")
    reset = now + 2 * 3600
    uw.on_rate_limit({"status": "allowed", "resets_at": reset, "rate_limit_type": "five_hour", "utilization": 0.42})
    check("10.6 the usage window keeps the utilization", uw.public()["utilization"] == 0.42)
    uw.on_rate_limit({"status": "allowed", "resets_at": reset + 5 * 3600, "rate_limit_type": "five_hour"})
    check("10.6 a new window without a figure shows none (not the old one)", uw.public()["utilization"] is None)
    uw.on_rate_limit({"status": "allowed", "resets_at": reset, "rate_limit_type": "five_hour", "utilization": 57})
    check("10.6 a percent figure is read as a percent", uw.public()["utilization"] == 0.57)
    # draw it without a window
    png = notch.render_png(DATA / "notch.png", True, 0.42, ROOT / "app" / "icon.png")
    check("10.6 renders (icon, waveform, ring)", Path(png).stat().st_size > 1000)
    # lifecycle with an invisible panel (alpha 0) and a pretend notch
    from AppKit import NSApplication
    NSApplication.sharedApplication()

    class Eng:
        mode = "voice"
        usage_window = uw
        def typing(self): return self.mode == "typing"
    eng = Eng()
    w = notch.NotchWidget(eng, ROOT / "app" / "icon.png")
    real_find = notch.find_notch
    notch.find_notch = lambda: (None, g)
    try:
        w.enabled = True
        w._ensure()
        w.panel.setAlphaValue_(0.0)
        w.tip.setAlphaValue_(0.0)
        w._place()
        f = w.panel.frame()
        check("10.6 panel hugs the notch, click-through, non-activating", w.visible and (f.origin.x, f.size.width) ==
              (662 - notch.EAR, 188 + 2 * notch.EAR) and w.panel.ignoresMouseEvents() and not w.panel.canBecomeMainWindow())
        check("10.6 idle: no animation timer (no CPU when idle)", w.timer is None and not w.view.listening)
        w.on_event({"type": "status", "state": "listening"})
        check("10.6 listening in voice mode: waveform animates", w.view.listening and w.timer is not None)
        w.on_event({"type": "status", "state": "thinking"})
        check("10.6 not listening: timer stops", w.timer is None and not w.view.listening)
        eng.mode = "typing"
        w.on_event({"type": "status", "state": "listening"})
        check("10.6 typing mode: static", not w.view.listening and w.timer is None)
        check("10.6 usage ring value", abs((w.view.usage or 0) - 0.57) < 1e-9)
        notch.find_notch = lambda: (None, None)
        w._place()
        check("10.6 no notched display (lid closed): hidden", not w.visible and not w.panel.isVisible())
        w.set_enabled(False)
        check("10.6 turning it off removes the panel and monitors", w.panel is None and not w.monitors and w.observer is None)
    finally:
        notch.find_notch = real_find
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    main = (ROOT / "app" / "main.py").read_text()
    import engine as E
    check("10.6 setting (off by default), General toggle disabled without a notch, wired in main",
          E.DEFAULT_SETTINGS.get("notch_widget") is False and 'id="set-notch"' in ui and "Needs a Mac with a notch" in ui
          and "def notch_info" in main and "n.on_event(ev)" in main and "NotchWidget(engine" in main)


# ------------------------------------------------------------------ 10.7 Feedback

def _feedback_api():
    import main as M
    api = M.Api()
    opened = []
    api._feedback_opener = opened.append
    r1 = api.feedback_send("github", "Bug", "Broken", False)
    r2 = api.feedback_send("email", "Bug", "Broken", False)
    r3 = api.feedback_send("github", "Bug", "  ", False)
    check("10.7 Api: opens the GitHub URL; email refused while unset; empty text refused",
          r1["ok"] and opened and opened[0].startswith("https://github.com/") and not r2["ok"] and not r3["ok"]
          and len(opened) == 1)


def group_feedback():
    from urllib.parse import parse_qs, urlsplit, unquote
    import app_info as A
    home = str(Path.home())
    check("10.7 FEEDBACK_EMAIL is left empty (the orchestrator fills it in)", A.FEEDBACK_EMAIL == "")
    check("10.7 redact removes home paths", home not in A.redact(f"open {home}/Library/Logs/CVA.log") and
          "~/Library/Logs/CVA.log" in A.redact(f"open {home}/Library/Logs/CVA.log"))
    log = DATA / "cva.log"
    log.write_text("\n".join(f"line {i} {home}/Desktop/x.py " + "y" * 150 for i in range(200)) + "\n")
    d = A.diagnostics(50, log)
    check("10.7 diagnostics: version, macOS, model, last 50 log lines redacted",
          d["version"] and d["macos"] and d["model"] and len(d["log"]) == 50 and d["log"][-1].startswith("line 199")
          and not any(home in x for x in d["log"]))
    url = A.feedback_github_url("Bug", "The mic stops after a while\nSteps: ...", d)
    q = parse_qs(urlsplit(url).query)
    check("10.7 GitHub URL: new issue, title, body, bug label, short enough", url.startswith(
        "https://github.com/dakshgarg114/claude-code-voice-agent/issues/new?") and q["title"] == ["[Bug] The mic stops after a while Steps: ..."]
          and "The mic stops" in q["body"][0] and q["labels"] == ["bug"] and len(url) <= A.ISSUE_URL_MAX, len(url))
    check("10.7 long logs are trimmed to fit (the newest lines kept)", "line 199" in q["body"][0] and "line 150" not in q["body"][0])
    huge = A.feedback_github_url("Idea", "x " * 9000)
    check("10.7 very long text is cut to fit", len(huge) <= A.ISSUE_URL_MAX + 50 and "labels" not in huge)
    check("10.7 no email address: no mailto", A.feedback_mailto("Bug", "hi") is None)
    m = A.feedback_mailto("Idea", "Add a dark notch", None, email="me@example.com")
    check("10.7 mailto with subject and body", m.startswith("mailto:me@example.com?subject=") and
          "CVA feedback: [Idea] Add a dark notch" in unquote(m) and "body=" in m)
    if os.environ.get("CVA_CI"):        # main.py imports pywebview (blocked in CI)
        check("10.7 Api feedback_send (skipped in CI: pywebview)", True)
    else:
        _feedback_api()
    ui = (ROOT / "app" / "ui" / "index.html").read_text()
    check("10.7 Feedback tab: type, text, diagnostics + review, GitHub and (hidden) email buttons",
          'data-stab="feedback"' in ui and all(f'data-fb-kind="{k}"' in ui for k in ("Bug", "Idea", "Other"))
          and 'id="fb-diag"' in ui and 'id="fb-diag-show"' in ui and 'id="fb-github"' in ui and 'id="fb-email" hidden' in ui)
    tpl = ROOT / ".github" / "ISSUE_TEMPLATE" / "feedback.md"
    check("10.7 feedback issue template, no workflows added", tpl.exists() and "name: Feedback" in tpl.read_text()
          and not (ROOT / ".github" / "workflows").exists())


GROUPS = {"feedback": group_feedback, "notch": group_notch, "fillers": group_fillers, "fillers_audio": group_fillers_audio, "words": group_words, "about": group_about, "agents": group_agents, "models": group_models, "models_engine": group_models_engine}


def main():
    want = sys.argv[1:] or list(GROUPS)
    for g in want:
        try:
            GROUPS[g]()
        except Exception as e:
            traceback.print_exc()
            check(f"group {g} crashed", False, e)
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
