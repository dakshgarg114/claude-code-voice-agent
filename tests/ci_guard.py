"""Run a test script with the heavy, model- and device-bound packages blocked (what CI promises not to use).

  python tests/ci_guard.py tests/test_units.py [args...]

Any import of torch, MLX, Parakeet, Kokoro, Silero, spaCy, transformers, sounddevice (audio devices) or
pywebview (GUI) raises ImportError, so a "light" test that starts needing them fails loudly here and in CI.
"""
import importlib.abc
import os
import runpy
import sys

BLOCKED = {"torch", "mlx", "mlx_audio", "mlx_metal", "parakeet_mlx", "silero_vad", "misaki", "kokoro", "spacy",
           "transformers", "sounddevice", "webview", "librosa", "numba"}


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} is blocked in CI tests (heavy/model/device/GUI package)")
        return None


sys.meta_path.insert(0, Blocker())
os.environ["CVA_CI"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
script = sys.argv[1]
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
runpy.run_path(script, run_name="__main__")
