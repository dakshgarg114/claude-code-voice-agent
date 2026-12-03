"""9.2: a tiny stand-in for librosa, used only when the real librosa isn't installed (the release app).

parakeet-mlx imports librosa for one thing: `librosa.filters.mel(sr, n_fft, n_mels, fmin, fmax,
norm="slaney")` when it builds its mel filterbank. Real librosa pulls in numba + llvmlite (~150 MB) and
scikit-learn. This package implements just that function in numpy, with librosa's exact formulas
(Slaney mel scale, slaney area normalisation); tests/round9_test.py (`shim`) compares the two.
voice_agent.Transcriber puts app/shims on sys.path only when `import librosa` would fail.
"""
from . import filters  # noqa: F401

__version__ = "0.0-cva-shim"
