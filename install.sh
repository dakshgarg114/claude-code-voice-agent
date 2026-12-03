#!/usr/bin/env bash
# CVA (Claude Code Voice Agent) installer for macOS.
#
#   curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash
#
# Options go after `bash -s --`, for example:
#   curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash -s -- --version 1.4.0
#
# What it does: checks for macOS 13+ on Apple silicon, finds the latest release (GitHub API), downloads
# CVA.app.zip and SHA256SUMS.txt into a temp folder, verifies the checksum, checks the app inside (bundle id,
# version, code signature), asks a running CVA to quit, backs up the installed CVA to
# ~/Library/Caches/CVA/app-backups/ (the newest 3 are kept), installs with ditto, clears the quarantine
# flag (files fetched with curl aren't quarantined anyway, so there's no "CVA Not Opened" dialog) and
# opens the app. Your chats and settings (~/Library/Application Support/CVA) are never touched, except by
# --uninstall --purge after you confirm. It never uses sudo.
#
# Testing hooks (environment variables): CVA_API_BASE (releases API, default the GitHub repo's),
# CVA_DOWNLOAD_BASE (releases download base, used when the API can't be reached), CVA_DEFAULT_DIR
# (default /Applications), CVA_QUIT_TIMEOUT (seconds to wait for CVA to quit, default 60),
# CVA_FAKE_ARCH / CVA_FAKE_MACOS (pretend to be another Mac, to test the checks).

set -euo pipefail

REPO="dakshgarg114/claude-code-voice-agent"
APP_NAME="CVA"
BUNDLE_ID="local.cva"
KEEP_BACKUPS=3
API_BASE="${CVA_API_BASE:-https://api.github.com/repos/$REPO/releases}"
DOWNLOAD_BASE="${CVA_DOWNLOAD_BASE:-https://github.com/$REPO/releases}"
DEFAULT_DIR="${CVA_DEFAULT_DIR:-/Applications}"
QUIT_TIMEOUT="${CVA_QUIT_TIMEOUT:-60}"

# ------------------------------------------------------------------------------------------- output
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  BOLD=$'\033[1m'; RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RESET=$'\033[0m'
else
  BOLD=""; RED=""; GREEN=""; YELLOW=""; RESET=""
