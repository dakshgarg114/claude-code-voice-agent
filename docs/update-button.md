# In-app updates (7.3)

Status: implemented in 1.4.0 (`app/updater.py`, the engine's update section, `app/ui/update.js`). This file
started as the round-5 design. Where the build differs from that design, it says so below.

## What the user sees

- **Settings > General > Updates**: "This is CVA 1.4.0 · the latest release is 1.4.0 · checked 10 min ago",
  a **Check for updates** button, and an **Update to 1.x…** button when one exists. Below it is the switch
  **Check for updates automatically** (on by default: at launch, about 20 s after start, then once a day).
- When a newer release exists, a bar under the top bar says "CVA 1.x is available. (600 MB)" with
  **What's new** (the release notes, with **Skip this version** and **Release page**), **Update** and
  **Later** (hidden until the next launch). A skipped version shows no bar; the setting is `update_skip`.
- **Update** asks for confirmation. The bar then shows "Downloading CVA 1.x… 42%" with a progress bar,
  then "Checking the download", "Unpacking", "Checking the app", and "Installing: CVA quits and opens
  again". Errors are shown in the bar with **Open the release page** (install by hand) and **Dismiss**.
- By voice: "check for updates" (`mcp__app__check_for_updates`: current/latest version and what's new),
  "update CVA" (`mcp__app__update_app`: always a confirm popup, then it starts after the reply is spoken).
  The switch can be changed by voice too (`check_for_updates_automatically`).
- **CVA Dev** checks only when asked and never installs. Update explains that dev builds update from
  source (`git pull`, `./setup.sh`, `./build_app.sh`).

## Where releases come from

- `https://api.github.com/repos/dakshgarg114/claude-code-voice-agent/releases/latest`: one unauthenticated
  request (8 s timeout, User-Agent `CVA-updater`, no user details). The ETag is kept in
  `<data dir>/update_state.json` and sent as `If-None-Match`, so an unchanged release answers 304 and costs
  nothing against GitHub's rate limit. Drafts and prereleases never count, and versions are compared as
  semver (`1.4.0-beta.1` < `1.4.0` < `1.10.0`).
- Release assets (made by `scripts/release.sh --dmg`): `CVA.dmg` (manual installs), `CVA.app.zip`
  (`ditto -c -k --keepParent`, what the updater prefers) and `SHA256SUMS.txt` (`shasum -a 256` lines:
  `<hex>  <name>`). A release without `SHA256SUMS.txt`, or without an app archive, is shown but can't be
  installed from the app. *Differs from the design:* fixed asset names instead of `CVA-<version>.zip`, and
  one checksum file for all assets.

## Download and verify

1. Download `CVA.app.zip` (or `CVA.dmg` if there's no zip) to `~/Library/Caches/CVA/updates/download-<v>/`,
   with progress. A short download is rejected.
2. SHA-256 against `SHA256SUMS.txt`. A mismatch, or no entry for the file, aborts and deletes the download.
3. Unpack (`ditto -x -k`, or mount the DMG read-only with `hdiutil attach -nobrowse` and copy the app out)
   into `staging-<v>/`, then check the app: `CFBundleIdentifier` is `local.cva`, `CFBundleShortVersionString`
   is the release's version, and `codesign --verify --deep --strict` passes.
   *Not yet:* a minisign/ed25519 signature over the zip, and Developer ID/notarization checks. Releases
   are ad-hoc signed today.

## Install (quit-and-replace, the same steps as scripts/release.sh)

The app writes `install-update.sh` into the updates cache and starts it with `start_new_session` (it
outlives the app). Then it quits the normal way: chats are saved and running chats resume after the
restart (5.4); helpers are detached and keep running (4.3). The helper:
1. waits for the app's pid to exit (up to 60 s, otherwise it cancels);
2. moves the old bundle to `~/Library/Caches/CVA/app-backups/CVA-<old>-<time>.app` and keeps the newest 3;
3. copies the staged app in with `ditto` (if that fails, it puts the old one back), and clears the
   quarantine flag;
4. opens it again with `open -n`, and logs to `~/Library/Logs/CVA-updater.log`.

User data (`~/Library/Application Support/CVA`) is never touched. *Not yet:* the automatic rollback when the
new version doesn't start (the backup is there for a manual one).

## Testing

`tests/update_test.py` runs everything against a local fake release server. It builds small ad-hoc-signed
`CVA.app` bundles packed like a release in `build/r7-update/`, and serves a fake `releases/latest` with ETags
and the assets from 127.0.0.1. It installs into a temporary folder, and the engine flow runs in a child
process that quits like the app. Nothing touches GitHub or /Applications. The env vars it uses:
`CVA_UPDATE_API` (the API URL), `CVA_UPDATE_TARGET` (the bundle to replace; also lets a dev build install, for
tests), `CVA_UPDATE_NO_OPEN`, `CVA_UPDATE_BACKUPS`, `CVA_UPDATE_LOG`, `CVA_UPDATE_FIRST_S` and
`CVA_UPDATE_EVERY_S`. The UI is covered by `tests/ui_smoke_test.py` (ROUND 7).

## Permissions

Because of the native launcher (5.11), macOS keys permissions on the bundle id and the code signature. With
ad-hoc signing each new build can look like a new app to macOS, which may ask for the microphone again
after an update. Developer ID signing with a stable team id would avoid that.
