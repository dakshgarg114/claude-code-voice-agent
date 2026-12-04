#!/bin/bash
# Builds the self-contained release app, CVA (Claude Code Voice Agent):
#   dist/CVA.app           - runs on any Apple Silicon Mac with macOS 13+, from any folder; no repo,
#                            .venv or Homebrew needed. Bundles Python 3.12 (python-build-standalone),
#                            the pinned requirements.txt, spaCy en_core_web_sm, the app code, tts/,
#                            workspace-template/ and the Claude Code CLI that claude-agent-sdk ships.
#   dist/CVA.dmg           - the app plus an Applications link, for drag-installing on another Mac.
# Speech models are NOT bundled: the first-run setup wizard downloads them.
#
# Usage:  ./build_release.sh [--version X.Y.Z] [--no-dmg] [--no-check] [--out DIR]
#   --version   CFBundleShortVersionString (default: $VERSION below, or the VERSION env var)
#   --no-dmg    build only the .app
#   --no-check  skip the import check of the bundled Python at the end
#   --out DIR   write CVA.app / CVA.dmg to DIR instead of dist/ (test builds go to build/...)
# Bump the version: edit DEFAULT_VERSION below (or pass --version 1.0.1). CFBundleVersion is the
# number of commits in the repo, so every build from a new commit gets a higher build number.
#
# Python comes from $PBS_PYTHON (a python-build-standalone install folder), else uv's managed
# CPython 3.12 (~/.local/share/uv/python, which is python-build-standalone), else it is downloaded
# into build/. Packages come from PyPI (pip's cache makes rebuilds fast). Nothing outside this repo is
# changed. The dev build (dist/CVA Dev.app) and the old pre-rename dist/Voice Agent*.{app,dmg} are never
# touched.
set -euo pipefail

DEFAULT_VERSION="1.7.0"
HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="CVA"
BUNDLE_ID="local.cva"
VERSION="${VERSION:-$DEFAULT_VERSION}"
DO_DMG=1
DO_CHECK=1
PBS_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20260510/cpython-3.12.13%2B20260510-aarch64-apple-darwin-install_only_stripped.tar.gz"
SPACY_MODEL_URL="https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"

while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="${2:?--version needs X.Y.Z}"; shift 2 ;;
    --version=*) VERSION="${1#*=}"; shift ;;
    --no-dmg) DO_DMG=0; shift ;;
    --no-check) DO_CHECK=0; shift ;;
    --out) OUT_DIR="${2:?--out needs a folder}"; shift 2 ;;
    --out=*) OUT_DIR="${1#*=}"; shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)"; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$*"; }
# (hw.optional.arm64, not uname -m: a shell running under Rosetta reports x86_64 on Apple Silicon)
[ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ] || { echo "Build on an Apple Silicon Mac (the app is arm64 only)."; exit 1; }

