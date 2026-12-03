"""10.3: speech-to-text models. A small backend interface (load / transcribe / unload + metadata) with
adapters for Parakeet (parakeet-mlx) and Whisper (mlx-whisper), the curated list, the installed models
in the Hugging Face cache, a Hugging Face search limited to models CVA can run, and delete.

Only one STT model is in RAM at a time: voice_agent.Transcriber holds one backend and the engine swaps it.
"""

import json
import re
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

SR = 16000
DEFAULT_REPO = "mlx-community/parakeet-tdt-0.6b-v2"
HF = "https://huggingface.co"
UA = "CVA (Claude Code Voice Agent)"
SHIMS = Path(__file__).resolve().parent / "shims"

CATALOG = [
    {"repo": "mlx-community/parakeet-tdt-0.6b-v2", "name": "Parakeet TDT 0.6B v2", "family": "parakeet",
     "size": 2471_000_000, "speed": "Fastest", "languages": "English", "custom_words": "Correction",
     "note": "CVA's default. Very fast and accurate for English."},
    {"repo": "mlx-community/parakeet-tdt-0.6b-v3", "name": "Parakeet TDT 0.6B v3", "family": "parakeet",
     "size": 2509_000_000, "speed": "Fastest", "languages": "25 European languages", "custom_words": "Correction",
     "note": "Multilingual Parakeet: English plus 24 European languages, detected automatically."},
    {"repo": "mlx-community/whisper-large-v3-turbo", "name": "Whisper large-v3 turbo", "family": "whisper",
     "size": 1613_000_000, "speed": "Fast", "languages": "99 languages", "custom_words": "Prompt + correction",
     "note": "OpenAI Whisper, distilled decoder. Custom words also bias recognition."},
    {"repo": "mlx-community/whisper-small.en-mlx", "name": "Whisper small (English)", "family": "whisper",
     "size": 481_000_000, "speed": "Fast", "languages": "English", "custom_words": "Prompt + correction",
     "note": "Small and light; less accurate than the others."},
]
CATALOG_BY_REPO = {m["repo"]: m for m in CATALOG}


# ------------------------------------------------------------------ which models CVA can run

_PARAKEET = re.compile(r"^mlx-community/parakeet-(tdt|ctc|rnnt|tdt_ctc|tdt-ctc)[-_]", re.I)
_WHISPER = re.compile(r"^mlx-community/(distil-)?whisper-", re.I)


def family_of(repo: str) -> str | None:
    """'parakeet' / 'whisper' for repos one of CVA's backends can run, else None."""
    repo = str(repo or "")
    if _PARAKEET.match(repo):
        return "parakeet"
    if _WHISPER.match(repo):
        return "whisper"
    return None


def runnable_files(family: str, files: list[str]) -> bool:
    """Does a repo's file list look like something the backend loads (config + weights)?"""
    names = {f.rsplit("/", 1)[-1] for f in files}
    if "config.json" not in names:
        return False
    if family == "whisper":
        return bool(names & {"weights.npz", "weights.safetensors", "model.safetensors"})
    if family == "parakeet":
        return any(n.endswith(".safetensors") for n in names)
    return False


# ------------------------------------------------------------------ backends

class Backend:
    family = ""
    supports_prompt = False      # Whisper takes custom words as an initial prompt (biasing)

    def __init__(self, repo: str):
        self.repo = repo
        self.model = None
        self.words: list[str] = []

    @property
    def loaded(self) -> bool:
        return self.model is not None

    def load(self):
        raise NotImplementedError

    def transcribe(self, audio: np.ndarray) -> str:
        raise NotImplementedError

    def unload(self):
        self.model = None

    def set_custom_words(self, words):
        self.words = [str(w).strip() for w in (words or []) if str(w).strip()]

    def meta(self) -> dict:
        m = CATALOG_BY_REPO.get(self.repo, {})
        return {"repo": self.repo, "family": self.family, "name": m.get("name") or self.repo.split("/")[-1],
                "supports_prompt": self.supports_prompt}


