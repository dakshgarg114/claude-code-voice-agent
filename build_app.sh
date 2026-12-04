#!/bin/bash
# Builds "CVA Dev.app" (CVA = Claude Code Voice Agent) in ./dist. The app runs the code in this folder
# with this folder's .venv, so keep the folder where it is (code edits take effect on the next launch).
# Run ./setup.sh first.
#
# It is separate from the release "CVA" app: own bundle id (local.cva-dev), own data dir
# (~/Library/Application Support/CVA Dev, copied once from "Voice Agent Dev" on its first launch) and own
# log file (~/Library/Logs/CVA Dev.log). Building does not launch it. The old "dist/Voice Agent Dev.app"
# is left alone; delete it yourself once CVA Dev works. macOS asks for the microphone again (new bundle id).
#
# Usage: ./build_app.sh [--out DIR]   (default dist/; test builds go to build/...)
# 5.11: Contents/MacOS/"CVA Dev" is a native launcher (native/launcher.c) that embeds the venv's Python,
# so macOS asks for the microphone, Accessibility etc. for "CVA Dev", not for "python3.12".
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="CVA Dev"
BUNDLE_ID="local.cva-dev"
OUT_DIR="$HERE/dist"
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT_DIR="${2:?--out needs a folder}"; shift 2 ;;
    --out=*) OUT_DIR="${1#*=}"; shift ;;
    *) echo "Unknown option: $1"; exit 2 ;;
  esac
done
case "$OUT_DIR" in /*) ;; *) OUT_DIR="$PWD/$OUT_DIR" ;; esac
APP="$OUT_DIR/$NAME.app"
PY="$HERE/.venv/bin/python"
LOG_REL="Library/Logs/$NAME.log"

if [ ! -x "$PY" ]; then
  echo "No .venv found. Run ./setup.sh first."
  exit 1
fi

"$PY" "$HERE/app/make_icon.py"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$HERE/app/icon.icns" "$APP/Contents/Resources/AppIcon.icns"

BASE="$("$PY" -c 'import sys; print(sys.base_prefix)')"
if [ ! -f "$BASE/lib/libpython3.12.dylib" ] || [ ! -d "$BASE/include/python3.12" ]; then
  echo "The venv's base Python ($BASE) has no libpython3.12.dylib/headers; can't build the native launcher."
  exit 1
fi
clang -O2 -Wall -I"$BASE/include/python3.12" "$HERE/native/launcher.c" -L"$BASE/lib" -lpython3.12 \
  -Wl,-rpath,"$BASE/lib" -o "$APP/Contents/MacOS/$NAME"
cat > "$APP/Contents/Resources/launcher.cfg" <<EOF
# CVA Dev native launcher config (native/launcher.c). Logs: ~/$LOG_REL
executable=$PY
script=$HERE/app/main.py
cwd=$HERE
log=$LOG_REL
env=VOICE_AGENT_DEV=1
EOF

cat > "$APP/Contents/Info.plist" <<EOF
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
  <key>CFBundleShortVersionString</key><string>0.4</string>
  <key>CFBundleVersion</key><string>4</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>$NAME (Claude Code Voice Agent) listens to you so you can talk to Claude Code.</string>
</dict>
</plist>
EOF

plutil -lint "$APP/Contents/Info.plist" >/dev/null
# Sign with the bundle id, so macOS keys the permissions on "CVA Dev" (local.cva-dev). With the stable
# self-signed "CVA Code Signing" certificate (login keychain) permissions survive rebuilds; else ad-hoc.
SIGN_ID="${CVA_SIGN_IDENTITY:-CVA Code Signing}"
security find-identity -p codesigning 2>/dev/null | grep -q "\"$SIGN_ID\"" || SIGN_ID="-"
codesign --force --sign "$SIGN_ID" --identifier "$BUNDLE_ID" "$APP" >/dev/null
echo "Built: $APP"
echo "Drag it to /Applications or the Dock, or run: open \"$APP\""