BUILD="$HERE/build/release"
STAGE="$BUILD/stage"
APP_STAGE="$STAGE/$NAME.app"
RES="$APP_STAGE/Contents/Resources"
PY_DIR="$RES/python"
PY="$PY_DIR/bin/python3.12"
DIST="${OUT_DIR:-$HERE/dist}"
case "$DIST" in /*) ;; *) DIST="$PWD/$DIST" ;; esac
APP="$DIST/$NAME.app"
DMG="$DIST/$NAME.dmg"
BUILD_NUMBER="$(git -C "$HERE" rev-list --count HEAD 2>/dev/null || echo 1)"
GIT_REV="$(git -C "$HERE" rev-parse --short HEAD 2>/dev/null || echo unknown)"
mkdir -p "$BUILD" "$DIST"

# ---- 1. standalone Python ----------------------------------------------------------------------
find_pbs() {
  local c
  if [ -n "${PBS_PYTHON:-}" ]; then echo "$PBS_PYTHON"; return 0; fi
  for c in "$HOME"/.local/share/uv/python/cpython-3.12.*-macos-aarch64-none; do
    [ -L "$c" ] && continue
    [ -x "$c/bin/python3.12" ] && { echo "$c"; return 0; }
  done
  if [ -x "$BUILD/pbs/python/bin/python3.12" ]; then echo "$BUILD/pbs/python"; return 0; fi
  step "Downloading python-build-standalone 3.12.13 into build/release/pbs" >&2
  rm -rf "$BUILD/pbs"; mkdir -p "$BUILD/pbs"
  curl -fL --retry 3 -o "$BUILD/pbs/python.tar.gz" "$PBS_URL" >&2
  tar -xzf "$BUILD/pbs/python.tar.gz" -C "$BUILD/pbs"
  echo "$BUILD/pbs/python"
}

PBS="$(find_pbs)"
"$PBS/bin/python3.12" -c 'import sys; assert sys.version_info[:2] == (3, 12)' \
  || { echo "$PBS is not Python 3.12"; exit 1; }
step "Python: $PBS ($("$PBS/bin/python3.12" --version))"

rm -rf "$STAGE"
mkdir -p "$APP_STAGE/Contents/MacOS" "$RES"
cp -R "$PBS" "$PY_DIR"
rm -f "$PY_DIR/lib/python3.12/EXTERNALLY-MANAGED"     # uv marks its Pythons; this copy is ours

# ---- 2. packages -------------------------------------------------------------------------------
step "Installing requirements.txt into the bundled Python (pip's cache makes this quick)"
export PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV
"$PY" -m pip --version >/dev/null 2>&1 || "$PY" -m ensurepip -q
# 9.2: --no-deps: requirements.txt is the complete pinned list, so declared-but-unused dependencies
# (torch, transformers, scipy, librosa/numba/llvmlite, ...) stay out of the bundle
"$PY" -m pip install -q --no-warn-script-location --no-deps -r "$HERE/requirements.txt"
"$PY" -m pip install -q --no-warn-script-location --no-deps -r "$HERE/requirements-nodeps.txt"   # RNNoise, Silero weights
"$PY" -m pip install -q --no-warn-script-location --no-deps "$SPACY_MODEL_URL"
CLI="$PY_DIR/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude"
[ -x "$CLI" ] || { echo "claude-agent-sdk didn't bring its Claude Code CLI ($CLI)"; exit 1; }
echo "Claude Code CLI: $("$CLI" --version 2>/dev/null || echo '?')"

# ---- 3. app code -------------------------------------------------------------------------------
step "Copying the app code, tts/ and workspace-template/"
copy_tree() {   # copy_tree SRC DST: without caches, venvs, logs or scratch audio
  rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '.venv' --exclude '.DS_Store' \
    --exclude '*.log' --exclude '*.wav' --exclude 'server_stderr.log' "$1/" "$2/"
}
copy_tree "$HERE/app" "$RES/app"
copy_tree "$HERE/tts" "$RES/tts"
copy_tree "$HERE/workspace-template" "$RES/workspace-template"
cp "$HERE/voice_agent.py" "$HERE/requirements.txt" "$RES/"
rm -f "$RES/app/make_icon.py"
echo "$VERSION" > "$RES/VERSION"
echo "$GIT_REV" > "$RES/GIT_REVISION"
cp "$HERE/app/icon.icns" "$RES/AppIcon.icns"

# ---- 4. strip ----------------------------------------------------------------------------------
step "Stripping caches, tests and unused parts"
SP="$PY_DIR/lib/python3.12/site-packages"
STD="$PY_DIR/lib/python3.12"
"$PY" -m pip uninstall -q -y pip >/dev/null 2>&1 || rm -rf "$SP"/pip "$SP"/pip-*.dist-info
# bin/: only the interpreter (pip's entry-point scripts have absolute shebangs into build/)
find "$PY_DIR/bin" -mindepth 1 ! -name 'python3.12' ! -name 'python3' ! -name 'python' -exec rm -rf {} +
# the standard library's tests, IDLE, Tk (pywebview uses WebKit) and ensurepip's bundled wheels
rm -rf "$STD/test" "$STD/idlelib" "$STD/tkinter" "$STD/turtledemo" "$STD/turtle.py" "$STD/ensurepip" \
       "$STD"/lib-dynload/_tkinter*.so "$STD"/config-3.12-darwin \
       "$PY_DIR"/lib/tcl* "$PY_DIR"/lib/tk* "$PY_DIR"/lib/itcl* "$PY_DIR"/lib/thread* \
       "$PY_DIR"/lib/libtcl* "$PY_DIR"/lib/libtk* "$PY_DIR/include" "$PY_DIR/share" "$PY_DIR/lib/pkgconfig"
# packages' own test suites (never imported at runtime), C/C++ headers and caches
find "$SP" -type d \( -name tests -o -name __pycache__ \) -prune -exec rm -rf {} +
find "$RES" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$RES" \( -name '*.pyc' -o -name '*.pyo' -o -name '.DS_Store' \) -delete
rm -rf "$SP/torch/include" "$SP/torch/share" "$SP"/*/include/pybind11 2>/dev/null || true
find "$SP" -name '*.a' -delete
# 9.2: type stubs, C headers and CMake files are never used at runtime
find "$SP" -name '*.pyi' -delete
rm -rf "$SP/mlx/include" "$SP/mlx/share" "$SP/mlx/lib/cmake" "$SP"/numpy/_core/include "$SP"/numpy/_core/lib/pkgconfig 2>/dev/null || true
# Silero VAD: app/vad_np.py reads only silero_vad_16k.safetensors (no JIT/ONNX models)
rm -f "$SP"/silero_vad/data/*.jit "$SP"/silero_vad/data/*.onnx
# espeak-ng (misaki's fallback for unknown English words): English only (en_dict + the shared phoneme data)
find "$SP/espeakng_loader/espeak-ng-data" -maxdepth 1 -name '*_dict' ! -name 'en_dict' -delete
# babel (csvw imports it; no locale is ever formatted): keep the root and English locale data
find "$SP/babel/locale-data" -name '*.dat' ! -name 'root.dat' ! -name 'en.dat' ! -name 'en_*.dat' -delete
# RNNoise: only its library is loaded (app/denoise.py, ctypes)
rm -f "$SP"/pyrnnoise/cli.py

# a pip-recorded absolute path must not leak into the bundle (the build folder is inside the repo)
LEAKS="$(grep -rIl "$HERE" "$APP_STAGE" 2>/dev/null || true)"
if [ -n "$LEAKS" ]; then
  echo "Removing build-path references from:"; echo "$LEAKS"
  echo "$LEAKS" | while IFS= read -r f; do
    case "$f" in
      */direct_url.json|*/RECORD|*/INSTALLER) rm -f "$f" ;;
      *) sed -i '' "s#$HERE#/build#g" "$f" ;;
    esac
  done
