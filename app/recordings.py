"""Save the user's spoken utterances to disk (item 16).

Layout: <root>/<chat_id>/<YYYYmmdd-HHMMSS>-<shortid>.flac  (16 kHz mono 16-bit; WAV fallback).
numpy is imported at module level; soundfile lazily.
"""

from __future__ import annotations

import os
import time
import uuid
import wave
from pathlib import Path

import numpy as np

TARGET_SR = 16000
AUDIO_EXTS = {".flac", ".wav"}


def _to_mono_16k_int16(audio: np.ndarray, sr: int) -> np.ndarray:
    a = np.asarray(audio)
    if a.ndim == 2:  # (frames, channels) or (channels, frames)
        if a.shape[0] < a.shape[1] and a.shape[0] <= 8:
            a = a.T
        a = a.mean(axis=1)
    a = a.reshape(-1)
    if a.dtype == np.int16:
        f = a.astype(np.float32) / 32768.0
    elif np.issubdtype(a.dtype, np.integer):
        f = a.astype(np.float32) / float(np.iinfo(a.dtype).max)
    else:
        f = a.astype(np.float32)
    if sr and sr != TARGET_SR and f.size:
        n_out = max(1, int(round(f.size * TARGET_SR / sr)))
        x_old = np.arange(f.size, dtype=np.float64) / sr
        x_new = np.arange(n_out, dtype=np.float64) / TARGET_SR
        f = np.interp(x_new, x_old, f).astype(np.float32)
    f = np.nan_to_num(f, nan=0.0, posinf=1.0, neginf=-1.0)
    return (np.clip(f, -1.0, 1.0) * 32767.0).astype(np.int16)


def _write_wav(path: Path, pcm: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TARGET_SR)
        w.writeframes(pcm.astype("<i2").tobytes())


def save_utterance(chat_dir: Path, audio: np.ndarray, sr: int = 16000,
                   root: Path | None = None) -> str:
    """Write audio to chat_dir and return its path relative to the recordings root.

    The root defaults to chat_dir.parent (layout <root>/<chat_id>/<file>), so the return value
    looks like "<chat_id>/<file>.flac". Writes FLAC if soundfile supports it, else WAV.
    """
    chat_dir = Path(chat_dir)
    chat_dir.mkdir(parents=True, exist_ok=True)
    pcm = _to_mono_16k_int16(audio, sr)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    out = None
    try:
        import soundfile as sf
        out = chat_dir / f"{stem}.flac"
        sf.write(str(out), pcm, TARGET_SR, format="FLAC", subtype="PCM_16")
    except Exception:
        if out is not None:
            try:
                out.unlink()
            except OSError:
                pass
        out = chat_dir / f"{stem}.wav"
        _write_wav(out, pcm)
    base = Path(root) if root is not None else chat_dir.parent
    try:
        return out.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return out.name


def path_for(root: Path, rel: str) -> Path:
    """Resolve a recording path under root; raises ValueError on path traversal."""
    if not rel or "\x00" in str(rel) or os.path.isabs(str(rel)):
        raise ValueError(f"bad recording path: {rel!r}")
    root_r = Path(root).resolve()
    p = (root_r / rel).resolve()
    if p == root_r or not p.is_relative_to(root_r):
        raise ValueError(f"recording path escapes root: {rel!r}")
    return p


def cleanup(root: Path, keep_days: int | None) -> int:
    """Delete recordings older than keep_days (None/0 = keep forever). Returns count deleted."""
    if not keep_days or keep_days <= 0:
        return 0
    root = Path(root)
    if not root.is_dir():
        return 0
    cutoff = time.time() - keep_days * 86400
    count = 0
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in AUDIO_EXTS:
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    count += 1
            except OSError:
                pass
    # Remove now-empty chat folders (deepest first), never the root itself.
    for d in sorted((d for d in root.rglob("*") if d.is_dir()), key=lambda d: len(d.parts),
                    reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass
    return count