def librosa_fallback():
    """9.2: parakeet-mlx imports librosa only for its mel filterbank; app/shims has it in numpy."""
    import importlib.util
    if str(SHIMS) in sys.path:
        return
    try:
        missing = importlib.util.find_spec("librosa") is None
    except (ImportError, ValueError):
        missing = True
    if missing:
        sys.path.append(str(SHIMS))


class ParakeetBackend(Backend):
    family = "parakeet"

    def load(self):
        librosa_fallback()
        from parakeet_mlx import from_pretrained
        if self.model is None:
            self.model = from_pretrained(self.repo)

    def transcribe(self, audio: np.ndarray) -> str:
        import mlx.core as mx
        librosa_fallback()
        from parakeet_mlx.audio import get_logmel
        # older parakeet-mlx wrapped get_logmel in an unbounded lru_cache that would keep every
        # utterance in RAM forever; call the undecorated function. Input must be float32.
        logmel = getattr(get_logmel, "__wrapped__", get_logmel)
        mel = logmel(mx.array(audio.astype(np.float32)), self.model.preprocessor_config)
        text = self.model.generate(mel)[0].text.strip()
        del mel
        return text


def _whisper_timing_stub():
    """mlx_whisper.transcribe imports .timing (numba + scipy) for word timestamps, which CVA never asks
    for. The release app doesn't ship numba or scipy, so give it a stand-in module when they're missing."""
    import importlib.util
    if "mlx_whisper.timing" in sys.modules:
        return
    try:
        have = all(importlib.util.find_spec(m) is not None for m in ("numba", "scipy"))
    except (ImportError, ValueError):
        have = False
    if have:
        return
    import types
    stub = types.ModuleType("mlx_whisper.timing")

    def add_word_timestamps(*a, **k):
        raise RuntimeError("word timestamps aren't available in CVA")
    stub.add_word_timestamps = add_word_timestamps
    sys.modules["mlx_whisper.timing"] = stub


def _norm_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def echoes_prompt(text: str, words: list[str]) -> bool:
    """Handy's guard: on silence or noise Whisper tends to read the initial prompt (the custom words) back.
    True when the output is just the word list, or (2+ words) made only of custom words."""
    if not words or not text:
        return False
    toks = _norm_words(text)
    vocab = {t for w in words for t in _norm_words(w)}
    if not toks:
        return False
    if " ".join(toks) in " ".join(_norm_words(", ".join(words))):
        return len(toks) >= 2 or len(words) == 1
    return len(toks) >= 2 and all(t in vocab for t in toks)


def _whisper_module():
    """The mlx_whisper.transcribe MODULE (the package's `transcribe` attribute is the function)."""
    import importlib
    return importlib.import_module("mlx_whisper.transcribe")


class WhisperBackend(Backend):
    family = "whisper"
    supports_prompt = True
    SILENCE_RMS = 0.002          # below this there's nothing to hear: skip Whisper's "Thank you." hallucination

    def load(self):
        _whisper_timing_stub()
        import mlx.core as mx
        from mlx_whisper.load_models import load_model
        if self.model is None:
            self.model = load_model(self.repo, dtype=mx.float16)

    def prompt(self) -> str | None:
        return ", ".join(self.words)[:600] if self.words else None

    def transcribe(self, audio: np.ndarray) -> str:
        _whisper_timing_stub()
        T = _whisper_module()
        a = audio.astype(np.float32)
        if a.size == 0 or float(np.sqrt(np.mean(a * a))) < self.SILENCE_RMS:
            return ""
        T.ModelHolder.model, T.ModelHolder.model_path = self.model, self.repo   # use ours; never a 2nd copy
        prompt = self.prompt()
        lang = "en" if self.repo.endswith(".en") or ".en-" in self.repo else None
        r = T.transcribe(a, path_or_hf_repo=self.repo, verbose=None, condition_on_previous_text=False,
                         initial_prompt=prompt, language=lang, fp16=True, word_timestamps=False)
        text = str(r.get("text") or "").strip()
        if prompt and echoes_prompt(text, self.words):
            return ""
        return text

    def unload(self):
        self.model = None
        try:
            T = _whisper_module()
            T.ModelHolder.model = T.ModelHolder.model_path = None
        except Exception:
            pass