fi

# ---- 5. launcher + Info.plist ------------------------------------------------------------------
step "Writing the launcher and Info.plist"
# 5.11: a native launcher that embeds the bundled Python, so macOS attributes the microphone,
# Accessibility, Automation and Screen Recording permissions to CVA (local.cva), not to "python3.12".
# libpython's install name is made bundle-relative first (it came from the build machine's Python).
install_name_tool -id @rpath/libpython3.12.dylib "$PY_DIR/lib/libpython3.12.dylib"
clang -O2 -Wall -mmacosx-version-min=13.0 -arch arm64 -I"$PBS/include/python3.12" "$HERE/native/launcher.c" \
  -L"$PY_DIR/lib" -lpython3.12 -Wl,-rpath,@executable_path/../Resources/python/lib \
  -o "$APP_STAGE/Contents/MacOS/$NAME"
cat > "$RES/launcher.cfg" <<'EOF'
# CVA native launcher config (native/launcher.c). @RES = Contents/Resources, @HOME = $HOME.
# Log: ~/Library/Logs/CVA.log   Data: ~/Library/Application Support/CVA
executable=@RES/python/bin/python3.12
home=@RES/python
script=@RES/app/main.py
cwd=@HOME
log=Library/Logs/CVA.log
checks=1
# bytecode caches go to ~/Library/Caches, never into the (signed) bundle
env=PYTHONPYCACHEPREFIX=@HOME/Library/Caches/CVA/pycache
env=NUMBA_CACHE_DIR=@HOME/Library/Caches/CVA/numba
envappend=PATH=:/opt/homebrew/bin:/usr/local/bin:@HOME/.local/bin
EOF

cat > "$APP_STAGE/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleExecutable</key><string>$NAME</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$BUILD_NUMBER</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
  <key>LSRequiresNativeExecution</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>$NAME (Claude Code Voice Agent) listens to you so you can talk to Claude Code.</string>
  <key>NSHumanReadableCopyright</key><string>Source: github.com/dakshgarg114/claude-code-voice-agent ($GIT_REV)</string>
</dict>
</plist>
EOF
plutil -lint "$APP_STAGE/Contents/Info.plist" >/dev/null

