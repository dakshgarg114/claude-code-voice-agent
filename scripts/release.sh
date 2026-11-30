#!/bin/bash
# CVA release script (5.12): build the release app, then optionally install it on this Mac and/or on
# another Mac over SSH.
#
# Usage:
#   scripts/release.sh [--version X.Y.Z] [--out DIR] [--dmg]              build only (default: dist/);
#                                                     --dmg also writes CVA.app.zip + SHA256SUMS.txt (release assets)
#   scripts/release.sh --install /Applications                          build, then install here
#   scripts/release.sh --remote user@host.local [--remote-dir /Applications]   build, copy, install there
#   scripts/release.sh --app path/to/CVA.app --install DIR              install an existing build
#   scripts/release.sh ... --dry-run                                    print what would happen
#
# Installing (here or remotely) is quit-and-replace:
#   1. if CVA is running FROM THAT FOLDER, it is asked to quit (and stopped after 20 s);
#      a CVA running from anywhere else is left alone;
#   2. the old bundle is moved to ~/Library/Caches/CVA/app-backups/CVA-<old version>-<time>.app
#      (the last 3 backups are kept);
#   3. the new bundle is copied in with ditto (keeps the code signature), and the quarantine flag cleared;
#   4. --open launches it again afterwards.
# User data is never touched: settings, chats, vocabulary, recordings and helpers live in
# ~/Library/Application Support/CVA, outside the bundle. Helpers keep running across the swap (4.3).
#
# --remote copies the app as a zip with scp and runs this same script there (--app ... --install ...),
# so the remote Mac needs nothing but SSH access (Remote Login) and macOS 13+ on Apple silicon.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VERSION=""
OUT_DIR=""
APP_IN=""
INSTALL_DIR=""
REMOTE=""
REMOTE_DIR="/Applications"
DO_OPEN=0
DRY=0
DMG=0
KEEP_BACKUPS=3

while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="${2:?}"; shift 2 ;;
    --out) OUT_DIR="${2:?}"; shift 2 ;;
    --app) APP_IN="${2:?}"; shift 2 ;;
    --install) INSTALL_DIR="${2:?}"; shift 2 ;;
    --remote) REMOTE="${2:?}"; shift 2 ;;
    --remote-dir) REMOTE_DIR="${2:?}"; shift 2 ;;
    --open) DO_OPEN=1; shift ;;
    --dmg) DMG=1; shift ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)"; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$*"; }
run() {   # run CMD... (printed; skipped with --dry-run)
  printf '   $'; printf ' %q' "$@"; printf '\n'
  [ "$DRY" = 1 ] || "$@"
}
plist_get() { /usr/libexec/PlistBuddy -c "Print :$2" "$1/Contents/Info.plist" 2>/dev/null || echo "?"; }

# ---- 1. the app: an existing build, or build one -------------------------------------------------
if [ -n "$APP_IN" ]; then
  APP="$(cd "$(dirname "$APP_IN")" && pwd)/$(basename "$APP_IN")"
  [ -d "$APP" ] || { echo "No app at $APP_IN"; exit 1; }
