#!/bin/bash
# Builds the self-contained release app, CVA (Claude Code Voice Agent):
#   dist/CVA.app           - runs on any Apple Silicon Mac with macOS 13+, from any folder; no repo,
#                            .venv or Homebrew needed. Bundles Python 3.12 (python-build-standalone),
#                            the pinned requirements.txt, spaCy en_core_web_sm, the app code, tts/,
#                            workspace-template/ and the Claude Code CLI that claude-agent-sdk ships.
#   dist/CVA.dmg           - the app plus an Applications link, for drag-installing on another Mac.
# Speech models are NOT bundled: the first-run setup wizard downloads them.
#
# Usage:  ./build_release.sh [--version X.Y.Z] [--no-dmg] [--no-check]
#   --version   CFBundleShortVersionString (default: $VERSION below, or the VERSION env var)
#   --no-dmg    build only the .app
#   --no-check  skip the import check of the bundled Python at the end
# Bump the version: edit DEFAULT_VERSION below (or pass --version 1.0.1). CFBundleVersion is the
# number of commits in the repo, so every build from a new commit gets a higher build number.
#
# Python comes from $PBS_PYTHON (a python-build-standalone install folder), else uv's managed
# CPython 3.12 (~/.local/share/uv/python, which is python-build-standalone), else it is downloaded
# into build/. Packages come from PyPI (pip's cache makes rebuilds fast). Nothing outside this repo is
# changed. The dev build (dist/CVA Dev.app) and the old pre-rename dist/Voice Agent*.{app,dmg} are never
# touched.
set -euo pipefail

DEFAULT_VERSION="1.0.0"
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
DIST="$HERE/dist"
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
"$PY" -m pip install -q --no-warn-script-location -r "$HERE/requirements.txt"
"$PY" -m pip install -q --no-warn-script-location --no-deps -r "$HERE/requirements-nodeps.txt"   # 5.3 RNNoise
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
cat > "$APP_STAGE/Contents/MacOS/$NAME" <<'EOF'
#!/bin/bash
# CVA (Claude Code Voice Agent) launcher, written by build_release.sh. Runs the bundled Python on the
# bundled app code. Log: ~/Library/Logs/CVA.log   Data: ~/Library/Application Support/CVA
APP_NAME="CVA"
CONTENTS="$(cd "$(dirname "$0")/.." && pwd -P)"
RES="$CONTENTS/Resources"
BUNDLE="$(dirname "$CONTENTS")"
LOG="$HOME/Library/Logs/$APP_NAME.log"
mkdir -p "$HOME/Library/Logs"

alert() {   # alert TITLE MESSAGE
  /usr/bin/osascript -e "display alert \"$1\" message \"$2\" as critical" >/dev/null 2>&1
}
if [ "$(/usr/sbin/sysctl -n hw.optional.arm64 2>/dev/null)" != "1" ]; then
  alert "CVA needs a Mac with Apple Silicon" \
        "It runs its speech models with MLX, which needs an M1 chip or newer. This Mac has an Intel processor."
  echo "$(date): not an Apple Silicon Mac ($(uname -m)), exiting" >> "$LOG"
  exit 1
fi
OS_MAJOR="$(/usr/bin/sw_vers -productVersion | cut -d. -f1)"
if [ "${OS_MAJOR:-0}" -lt 13 ]; then
  alert "CVA needs macOS 13 or newer" "This Mac runs macOS $(/usr/bin/sw_vers -productVersion)."
  exit 1
fi

# Files copied from a downloaded DMG keep the quarantine flag; once the user has opened the app,
# clear it inside the bundle so the bundled Python libraries and Claude Code CLI load without prompts.
if /usr/bin/xattr -p com.apple.quarantine "$RES/python/bin/python3.12" >/dev/null 2>&1; then
  /usr/bin/xattr -dr com.apple.quarantine "$BUNDLE" 2>/dev/null || true
fi

unset PYTHONHOME PYTHONPATH PYTHONSTARTUP PYTHONEXECUTABLE VIRTUAL_ENV __PYVENV_LAUNCHER__
export PYTHONNOUSERSITE=1
# bytecode caches go to ~/Library/Caches, never into the (signed) bundle
export PYTHONPYCACHEPREFIX="$HOME/Library/Caches/$APP_NAME/pycache"
export NUMBA_CACHE_DIR="$HOME/Library/Caches/$APP_NAME/numba"     # librosa's JIT cache
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
cd "$HOME" || cd /
echo "$(date): starting $BUNDLE" >> "$LOG"
exec "$RES/python/bin/python3.12" "$RES/app/main.py" >> "$LOG" 2>&1
EOF
chmod +x "$APP_STAGE/Contents/MacOS/$NAME"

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
        "agent_runner", "labels", "usage", "schedules", "aec", "denoise",
        "voice", "workspace", "voice_agent", "webview", "claude_agent_sdk", "mlx.core", "parakeet_mlx",
        "mlx_audio.tts.models.kokoro", "misaki.en", "spacy", "en_core_web_sm", "silero_vad", "torch",
        "sounddevice", "soundfile", "huggingface_hub", "mcp", "AppKit", "WebKit", "certifi"]
bad = []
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
print("\n".join(bad) if bad else f"all {len(mods)} imports OK, identity {paths.APP_NAME} {paths.APP_VERSION}")
sys.exit(1 if bad else 0)
' "$RES")
  rm -rf "$CHECK_HOME"
  find "$APP_STAGE" -name __pycache__ -prune -exec rm -rf {} +
fi

# ---- 7. sign, then move into dist/ -------------------------------------------------------------
step "Ad-hoc code signing"
xattr -cr "$APP_STAGE"
codesign --force --deep --sign - "$APP_STAGE"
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
