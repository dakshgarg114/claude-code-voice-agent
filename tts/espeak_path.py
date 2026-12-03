"""9.2: espeak-ng keeps its data path in a 160-byte buffer, and appends "/espeak-ng-data" to it while
checking. When CVA lives in a deep folder (a build folder, or ~/some/long/path/CVA.app) the bundled
data path is longer than that, espeak silently falls back to the path it was compiled with and exits
the process ("Error processing file '/Users/runner/.../phontab'"). misaki uses espeak for English words
it doesn't know. `ensure_short()` copies the (English-only, ~5 MB) data to ~/Library/Caches/CVA when
the path is too long and points phonemizer at the copy. Call it after misaki.espeak is imported (that
import sets the long path) and before the first EspeakFallback is created."""

import os
import shutil
from pathlib import Path

MAX_LEN = 120          # + "/espeak-ng-data" (15) must stay well under espeak's 160


def ensure_short(cache_root=None) -> str | None:
    """Returns the data path phonemizer will use (None if espeakng_loader isn't installed)."""
    try:
        import espeakng_loader
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
    except ImportError:
        return None
    src = Path(espeakng_loader.get_data_path()).resolve()
    if len(str(src)) <= MAX_LEN:
        EspeakWrapper.set_data_path(str(src))
        return str(src)
    root = Path(cache_root or Path.home() / "Library" / "Caches" / "CVA").resolve()
    stamp = f"{sum(f.stat().st_size for f in src.rglob('*') if f.is_file())}"
    dst = root / "espeak-ng-data"
    if len(str(dst)) > 140:            # even the cache path is too long (a very long home folder name)
        import tempfile
        dst = Path(tempfile.gettempdir()).resolve() / "cva-espeak-ng-data"
    marker = dst / ".cva-source"
    if not (marker.exists() and marker.read_text() == f"{src}\n{stamp}"):
        tmp = dst.with_name(dst.name + f".tmp{os.getpid()}")
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(src, tmp)
        (tmp / ".cva-source").write_text(f"{src}\n{stamp}")
        shutil.rmtree(dst, ignore_errors=True)
        os.replace(tmp, dst)
    EspeakWrapper.set_data_path(str(dst))
    return str(dst)