fi
step() { printf '%s==>%s %s%s%s\n' "$GREEN" "$RESET" "$BOLD" "$*" "$RESET"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '%sWarning:%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
die()  { printf '%sError:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

usage() {
  cat <<EOF
CVA installer: installs or updates CVA (Claude Code Voice Agent) from GitHub releases.

Usage:
  curl -fsSL https://raw.githubusercontent.com/$REPO/main/install.sh | bash
  curl -fsSL https://raw.githubusercontent.com/$REPO/main/install.sh | bash -s -- [options]
  bash install.sh [options]

Options:
  --version X.Y.Z   install this release instead of the latest
  --dir DIR         install into DIR (default /Applications; ~/Applications if that isn't writable)
  --no-open         don't open CVA after installing
  --force           reinstall even if this version is already installed
  --uninstall       remove CVA (it asks a running CVA to quit first)
  --purge           with --uninstall: also delete your chats, settings, recordings, caches and logs
                    (asks y/N first)
  --yes             answer yes to the --purge question (for scripts)
  -h, --help        show this help

Your data lives in ~/Library/Application Support/$APP_NAME and is kept on install, update and a plain
--uninstall. Nothing here uses sudo.
EOF
}

# --------------------------------------------------------------------------------------- arguments
VERSION=""
DIR=""
DIR_GIVEN=0
DO_OPEN=1
FORCE=0
UNINSTALL=0
PURGE=0
YES=0
TMP=""

parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --version) [ $# -ge 2 ] || die "--version needs a version, like --version 1.4.0"; VERSION="${2#v}"; shift 2 ;;
      --version=*) VERSION="${1#--version=}"; VERSION="${VERSION#v}"; shift ;;
      --dir) [ $# -ge 2 ] || die "--dir needs a folder"; DIR="$2"; DIR_GIVEN=1; shift 2 ;;
      --dir=*) DIR="${1#--dir=}"; DIR_GIVEN=1; shift ;;
      --no-open) DO_OPEN=0; shift ;;
      --force) FORCE=1; shift ;;
      --uninstall) UNINSTALL=1; shift ;;
      --purge) PURGE=1; shift ;;
      --yes|-y) YES=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown option: $1 (see --help)" ;;
    esac
  done
  if [ -n "$VERSION" ] && ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    die "--version should look like 1.4.0 (got '$VERSION')"
  fi
  if [ "$PURGE" = 1 ] && [ "$UNINSTALL" = 0 ]; then
    die "--purge only works together with --uninstall"
  fi
  if [ -n "$DIR" ]; then
    # shellcheck disable=SC2088  # a literal "~/..." (quoted, so the shell didn't expand it)
    case "$DIR" in
      "~") DIR="$HOME" ;;
      "~/"*) DIR="$HOME/${DIR:2}" ;;
      /*) ;;
      *) DIR="$PWD/$DIR" ;;
    esac
    DIR="${DIR%/}"
    [ -n "$DIR" ] || DIR="/"
  fi
}

# ----------------------------------------------------------------------------------------- helpers
cleanup() { if [ -n "$TMP" ] && [ -d "$TMP" ]; then rm -rf "$TMP"; fi; }

check_mac() {
  local os arch ver major
  os="$(uname -s)"
  [ "$os" = "Darwin" ] || die "CVA is a macOS app. This computer runs $os."
  arch="${CVA_FAKE_ARCH:-}"
  if [ -z "$arch" ]; then
    # hw.optional.arm64 is 1 on Apple silicon even when this shell runs under Rosetta
    if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = "1" ]; then arch="arm64"; else arch="$(uname -m)"; fi
  fi
  [ "$arch" = "arm64" ] || die "CVA needs a Mac with Apple silicon (M1 or newer). This Mac is $arch (Intel), and CVA's on-device speech models (MLX) don't run on Intel Macs."
  ver="${CVA_FAKE_MACOS:-$(sw_vers -productVersion 2>/dev/null || echo 0)}"
  major="${ver%%.*}"
  [[ "$major" =~ ^[0-9]+$ ]] || major=0
  [ "$major" -ge 13 ] || die "CVA needs macOS 13 (Ventura) or newer. This Mac has macOS $ver. Update it in System Settings > General > Software Update."
  info "macOS $ver on Apple silicon"
}

plist_get() {  # plist_get <app> <key>: a string from the app's Info.plist, or nothing
  /usr/bin/plutil -extract "$2" raw -o - "$1/Contents/Info.plist" 2>/dev/null || true
}

# Release JSON -> "tag<TAB>v1.4.0" and "asset<TAB>name<TAB>url" lines. JavaScript for Automation ships
# with every macOS, so this needs no python or jq.
parse_release() {
  /usr/bin/osascript -l JavaScript -e '
    function run(argv) {
      ObjC.import("Foundation");
      var s = $.NSString.stringWithContentsOfFileEncodingError(argv[0], $.NSUTF8StringEncoding, null);
      var j;
      try { j = JSON.parse(ObjC.unwrap(s)); } catch (e) { return "error\tnot JSON"; }
      if (!j || typeof j !== "object") return "error\tnot a release";
      if (!j.tag_name) return "error\t" + (j.message || "no tag_name in the answer");
      var out = ["tag\t" + j.tag_name, "draft\t" + (j.draft ? 1 : 0), "prerelease\t" + (j.prerelease ? 1 : 0)];
      (j.assets || []).forEach(function (a) { out.push("asset\t" + a.name + "\t" + a.browser_download_url); });
      return out.join("\n");
    }' "$1" 2>/dev/null
}

fetch() {  # fetch <url> <file> [progress]: download, following redirects; non-zero on failure
  local args=(-fL --retry 2 --connect-timeout 15 -o "$2")
  if [ "${3:-}" = "progress" ] && [ -t 2 ]; then args+=(--progress-bar); else args+=(-sS); fi
  curl "${args[@]}" "$1"
}

running_pids() {  # pids of a CVA running from this bundle (its native launcher, python and children)
  pgrep -f "$1/Contents/" 2>/dev/null || true
}

quit_app() {  # quit_app <bundle>: ask a CVA running from <bundle> to quit, and wait for it
  local app="$1" pids waited=0
  pids="$(running_pids "$app")"
  [ -n "$pids" ] || return 0
  step "Asking $APP_NAME to quit"
  info "$APP_NAME is running from $app (pid $(echo "$pids" | tr '\n' ' ' | sed 's/ *$//'))."
  info "A normal quit saves your chats; helpers keep running in the background."
  # "is running" never launches the app; quit is the same as choosing Quit in its menu
  /usr/bin/osascript -e "if application \"$app\" is running then tell application \"$app\" to quit" >/dev/null 2>&1 || true
  while [ -n "$(running_pids "$app")" ]; do
    if [ "$waited" -ge "$QUIT_TIMEOUT" ]; then
      die "$APP_NAME didn't quit within $QUIT_TIMEOUT seconds (it may be waiting for you to answer something). Quit it yourself (CVA menu > Quit CVA) and run this again. Nothing was changed."
    fi
    if [ "$waited" -gt 0 ] && [ $((waited % 10)) -eq 0 ]; then info "still waiting for $APP_NAME to quit ($waited s)"; fi
    sleep 1
    waited=$((waited + 1))
  done
  info "$APP_NAME quit."
}

choose_dir() {
  if [ "$DIR_GIVEN" = 1 ]; then
    mkdir -p "$DIR" 2>/dev/null || die "Can't create $DIR."
    [ -w "$DIR" ] || die "$DIR isn't writable by you. Pick another folder with --dir (this installer never uses sudo)."
    return
  fi
  DIR="$DEFAULT_DIR"
  if [ -d "$DIR" ] && [ -w "$DIR" ]; then return; fi
  warn "$DIR isn't writable by you, so CVA goes into ~/Applications instead."
  DIR="$HOME/Applications"
  mkdir -p "$DIR" || die "Can't create $DIR."
}

# ------------------------------------------------------------------------------------------ install
resolve_release() {  # sets TAG, ZIP_URL, SUMS_URL
  local api_url json lines
  if [ -n "$VERSION" ]; then api_url="$API_BASE/tags/v$VERSION"; else api_url="$API_BASE/latest"; fi
  json="$TMP/release.json"
  TAG=""; ZIP_URL=""; SUMS_URL=""
  if curl -fsSL --connect-timeout 15 -H "Accept: application/vnd.github+json" -o "$json" "$api_url" 2>"$TMP/api.err"; then
    lines="$(parse_release "$json" || true)"
    if [[ "$lines" == error* ]] || [ -z "$lines" ]; then
      warn "GitHub's answer didn't look like a release (${lines#error?}). Using the direct download links."
    else
      TAG="$(printf '%s\n' "$lines" | awk -F'\t' '$1=="tag"{print $2}')"
      [ "$(printf '%s\n' "$lines" | awk -F'\t' '$1=="draft"{print $2}')" = 1 ] && die "Release $TAG is a draft."
      if [ -z "$VERSION" ] && [ "$(printf '%s\n' "$lines" | awk -F'\t' '$1=="prerelease"{print $2}')" = 1 ]; then
        die "The latest release ($TAG) is marked as a prerelease. Use --version to install it on purpose."
      fi
      ZIP_URL="$(printf '%s\n' "$lines" | awk -F'\t' '$1=="asset" && $2=="CVA.app.zip"{print $3}')"
      SUMS_URL="$(printf '%s\n' "$lines" | awk -F'\t' '$1=="asset" && $2=="SHA256SUMS.txt"{print $3}')"
      [ -n "$ZIP_URL" ] || die "Release $TAG has no CVA.app.zip (releases before 1.4.0 only have the DMG). Download CVA.dmg from https://github.com/$REPO/releases instead."
      [ -n "$SUMS_URL" ] || die "Release $TAG has no SHA256SUMS.txt, so the download can't be verified."
      return
    fi
  else
    if [ -n "$VERSION" ] && grep -q "404" "$TMP/api.err" 2>/dev/null; then
      die "There's no release v$VERSION. See https://github.com/$REPO/releases"
    fi
    warn "Couldn't ask the GitHub API ($(tr -d '\n' < "$TMP/api.err" | sed 's/^curl: //' | cut -c1-120)); it allows 60 requests an hour without a login. Using the direct download links."
  fi
  if [ -n "$VERSION" ]; then
    TAG="v$VERSION"
    ZIP_URL="$DOWNLOAD_BASE/download/$TAG/CVA.app.zip"; SUMS_URL="$DOWNLOAD_BASE/download/$TAG/SHA256SUMS.txt"
  else
    ZIP_URL="$DOWNLOAD_BASE/latest/download/CVA.app.zip"; SUMS_URL="$DOWNLOAD_BASE/latest/download/SHA256SUMS.txt"
  fi
}

do_install() {
  local version installed_v dest staged expected actual bid app_v backups bk

  step "Checking this Mac"
  check_mac
  for tool in curl ditto shasum codesign plutil osascript pgrep; do
    command -v "$tool" >/dev/null 2>&1 || die "'$tool' is missing. It's part of macOS; is your PATH unusual?"
  done
  choose_dir
  dest="$DIR/$APP_NAME.app"

  TMP="$(mktemp -d "${TMPDIR:-/tmp}/cva-install.XXXXXX")"
  trap cleanup EXIT

  if [ -n "$VERSION" ]; then step "Finding release $VERSION"; else step "Finding the latest release"; fi
  resolve_release
  version="${TAG#v}"
  if [ -n "$version" ]; then info "CVA $version"; fi

  installed_v=""
  [ -d "$dest" ] && installed_v="$(plist_get "$dest" CFBundleShortVersionString)"
  if [ -n "$version" ] && [ "$installed_v" = "$version" ] && [ "$FORCE" = 0 ]; then
    step "CVA $version is already installed in $DIR"
    info "Nothing to do. Use --force to reinstall it."
    return 0
  fi

  step "Downloading"
  info "$ZIP_URL"
  fetch "$ZIP_URL" "$TMP/CVA.app.zip" progress || die "The download failed. Check your connection and try again."
  fetch "$SUMS_URL" "$TMP/SHA256SUMS.txt" || die "Couldn't download SHA256SUMS.txt, so the app can't be verified."
  info "$(du -h "$TMP/CVA.app.zip" | awk '{print $1}') downloaded"

  step "Verifying"
  expected="$(awk '{name=$2; sub(/^\*/, "", name); if (name=="CVA.app.zip") print tolower($1)}' "$TMP/SHA256SUMS.txt" | head -n 1)"
  [ -n "$expected" ] || die "SHA256SUMS.txt has no line for CVA.app.zip. Not installing."
  actual="$(shasum -a 256 "$TMP/CVA.app.zip" | awk '{print tolower($1)}')"
  [ "$expected" = "$actual" ] || die "Checksum mismatch: CVA.app.zip is $actual but SHA256SUMS.txt says $expected. The download is damaged or was changed. Not installing."
  info "SHA-256 matches SHA256SUMS.txt"

  mkdir -p "$TMP/unpacked"
  ditto -x -k "$TMP/CVA.app.zip" "$TMP/unpacked" || die "Couldn't unpack CVA.app.zip."
  staged="$TMP/unpacked/$APP_NAME.app"
  [ -d "$staged" ] || die "CVA.app.zip doesn't contain $APP_NAME.app."
  bid="$(plist_get "$staged" CFBundleIdentifier)"
  [ "$bid" = "$BUNDLE_ID" ] || die "The downloaded app is '$bid', not CVA ($BUNDLE_ID). Not installing."
  app_v="$(plist_get "$staged" CFBundleShortVersionString)"
  if [ -n "$version" ] && [ "$app_v" != "$version" ]; then
    die "The downloaded app is version $app_v, but the release is $version. Not installing."
  fi
  version="$app_v"
  codesign --verify --deep --strict "$staged" >/dev/null 2>&1 || die "The downloaded app's code signature is broken. Not installing."
  info "CVA $version, bundle id $bid, code signature intact"
  if [ -n "$installed_v" ] && [ "$installed_v" = "$version" ] && [ "$FORCE" = 0 ]; then
    step "CVA $version is already installed in $DIR"
    info "Nothing to do. Use --force to reinstall it."
    return 0
  fi

  quit_app "$dest"

  step "Installing CVA $version into $DIR"
  if [ -d "$dest" ]; then
    backups="$HOME/Library/Caches/$APP_NAME/app-backups"
    mkdir -p "$backups"
    bk="$backups/$APP_NAME-${installed_v:-unknown}-$(date +%Y%m%d-%H%M%S).app"
    [ -e "$bk" ] && bk="$bk-$$"
    mv "$dest" "$bk" || die "Couldn't move the old $dest aside (is it writable by you?). Nothing was changed."
    touch "$bk"   # mv keeps the old date, and the pruning below sorts by date
    info "old version ${installed_v:-?} backed up to ~/Library/Caches/$APP_NAME/app-backups/"
    # shellcheck disable=SC2012  # backup names are ours: CVA-<version>-<date>.app
    ls -1dt "$backups/$APP_NAME-"*.app 2>/dev/null | tail -n +$((KEEP_BACKUPS + 1)) | while IFS= read -r old; do
      rm -rf "$old"
    done
  fi
  if ! ditto "$staged" "$dest"; then
    rm -rf "$dest"
    if [ -n "${bk:-}" ] && [ -d "$bk" ]; then mv "$bk" "$dest" && warn "Put the old version back."; fi
    die "Copying the app into $DIR failed."
  fi
  xattr -dr com.apple.quarantine "$dest" 2>/dev/null || true
  codesign --verify --deep --strict "$dest" >/dev/null 2>&1 || warn "The installed app's signature didn't verify; macOS may refuse to open it."
  info "installed $dest"
  info "your chats and settings in ~/Library/Application Support/$APP_NAME were not touched"

  if [ "$DO_OPEN" = 1 ]; then
    step "Opening CVA"
    open "$dest" || warn "Couldn't open it. Open $dest yourself."
    info "The first launch runs a short setup: sign in to Claude, allow the microphone, download the"
    info "speech models (about 2.9 GB, once), test your voice, pick voice or typing. Any step can be skipped."
  else
    info "Open it with: open \"$dest\""
  fi
  printf '\n%sCVA %s is installed.%s Updates install from inside the app (Settings > General > Updates),\n' "$BOLD" "$version" "$RESET"
  printf 'or run this installer again.\n'
}

