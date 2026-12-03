"""5.3: real-time background-noise reduction for the mic, before VAD and speech recognition.

Uses RNNoise (Xiph, BSD-3-Clause; a small recurrent network that runs on the CPU in ~10 ms frames)
through the prebuilt universal library shipped in the `pyrnnoise` wheel (Apache-2.0). Only that
library is used, loaded with ctypes: the wheel is installed with --no-deps, because the package's
own Python wrapper pulls in matplotlib/audiolab, which the app doesn't need.

RNNoise runs at 48 kHz; the app's audio is 16 kHz mono float32. `Denoiser.process` takes any number
of 16 kHz samples and returns the denoised 16 kHz samples ready so far (streaming: the resampling
filters and the RNNoise state carry over between calls; ~21 ms of delay in total).
"""

from __future__ import annotations

import ctypes
import importlib.util
import os
import threading

import numpy as np

RN_SR = 48000
RN_FRAME = 480          # 10 ms at 48 kHz
UP = 3                  # 16 kHz <-> 48 kHz

_lib = None
_lib_error: str | None = None
_lib_lock = threading.Lock()


def _find_library() -> str | None:
    spec = importlib.util.find_spec("pyrnnoise")      # locates the package without importing it
    for loc in (spec.submodule_search_locations or []) if spec else []:
        p = os.path.join(loc, "librnnoise.dylib")
        if os.path.exists(p):
            return p
    return None


def load_library():
    """The RNNoise library (ctypes), or None if it isn't installed (see `error()`)."""
    global _lib, _lib_error
    with _lib_lock:
        if _lib is not None or _lib_error is not None:
            return _lib
        try:
            path = _find_library()
            if not path:
                raise OSError("pyrnnoise is not installed")
            lib = ctypes.CDLL(path)
            lib.rnnoise_create.argtypes = [ctypes.c_void_p]
            lib.rnnoise_create.restype = ctypes.c_void_p
            lib.rnnoise_destroy.argtypes = [ctypes.c_void_p]
            lib.rnnoise_get_frame_size.restype = ctypes.c_int
            lib.rnnoise_process_frame.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
                                                  ctypes.POINTER(ctypes.c_float)]
            lib.rnnoise_process_frame.restype = ctypes.c_float
            if lib.rnnoise_get_frame_size() != RN_FRAME:
                raise OSError(f"unexpected RNNoise frame size {lib.rnnoise_get_frame_size()}")
            _lib = lib
        except Exception as e:
            _lib_error = str(e)
        return _lib


def available() -> bool:
    return load_library() is not None


def error() -> str | None:
    load_library()
    return _lib_error


def _lowpass(numtaps: int = 63) -> np.ndarray:
    """Windowed-sinc low-pass at 7.6 kHz for 48 kHz audio (anti-imaging / anti-aliasing)."""
    n = np.arange(numtaps) - (numtaps - 1) / 2
    fc = 7600 / RN_SR
    h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(numtaps)
    return (h / h.sum()).astype(np.float64)


def fir_filter(h: np.ndarray, x: np.ndarray, hist: np.ndarray):
    """9.2: streaming FIR filter (scipy.signal.lfilter(h, 1.0, x, zi) without scipy). `hist` holds the
    previous len(h)-1 input samples (zeros at the start); returns (y, new hist)."""
    xx = np.concatenate([hist, x])
    return np.convolve(xx, h, mode="valid"), xx[len(xx) - len(hist):]


class Denoiser:
    """Streaming 16 kHz denoiser. Not thread-safe: one instance per audio stream."""

    def __init__(self):
        lib = load_library()
        if lib is None:
            raise RuntimeError(f"noise reduction unavailable: {_lib_error}")
        self._lib = lib
        self._state = lib.rnnoise_create(None)
        self._h = _lowpass()
        self.reset()
        self.speech_prob = 0.0          # RNNoise's own voice probability for the last frame

    def reset(self):
        n = len(self._h) - 1
        self._zi_up = np.zeros(n)
        self._zi_down = np.zeros(n)
        self._buf = np.zeros(0, dtype=np.float32)
        self._phase = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float64).reshape(-1)
        if not len(x):
            return np.zeros(0, dtype=np.float32)
        up = np.zeros(len(x) * UP)
        up[::UP] = x * UP
        y, self._zi_up = fir_filter(self._h, up, self._zi_up)
        buf = np.concatenate([self._buf, y.astype(np.float32)])
        n = len(buf) // RN_FRAME * RN_FRAME
        frames, self._buf = buf[:n], buf[n:]
        if not n:
            return np.zeros(0, dtype=np.float32)
        out = np.empty(n, dtype=np.float32)
        frame = np.empty(RN_FRAME, dtype=np.float32)
        ptr = frame.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        for i in range(0, n, RN_FRAME):
            np.multiply(frames[i:i + RN_FRAME], 32768.0, out=frame)    # RNNoise works in 16-bit range
            self.speech_prob = float(self._lib.rnnoise_process_frame(self._state, ptr, ptr))
            out[i:i + RN_FRAME] = frame / 32768.0
        z, self._zi_down = fir_filter(self._h, out.astype(np.float64), self._zi_down)
        res = z[self._phase::UP]
        self._phase = (self._phase - len(z)) % UP
        return np.clip(res, -1.0, 1.0).astype(np.float32)

    def close(self):
        if self._state:
            self._lib.rnnoise_destroy(self._state)
            self._state = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def denoise(audio: np.ndarray) -> np.ndarray:
    """Whole-clip helper (tests): returns the same length, delay compensated."""
    d = Denoiser()
    pad = np.zeros(1600, dtype=np.float32)
    out = d.process(np.concatenate([audio.astype(np.float32), pad]))
    delay = delay_samples()
    out = out[delay:delay + len(audio)]
    d.close()
    return np.pad(out, (0, max(0, len(audio) - len(out))))


def delay_samples() -> int:
    """Total delay at 16 kHz: two FIR filters (31 samples each at 48 kHz) + RNNoise's own 10 ms
    (overlap-add) + 10 ms of frame buffering = ~21 ms (measured: 341 samples)."""
    return int(round((2 * 31 + 2 * RN_FRAME) / UP))