def make_backend(repo: str | None) -> Backend:
    repo = repo or DEFAULT_REPO
    fam = family_of(repo)
    if fam == "whisper":
        return WhisperBackend(repo)
    if fam == "parakeet":
        return ParakeetBackend(repo)
    raise ValueError(f"CVA can't run {repo!r} (only mlx-community Parakeet and Whisper models).")


# ------------------------------------------------------------------ installed models (HF cache)

def hf_cache_dir() -> Path:
    from setup_wizard import hf_cache_dir as d
    return d()


def repo_dir(repo: str, cache_dir=None) -> Path:
    return Path(cache_dir or hf_cache_dir()) / ("models--" + repo.replace("/", "--"))


def dir_size(p: Path) -> int:
    total = 0
    try:
        for f in (p / "blobs").iterdir():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


def _snapshot_files(d: Path) -> list[str]:
    snaps = d / "snapshots"
    try:
        for s in sorted(snaps.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            files = [f.name for f in s.iterdir()]
            if files:
                return files
    except OSError:
        pass
    return []


def installed(cache_dir=None) -> list[dict]:
    """mlx-community Parakeet/Whisper models fully in the cache: [{repo, family, size, name, ...}]."""
    out = []
    root = Path(cache_dir or hf_cache_dir())
    try:
        dirs = sorted(root.glob("models--mlx-community--*"))
    except OSError:
        dirs = []
    for d in dirs:
        repo = d.name[len("models--"):].replace("--", "/", 1)
        fam = family_of(repo)
        if not fam or any((d / "blobs").glob("*.incomplete")):
            continue
        if not runnable_files(fam, _snapshot_files(d)):
            continue
        out.append({**describe(repo), "size": dir_size(d), "installed": True})
    return out


def describe(repo: str) -> dict:
    m = CATALOG_BY_REPO.get(repo)
    fam = family_of(repo)
    if m:
        return dict(m)
    name = repo.split("/", 1)[-1]
    multi = fam == "whisper" and not re.search(r"\.en\b|\.en-", repo)
    return {"repo": repo, "name": name, "family": fam,
            "languages": ("99 languages" if multi else "English") if fam == "whisper" else
            ("25 European languages" if "v3" in repo else "English"),
            "speed": "Fastest" if fam == "parakeet" else ("Fast" if re.search(r"tiny|base|small|turbo|distil", repo) else "Slower"),
            "custom_words": "Prompt + correction" if fam == "whisper" else "Correction", "note": ""}


def delete(repo: str, active: str, cache_dir=None) -> dict:
    """Delete a model from the cache. Refuses the active model and the only installed one."""
    have = [m["repo"] for m in installed(cache_dir)]
    if repo == active:
        raise ValueError("That's the model in use. Switch to another one first.")
    if repo not in have:
        raise ValueError("That model isn't installed.")
    if len(have) <= 1:
        raise ValueError("It's the only speech model installed.")
    d = repo_dir(repo, cache_dir)
    if d.parent != Path(cache_dir or hf_cache_dir()) or not d.name.startswith("models--mlx-community--"):
        raise ValueError("Bad model path.")
    freed = dir_size(d)
    shutil.rmtree(d)
    return {"repo": repo, "freed": freed}


# ------------------------------------------------------------------ Hugging Face search (runnable only)

def _get_json(url: str, timeout: float = 10):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def repo_files(repo: str, fetch=_get_json) -> list[dict]:
    """[{path, size}] of a repo's main branch (top level; that's where these models keep their files)."""
    d = fetch(f"{HF}/api/models/{urllib.parse.quote(repo, safe='/')}/tree/main")
    return [{"path": f.get("path", ""), "size": int(f.get("size") or 0)} for f in d if isinstance(f, dict)] \
        if isinstance(d, list) else []


def search(query: str, fetch=_get_json, limit: int = 12) -> list[dict]:
    """Hugging Face models CVA can RUN: mlx-community Parakeet / Whisper repos with config + weights,
    with their download size. An empty query lists the most downloaded ones."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()[:80]
    queries = [q] if q else ["parakeet", "whisper"]
    ids: list[str] = []
    for one in queries:
        url = f"{HF}/api/models?" + urllib.parse.urlencode(
            {"author": "mlx-community", "search": one, "sort": "downloads", "direction": "-1", "limit": 60})
        for m in fetch(url) or []:
            rid = m.get("id") or m.get("modelId") or ""
            if family_of(rid) and rid not in ids:
                ids.append(rid)
    ids = ids[: limit * 2]

    def info(rid):
        try:
            files = repo_files(rid, fetch)
        except Exception:
            return None
        fam = family_of(rid)
        if not runnable_files(fam, [f["path"] for f in files]):
            return None
        return {**describe(rid), "size": sum(f["size"] for f in files)}

    with ThreadPoolExecutor(max_workers=6) as ex:
        res = [r for r in ex.map(info, ids) if r]
    return res[:limit]


# ------------------------------------------------------------------ downloads (one at a time, cancellable)

class Downloads:
    """Download models into the HF cache with progress and cancel. state(repo) -> {status, done, total, error}."""

    def __init__(self, downloader=None, on_change=None):
        if downloader is None:
            from setup_wizard import subprocess_downloader
            downloader = subprocess_downloader
        self.downloader = downloader
        self.on_change = on_change or (lambda: None)
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    def start(self, repo: str) -> dict:
        if not family_of(repo):
            raise ValueError(f"CVA can't run {repo!r}.")
        with self.lock:
            j = self.jobs.get(repo)
            if j and j["status"] == "downloading":
                return dict(j)
            j = self.jobs[repo] = {"repo": repo, "status": "downloading", "done": 0, "total": None,
                                   "error": None, "cancel": threading.Event()}
        threading.Thread(target=self._run, args=(j,), daemon=True, name="stt-download").start()
        return self.public(j)

    def _run(self, j):
        last = [0.0]

        def progress(done, total=None):
            j["done"], j["total"] = int(done or 0), (int(total) if total else j["total"])
            if time.monotonic() - last[0] > 0.4:
                last[0] = time.monotonic()
                self.on_change()
        try:
            self.downloader(j["repo"], progress, cancel=j["cancel"])
            j["status"] = "cancelled" if j["cancel"].is_set() else "done"
        except Exception as e:
            if j["cancel"].is_set():
                j["status"] = "cancelled"
            else:
                from setup_wizard import friendly_error
                j["status"], j["error"] = "error", friendly_error(e)
        if j["status"] == "cancelled":
            self._remove_partial(j["repo"])
        self.on_change()

    def _remove_partial(self, repo):
        """A cancelled download leaves *.incomplete blobs; drop the whole repo folder unless it was complete."""
        d = repo_dir(repo)
        try:
            if d.is_dir() and not any(m["repo"] == repo for m in installed()):
                shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass

    def cancel(self, repo: str) -> bool:
        j = self.jobs.get(repo)
        if j and j["status"] == "downloading":
            j["cancel"].set()
            return True
        return False

    @staticmethod
    def public(j) -> dict:
        return {k: j[k] for k in ("repo", "status", "done", "total", "error")}

    def states(self) -> dict:
        return {r: self.public(j) for r, j in self.jobs.items()}


# ------------------------------------------------------------------ "Test models": speed and agreement

def load_audio(path: Path) -> np.ndarray:
    """A recording (FLAC/WAV) as 16 kHz mono float32 (read-only)."""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        import wave
        with wave.open(str(path), "rb") as w:
            sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
        a = np.frombuffer(raw, dtype={1: np.uint8, 2: np.int16, 4: np.int32}[width])
        a = (a.astype(np.float32) - 128) / 128 if width == 1 else a.astype(np.float32) / float(np.iinfo(a.dtype).max)
        if ch > 1:
            a = a.reshape(-1, ch).mean(axis=1)
    else:
        import soundfile as sf
        a, sr = sf.read(str(path), dtype="float32", always_2d=False)
        if a.ndim > 1:
            a = a.mean(axis=1)
    if sr != SR and a.size:
        n = max(1, int(round(a.size * SR / sr)))
        a = np.interp(np.arange(n) / SR, np.arange(a.size) / sr, a).astype(np.float32)
    return np.ascontiguousarray(a, dtype=np.float32)


def samples(rec_dir: Path, chats_dir: Path, fallback_dir: Path | None = None, max_n: int = 8,
            max_s: float = 20.0) -> dict:
    """Up to max_n of the user's recent recordings (local, read-only), each with the text that was sent
    for it as the reference when the chat has it; if there are none, the bundled test audio (no reference)."""
    refs = {}
    try:
        for f in Path(chats_dir).glob("*.json"):
            try:
                for m in json.loads(f.read_text()).get("messages", []):
                    a = m.get("audio") or []
                    if m.get("role") == "user" and len(a) == 1 and str(m.get("text") or "").strip():
                        refs[a[0]] = str(m["text"]).strip()
            except (OSError, ValueError, AttributeError):
                continue
    except OSError:
        pass
    files = []
    try:
        files = sorted((p for p in Path(rec_dir).glob("*/*") if p.suffix.lower() in (".flac", ".wav")),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        pass
    out, source = [], "recordings"
    for p in files:
        if len(out) >= max_n:
            break
        try:
            a = load_audio(p)
        except Exception:
            continue
        if 0.5 <= a.size / SR <= max_s:
            rel = f"{p.parent.name}/{p.name}"
            out.append({"name": p.name, "audio": a, "ref": refs.get(rel)})
    if not out and fallback_dir:
        source = "test audio"
        for p in sorted(q for q in Path(fallback_dir).glob("*") if q.suffix.lower() in (".flac", ".wav"))[:max_n]:
            try:
                out.append({"name": p.name, "audio": load_audio(p), "ref": None})
            except Exception:
                continue
    return {"source": source, "items": out}


def wer(ref: str, hyp: str) -> float:
    """Word error rate (lowercase, punctuation ignored)."""
    r, h = _norm_words(ref), _norm_words(hyp)
    if not r:
        return 0.0 if not h else 1.0
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / len(r)


def run_test(repos: list[str], sample_set: dict, make, progress=lambda msg: None, post=None) -> dict:
    """Load each model in turn (one in RAM at a time), transcribe every sample, unload. make(repo) returns
    a loaded voice_agent.Transcriber. Returns per-model speed (x real time) and agreement with the
    references (1 - WER) when there are references, plus every output for side-by-side viewing.
    post(text) is the app's own clean-up (custom words, filler removal), so outputs compare like what's sent."""
    items = sample_set["items"]
    audio_s = sum(it["audio"].size for it in items) / SR
    models = []
    for i, repo in enumerate(repos):
        progress(f"Testing {describe(repo)['name']} ({i + 1}/{len(repos)})…")
        row = {"repo": repo, "name": describe(repo)["name"], "outputs": [], "error": None}
        t0 = time.perf_counter()
        try:
            stt = make(repo)
            row["load_s"] = round(time.perf_counter() - t0, 2)
            t1 = time.perf_counter()
            for it in items:
                out = stt.transcribe(it["audio"], release=True)
                row["outputs"].append(post(out) if post else out)
            secs = time.perf_counter() - t1
            row["seconds"] = round(secs, 2)
            row["speed"] = round(audio_s / secs, 1) if secs > 0 else None
            stt.unload()
        except Exception as e:
            row["error"] = str(e)[:300]
        pairs = [(it["ref"], out) for it, out in zip(items, row["outputs"]) if it["ref"]]
        if pairs:
            words = sum(len(_norm_words(r)) for r, _ in pairs) or 1
            errs = sum(wer(r, h) * len(_norm_words(r)) for r, h in pairs)
            row["agreement"] = round(max(0.0, 1 - errs / words) * 100, 1)
        models.append(row)
    return {"source": sample_set["source"], "audio_s": round(audio_s, 1),
            "samples": [{"name": it["name"], "ref": it["ref"]} for it in items], "models": models,
            "has_refs": any(it["ref"] for it in items)}
