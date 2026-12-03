"""9.2: Silero VAD (v6, 16 kHz) in plain numpy, so the app doesn't need torch (~500 MB).

Same network and weights as the silero_vad package's JIT model (`silero_vad_16k.safetensors`, shipped
in that package): an STFT as a fixed conv (256-sample window, hop 128, reflect-padded by 64), four
conv+ReLU blocks (129->128, 128->64 /2, 64->64 /2, 64->128), an LSTM cell (128), then ReLU, a 1x1 conv and
a sigmoid. Each call takes 512 samples plus the last 64 samples of the previous call as context, exactly
like the package's wrapper. tests/round9_test.py (`vad`) compares it with the torch model when torch is
installed. The weights file is found without importing silero_vad (its __init__ imports torch).
"""

import json
import struct
import sys
from pathlib import Path

import numpy as np

SR = 16000
CHUNK = 512
CONTEXT = 64
WEIGHTS = "silero_vad_16k.safetensors"


def weights_path() -> Path:
    """silero_vad/data/silero_vad_16k.safetensors, found on sys.path without importing the package
    (no import machinery either, so test stubs and import blockers for silero_vad don't matter)."""
    for d in sys.path:
        p = Path(d or ".") / "silero_vad" / "data" / WEIGHTS
        if p.is_file():
            return p
    raise RuntimeError(f"the VAD weights ({WEIGHTS} from the silero_vad package) weren't found")


def load_safetensors(path) -> dict:
    """A minimal safetensors reader (F32 only, which is all this file holds)."""
    raw = Path(path).read_bytes()
    n = struct.unpack("<Q", raw[:8])[0]
    header = json.loads(raw[8:8 + n])
    base = 8 + n
    out = {}
    for name, meta in header.items():
        if name == "__metadata__":
            continue
        if meta["dtype"] != "F32":
            raise ValueError(f"{name}: unsupported dtype {meta['dtype']}")
        a, b = meta["data_offsets"]
        out[name] = np.frombuffer(raw[base + a:base + b], dtype="<f4").reshape(meta["shape"]).copy()
    return out


def _conv1d(x, w, b, stride=1, pad=1):
    """x (C_in, L), w (C_out, C_in, K) -> (C_out, L_out)."""
    k = w.shape[2]
    if pad:
        x = np.pad(x, ((0, 0), (pad, pad)))
    n = (x.shape[1] - k) // stride + 1
    cols = np.stack([x[:, i * stride:i * stride + k] for i in range(n)], axis=0)   # (n, C_in, K)
    return np.tensordot(cols, w, axes=([1, 2], [1, 2])).T + b[:, None]


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


class SileroVAD:
    """Drop-in for silero_vad.load_silero_vad() as the app uses it: model(chunk, 16000) -> probability
    (a float), reset_states()."""

    def __init__(self, path=None):
        w = load_safetensors(path or weights_path())
        basis = w["stft_conv.weight"][:, 0, :]               # (258, 256)
        self.basis = basis.astype(np.float32)
        self.convs = [(w[f"conv{i}.weight"], w[f"conv{i}.bias"], s) for i, s in ((1, 1), (2, 2), (3, 2), (4, 1))]
        self.w_ih, self.w_hh = w["lstm_cell.weight_ih"], w["lstm_cell.weight_hh"]
        self.b = w["lstm_cell.bias_ih"] + w["lstm_cell.bias_hh"]
        self.fw, self.fb = w["final_conv.weight"][0, :, 0], float(w["final_conv.bias"][0])
        self.reset_states()

    def reset_states(self):
        self.h = np.zeros(128, np.float32)
        self.c = np.zeros(128, np.float32)
        self.context = np.zeros(CONTEXT, np.float32)

    def __call__(self, chunk, sr: int = SR) -> float:
        x = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if sr != SR or len(x) != CHUNK:
            raise ValueError(f"expected {CHUNK} samples at {SR} Hz, got {len(x)} at {sr}")
        x1 = np.concatenate([self.context, x])
        self.context = x1[-CONTEXT:].copy()
        xp = np.pad(x1, (0, 64), mode="reflect")
        frames = np.stack([xp[i:i + 256] for i in range(0, len(xp) - 256 + 1, 128)])   # (4, 256)
        spec = self.basis @ frames.T                        # (258, 4)
        feat = np.sqrt(spec[:129] ** 2 + spec[129:] ** 2)
        for w, b, s in self.convs:
            feat = np.maximum(_conv1d(feat, w, b, stride=s, pad=1), 0.0)
        v = feat[:, 0]
        g = self.w_ih @ v + self.w_hh @ self.h + self.b
        i, f, gg, o = np.split(g, 4)
        self.c = _sigmoid(f) * self.c + _sigmoid(i) * np.tanh(gg)
        self.h = (_sigmoid(o) * np.tanh(self.c)).astype(np.float32)
        self.c = self.c.astype(np.float32)
        return float(_sigmoid(self.fw @ np.maximum(self.h, 0.0) + self.fb))


def load_silero_vad() -> SileroVAD:
    return SileroVAD()
