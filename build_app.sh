#!/bin/bash
# Builds "Voice Agent Dev.app" in ./dist. The app runs the code in this folder with this folder's .venv,
# so keep the folder where it is (code edits take effect on the next launch). Run ./setup.sh first.
#
# It is separate from the everyday "Voice Agent" app: own bundle id (local.research.voice-agent-dev),
# own data dir (~/Library/Application Support/Voice Agent Dev) and own log file
# (~/Library/Logs/Voice Agent Dev.log). Building does not launch it.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="Voice Agent Dev"
BUNDLE_ID="local.research.voice-agent-dev"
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
  <key>CFBundleShortVersionString</key><string>0.3</string>
  <key>CFBundleVersion</key><string>3</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>$NAME listens to you so you can talk to Claude Code.</string>
</dict>
</plist>
EOF

plutil -lint "$APP/Contents/Info.plist" >/dev/null
echo "Built: $APP"
echo "Drag it to /Applications or the Dock, or run: open \"$APP\""
