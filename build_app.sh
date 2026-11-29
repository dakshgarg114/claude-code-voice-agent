#!/bin/bash
# Builds "CVA Dev.app" (CVA = Claude Code Voice Agent) in ./dist. The app runs the code in this folder
# with this folder's .venv, so keep the folder where it is (code edits take effect on the next launch).
# Run ./setup.sh first.
#
# It is separate from the release "CVA" app: own bundle id (local.cva-dev), own data dir
# (~/Library/Application Support/CVA Dev, copied once from "Voice Agent Dev" on its first launch) and own
# log file (~/Library/Logs/CVA Dev.log). Building does not launch it. The old "dist/Voice Agent Dev.app"
# is left alone; delete it yourself once CVA Dev works. macOS asks for the microphone again (new bundle id).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="CVA Dev"
BUNDLE_ID="local.cva-dev"
APP="$HERE/dist/$NAME.app"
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

cat > "$APP/Contents/MacOS/$NAME" <<EOF
#!/bin/bash
# Logs: ~/$LOG_REL
export VOICE_AGENT_DEV=1
cd "$HERE"
exec "$PY" "$HERE/app/main.py" >> "\$HOME/$LOG_REL" 2>&1
EOF
chmod +x "$APP/Contents/MacOS/$NAME"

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
echo "Built: $APP"
echo "Drag it to /Applications or the Dock, or run: open \"$APP\""