# ---------------------------------------------------------------------------------------- uninstall
confirm() {  # confirm <question>: y/N from the terminal (works under curl | bash, where stdin is the script)
  [ "$YES" = 1 ] && return 0
  local answer=""
  if [ -r /dev/tty ] && { exec 3</dev/tty; } 2>/dev/null; then
    printf '%s [y/N] ' "$1" > /dev/tty
    IFS= read -r answer <&3 || answer=""
    exec 3<&-
  else
    die "Can't ask for confirmation (no terminal). Add --yes to confirm."
  fi
  [[ "$answer" =~ ^[Yy]([Ee][Ss])?$ ]]
}

do_uninstall() {
  local dirs=() d found=0 removed_app=0
  if [ "$DIR_GIVEN" = 1 ]; then dirs=("$DIR"); else dirs=("$DEFAULT_DIR" "$HOME/Applications"); fi
  step "Uninstalling CVA"
  for d in "${dirs[@]}"; do
    [ -d "$d/$APP_NAME.app" ] || continue
    found=1
    local bid
    bid="$(plist_get "$d/$APP_NAME.app" CFBundleIdentifier)"
    if [ -n "$bid" ] && [ "$bid" != "$BUNDLE_ID" ]; then
      warn "$d/$APP_NAME.app is '$bid', not CVA. Leaving it alone."
      continue
    fi
    quit_app "$d/$APP_NAME.app"
    rm -rf "$d/$APP_NAME.app" || die "Couldn't remove $d/$APP_NAME.app (is it writable by you?)."
    info "removed $d/$APP_NAME.app"
    removed_app=1
  done
  [ "$found" = 1 ] || info "CVA.app isn't in ${dirs[*]}"

  local data="$HOME/Library/Application Support/$APP_NAME"
  local purge_paths=(
    "$data"
    "$HOME/Library/Caches/$APP_NAME"
    "$HOME/Library/Caches/$BUNDLE_ID"
    "$HOME/Library/WebKit/$BUNDLE_ID"
    "$HOME/Library/HTTPStorages/$BUNDLE_ID"
    "$HOME/Library/Preferences/$BUNDLE_ID.plist"
    "$HOME/Library/Saved Application State/$BUNDLE_ID.savedState"
  )
  local logs=("$HOME/Library/Logs/$APP_NAME.log"* "$HOME/Library/Logs/$APP_NAME-updater.log"*)

  if [ "$PURGE" = 1 ]; then
    local existing=() p
    for p in "${purge_paths[@]}" "${logs[@]}"; do [ -e "$p" ] && existing+=("$p"); done
    if [ "${#existing[@]}" -eq 0 ]; then
      info "No CVA data, caches or logs found."
    else
      step "Deleting your CVA data"
      local tilde="~"
      for p in "${existing[@]}"; do info "${p/#$HOME/$tilde}"; done
      info "This deletes your chats, settings, vocabulary, recordings, update backups and logs."
      if confirm "Delete them for good?"; then
        for p in "${existing[@]}"; do rm -rf "$p"; done
        info "deleted"
      else
        info "Kept your data."
      fi
    fi
    info "Not deleted: your workspace folder (default ~/Desktop/Orchestrator), and the speech models in"
    info "the shared Hugging Face cache (~/.cache/huggingface/hub/models--mlx-community--parakeet-tdt-0.6b-v2"
    info "and models--mlx-community--Kokoro-82M-bf16, about 2.5 GB). Delete those yourself if you like."
  else
    if [ -e "$data" ]; then
      info "Kept your chats and settings in ~/Library/Application Support/$APP_NAME (use --uninstall --purge to delete them)."
    fi
  fi
  info "Helpers that were still running finish their work and stop on their own."
  [ "$removed_app" = 1 ] && printf '\n%sCVA is uninstalled.%s\n' "$BOLD" "$RESET"
  return 0
}

main() {
  parse_args "$@"
  if [ "$UNINSTALL" = 1 ]; then do_uninstall; else do_install; fi
}

# Everything is inside functions, so a download cut off halfway runs nothing.
main "$@"