# ---- 6. check imports with the bundled Python (clean env, outside the repo) ---------------------
if [ "$DO_CHECK" = 1 ]; then
  step "Import check with the bundled Python"
  CHECK_HOME="$(mktemp -d)"      # a throwaway HOME: the check leaves nothing in ~/Library
  (cd /tmp && env -i HOME="$CHECK_HOME" PATH=/usr/bin:/bin HF_HUB_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 \
     KOKORO_MUTE=1 "$PY" -I -B -c '
import sys
sys.path[:0] = [sys.argv[1] + "/app", sys.argv[1]]
import importlib
mods = ["paths", "engine", "app_info", "setup_wizard", "orchestrator", "app_tools", "library", "web_server",
        "agent_runner", "labels", "usage", "schedules", "aec", "denoise", "echo_guard",
        "voice", "workspace", "voice_agent", "webview", "claude_agent_sdk", "mlx.core", "parakeet_mlx",
        "mlx_audio.tts.models.kokoro", "misaki.en", "misaki.espeak", "spacy", "en_core_web_sm", "vad_np",
        "csvw", "segments", "webview.platforms.cocoa", "uvicorn", "starlette",
        "sounddevice", "soundfile", "huggingface_hub", "mcp", "AppKit", "WebKit", "certifi"]
bad = []
import voice_agent
voice_agent._librosa_fallback()      # 9.2: parakeet_mlx gets the numpy librosa shim (app/shims), as at runtime
for m in mods:
    try:
        importlib.import_module(m)
    except Exception as e:
        bad.append(f"{m}: {type(e).__name__}: {e}")
import paths
assert paths.IN_BUNDLE and paths.RELEASE and paths.APP_NAME == "CVA", paths.ROOT
assert paths.claude_cli(), "no bundled claude CLI"
import denoise
if not denoise.available():
    bad.append(f"denoise: RNNoise library unavailable: {denoise.error()}")
# 9.2: no torch/scipy/librosa in the bundle; the numpy VAD, the librosa shim and espeak (English) work
from pathlib import Path
sps = [Path(p) for p in sys.path if p.endswith("site-packages")]
for gone in ("torch", "scipy", "librosa", "numba", "llvmlite", "transformers", "sklearn"):
    if any((sp / gone).exists() for sp in sps):
        bad.append(f"{gone} is in the bundle (9.2 leaves it out)")
try:
    import numpy as np, vad_np, voice_agent
    vad = vad_np.load_silero_vad()
    vad(np.zeros(512, np.float32))
    voice_agent._librosa_fallback()
    from parakeet_mlx.audio import PreprocessArgs   # imports librosa (the shim) and builds a filter bank
    import librosa
    assert librosa.__version__.endswith("cva-shim"), librosa.__file__
    from misaki import espeak
    sys.path.insert(0, sys.argv[1] + "/tts")
    import espeak_path
    espeak_path.ensure_short()      # the build folder path is too long for espeak; the copy is in $HOME
    ph = espeak.EspeakFallback(british=False)
    import misaki.en as men
    g = men.G2P(trf=False, british=False, fallback=ph)
    assert g("Zxqwerty Kubernetes")[0].strip(), "espeak fallback gave nothing"
except Exception as e:
    bad.append(f"9.2 runtime check: {type(e).__name__}: {e}")
try:   # 10.3: the Whisper backend imports without numba/scipy (timing stub) and its tokenizer loads offline
    import stt_models
    stt_models._whisper_timing_stub()
    T = stt_models._whisper_module()
    from mlx_whisper.tokenizer import get_tokenizer
    assert get_tokenizer(multilingual=False).encode(" hello"), "whisper tokenizer"
    assert stt_models.make_backend("mlx-community/whisper-small.en-mlx").family == "whisper"
except Exception as e:
    bad.append(f"10.3 whisper check: {type(e).__name__}: {e}")
print("\n".join(bad) if bad else f"all {len(mods)} imports OK, identity {paths.APP_NAME} {paths.APP_VERSION}")
sys.exit(1 if bad else 0)
' "$RES")
  rm -rf "$CHECK_HOME"
  find "$APP_STAGE" -name __pycache__ -prune -exec rm -rf {} +
fi

# ---- 7. sign, then move into dist/ -------------------------------------------------------------
# A stable signing identity keeps macOS permissions (Screen Recording, Accessibility, mic) across updates:
# with ad-hoc signing every build is a "new app" to macOS. The identity is a self-signed certificate in the
# builder's login keychain (never in the repo). Override with CVA_SIGN_IDENTITY; falls back to ad-hoc.
SIGN_ID="${CVA_SIGN_IDENTITY:-CVA Code Signing}"
if security find-identity -p codesigning 2>/dev/null | grep -q "\"$SIGN_ID\""; then
  step "Code signing with \"$SIGN_ID\""
else
  step "Ad-hoc code signing (no \"$SIGN_ID\" certificate in the keychain; permissions won't survive updates)"
  SIGN_ID="-"
fi
xattr -cr "$APP_STAGE"
codesign --force --deep --sign "$SIGN_ID" "$APP_STAGE"
codesign --verify --deep --strict --verbose=1 "$APP_STAGE"

rm -rf "$APP"          # only "CVA.app"; "CVA Dev.app" and the old "Voice Agent*.app" are never touched
mv "$APP_STAGE" "$APP"
codesign --verify --deep --strict "$APP"
step "Built: $APP ($(du -sh "$APP" | cut -f1), version $VERSION build $BUILD_NUMBER)"

# ---- 8. DMG ------------------------------------------------------------------------------------
if [ "$DO_DMG" = 1 ]; then
  step "Making $NAME.dmg"
  DMG_SRC="$BUILD/dmg"
  rm -rf "$DMG_SRC" "$DMG"
  mkdir -p "$DMG_SRC"
  ditto "$APP" "$DMG_SRC/$NAME.app"
  ln -s /Applications "$DMG_SRC/Applications"
  hdiutil create -quiet -volname "$NAME" -srcfolder "$DMG_SRC" -fs HFS+ -format UDZO \
    -imagekey zlib-level=9 -ov "$DMG"
  rm -rf "$DMG_SRC"
  hdiutil verify -quiet "$DMG"
  step "Built: $DMG ($(du -sh "$DMG" | cut -f1))"
fi
