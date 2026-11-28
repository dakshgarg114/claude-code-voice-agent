#!/bin/bash
# Builds "Voice Agent.app" in ./dist. The app runs the code in this folder with this folder's .venv,
# so keep the folder where it is (edits to the code take effect on the next launch).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HERE/dist/Voice Agent.app"
PY="$HERE/.venv/bin/python"

"$PY" "$HERE/app/make_icon.py"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$HERE/app/icon.icns" "$APP/Contents/Resources/AppIcon.icns"

cat > "$APP/Contents/MacOS/Voice Agent" <<EOF
#!/bin/bash
# Logs: ~/Library/Logs/Voice Agent.log
exec "$PY" "$HERE/app/main.py" >> "\$HOME/Library/Logs/Voice Agent.log" 2>&1
EOF
chmod +x "$APP/Contents/MacOS/Voice Agent"

cat > "$APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Voice Agent</string>
  <key>CFBundleDisplayName</key><string>Voice Agent</string>
  <key>CFBundleIdentifier</key><string>local.research.voice-agent</string>
  <key>CFBundleExecutable</key><string>Voice Agent</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Voice Agent listens to you so you can talk to Claude Code.</string>
</dict>
</plist>
EOF

echo "Built: $APP"
echo "Drag it to /Applications or the Dock, or run: open \"$APP\""
