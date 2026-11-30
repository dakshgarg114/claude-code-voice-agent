# Design: an in-app "Update" button (later, once the GitHub repo is public)

Status: design only. Nothing here contacts the network yet. Today, updates are installed with
`scripts/release.sh` (see the README, "Release script").

## What the user sees

- **Settings > Advanced > Updates**: "CVA 1.2.0 — up to date (checked 10 minutes ago)" with a **Check
  now** button, a switch **Check for updates automatically** (default on, at launch and once a day),
  and the release notes of the newest version.
- When a newer release exists, a small note appears in the sidebar footer: "Update available: CVA
  1.3.0". Clicking it opens the Updates section, which shows **What's new**, the size, and **Update and
  restart**.
- The update downloads in the background with a progress bar. Nothing is replaced until the user
  clicks **Restart now**. Working chats and helpers are saved first: running chats resume after the
  restart (5.4), and helpers keep running in their own processes (4.3).
- By voice: "check for updates", "update the app". The app tool `check_for_updates` reports the result.
  `install_update` always opens a confirm popup ("Update CVA to 1.3.0 and restart?").

## Where releases come from

- GitHub Releases of the public repo (`github.com/<owner>/claude-code-voice-agent`). Each release has
  `CVA-<version>.zip` (the app, made with `ditto -c -k --keepParent`), `CVA-<version>.dmg` (for people
  installing by hand), and `CVA-<version>.zip.sha256`. Tags are `v<version>`, and the release body is
  the release notes.
- The check is one unauthenticated request to
  `https://api.github.com/repos/<owner>/<repo>/releases/latest`, with an `If-None-Match` ETag, so a
  check that finds nothing new costs nothing against the rate limit. It skips drafts and prereleases,
  unless a "Beta updates" switch is on.
- The version is compared with semantic versioning against `CFBundleShortVersionString`. The minimum
  macOS and the architecture are read from the release body's front matter, e.g.
  `<!-- cva: macos>=13 arm64 -->`.

## Download and verify

1. Download the zip with `urllib`, resumable, to `~/Library/Caches/CVA/updates/`.
2. Check its SHA-256 against the `.sha256` asset. Later, also check a minisign/ed25519 signature
   over the zip, made with a key whose public half is compiled into the app. That stops a compromised
   release page from shipping a different app.
3. Unzip with `ditto -x -k` into a staging folder, then check the staged bundle:
   `codesign --verify --deep --strict`, the bundle id is `local.cva`, the version matches, and it is
   arm64. Once releases are Developer ID signed and notarized: `spctl -a -vv` and the team id must
   match the running app's.

## Install (quit-and-replace, same steps as scripts/release.sh)

The running app can't replace its own bundle safely while it runs, so it starts a tiny helper:
`Contents/Resources/python/bin/python3.12 -I app/updater.py --staged <path> --target <bundle> --pid
<app pid>`. The helper is started with `start_new_session`, so it outlives the app. Then:

1. The app saves its state the normal way: `engine.shutdown()`, which writes the running chats and
   detaches the helpers. Then it quits.
2. The helper waits for the pid to exit (up to 30 s), then moves the old bundle to
   `~/Library/Caches/CVA/app-backups/CVA-<old>-<time>.app` (the last 3 are kept).
3. It copies the staged bundle in with `ditto` and clears the quarantine flag.
4. It relaunches it with `open -n <bundle>`. It logs to `~/Library/Logs/CVA-updater.log`.
5. **Rollback:** if the new app doesn't write its "started OK" marker
   (`~/Library/Caches/CVA/updates/started-<version>`) within 60 s, the helper puts the backup back
   and relaunches the old version, with a note in the chat: "The update to 1.3.0 didn't start; you're
   back on 1.2.0."

User data (`~/Library/Application Support/CVA`) is never touched. Data migrations, if a release
needs one, run at the first launch of the new version (like the 4.10 rename) and copy rather than
move.

## Permissions

Because of the native launcher (5.11), macOS keys permissions on the bundle id and the code
signature. With ad-hoc signing, each new build is a "new app" to macOS, and it asks for the
microphone again. Developer ID signing with a stable team id avoids that, so it should come first,
before the Update button ships.

## Not now

The network part (the GitHub request, the download and `updater.py`) is deliberately not
implemented in round 5. The repo is private, and the user decides when it goes public.