else
  OUT="${OUT_DIR:-$HERE/dist}"
  args=(--out "$OUT")
  [ -n "$VERSION" ] && args+=(--version "$VERSION")
  [ "$DMG" = 1 ] || args+=(--no-dmg)
  step "Building the release app ($HERE/build_release.sh ${args[*]})"
  run "$HERE/build_release.sh" "${args[@]}"
  case "$OUT" in /*) ;; *) OUT="$PWD/$OUT" ;; esac
  APP="$OUT/CVA.app"
fi
NAME="$(basename "$APP" .app)"
if [ "$DRY" != 1 ]; then
  codesign --verify --deep --strict "$APP" || { echo "$APP: code signature check failed"; exit 1; }
fi
step "App: $APP (version $(plist_get "$APP" CFBundleShortVersionString), build $(plist_get "$APP" CFBundleVersion))"

# ---- 1b. release assets (7.3: what the in-app updater downloads) -----------------------------------
# With --dmg (a fresh build): CVA.app.zip (ditto, keeps the signature) and SHA256SUMS.txt next to CVA.dmg,
# with the asset names and the `shasum -a 256` line format app/updater.py expects.
if [ -z "$APP_IN" ] && [ "$DMG" = 1 ]; then
  step "Release assets: $NAME.app.zip and SHA256SUMS.txt in $(dirname "$APP")"
  run rm -f "$(dirname "$APP")/$NAME.app.zip"
  run /usr/bin/ditto -c -k --keepParent "$APP" "$(dirname "$APP")/$NAME.app.zip"
  if [ "$DRY" != 1 ]; then
    ( cd "$(dirname "$APP")" && shasum -a 256 "$NAME.dmg" "$NAME.app.zip" > SHA256SUMS.txt && cat SHA256SUMS.txt )
  fi
fi

# ---- 2. install here -----------------------------------------------------------------------------
install_here() {
  local dir="$1"
  case "$dir" in /*) ;; *) dir="$PWD/$dir" ;; esac
  local dest="$dir/$NAME.app"
  [ "$dest" = "$APP" ] && { echo "The build is already at $dest"; return 0; }
  step "Installing into $dir"
  [ -d "$dir" ] || run mkdir -p "$dir"
  # quit CVA only if it runs from this destination (the native launcher, or the old python launcher)
  local pids
  pids="$(pgrep -f "$dest/Contents/" 2>/dev/null || true)"
  if [ -n "$pids" ]; then
    echo "   $NAME is running from $dest (pid $(echo $pids | tr '\n' ' ')): asking it to quit"
    # "is running" never launches it; a normal quit lets CVA save its state (running chats, helpers)
    run /usr/bin/osascript -e "if application \"$dest\" is running then tell application \"$dest\" to quit" || true
    for _ in $(seq 1 20); do
      [ "$DRY" = 1 ] && break
      pgrep -f "$dest/Contents/" >/dev/null 2>&1 || break
      sleep 1
    done
    pids="$(pgrep -f "$dest/Contents/" 2>/dev/null || true)"
    if [ -n "$pids" ] && [ "$DRY" != 1 ]; then
      echo "   still running after 20 s: stopping it"
      kill $pids 2>/dev/null || true
      sleep 2
    fi
  else
    echo "   $NAME isn't running from $dest"
  fi
  if [ -d "$dest" ]; then
    local backups="$HOME/Library/Caches/$NAME/app-backups"
    local old_v
    old_v="$(plist_get "$dest" CFBundleShortVersionString)"
    run mkdir -p "$backups"
    local bk
    bk="$backups/$NAME-$old_v-$(date +%Y%m%d-%H%M%S).app"
    run mv "$dest" "$bk"
    [ "$DRY" = 1 ] || touch "$bk"   # 7.3: mv keeps the old install date, and the pruning sorts by time
    echo "   old version $old_v backed up in $backups"
    if [ "$DRY" != 1 ]; then   # keep the newest $KEEP_BACKUPS
      ls -1dt "$backups/$NAME-"*.app 2>/dev/null | tail -n +$((KEEP_BACKUPS + 1)) | while IFS= read -r old; do
        rm -rf "$old"
      done
    fi
  fi
  run /usr/bin/ditto "$APP" "$dest"
  run /usr/bin/xattr -dr com.apple.quarantine "$dest" || true
  if [ "$DRY" != 1 ]; then
    codesign --verify --deep --strict "$dest" && echo "   installed $dest (signature OK)"
  fi
  echo "   your data in ~/Library/Application Support/$NAME was not touched"
  if [ "$DO_OPEN" = 1 ]; then run /usr/bin/open "$dest"; fi
}

[ -n "$INSTALL_DIR" ] && install_here "$INSTALL_DIR"

# ---- 3. install on another Mac over SSH ----------------------------------------------------------
if [ -n "$REMOTE" ]; then
  step "Installing on $REMOTE (into $REMOTE_DIR)"
  ZIP="$(mktemp -d)/$NAME.zip"
  run /usr/bin/ditto -c -k --keepParent "$APP" "$ZIP"
  RTMP="/tmp/cva-release-$$"
  run ssh "$REMOTE" "mkdir -p $RTMP"
  run scp -q "$ZIP" "$HERE/scripts/release.sh" "$REMOTE:$RTMP/"
  open_flag=""
  [ "$DO_OPEN" = 1 ] && open_flag="--open"
  run ssh "$REMOTE" "cd $RTMP && /usr/bin/ditto -x -k $NAME.zip . && bash release.sh --app $RTMP/$NAME.app --install '$REMOTE_DIR' $open_flag; rm -rf $RTMP"
  [ "$DRY" = 1 ] || rm -f "$ZIP"
fi

step "Done"
