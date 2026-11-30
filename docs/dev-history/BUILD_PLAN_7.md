# Build plan, round 7: scroll fix, TTS crash, in-app updates, release 1.4.0

Rounds 1–6 are done (see `docs/dev-history/PROGRESS.md`). The repo is **public** now
(github.com/dakshgarg114/claude-code-voice-agent), and v1.3.0 is released and installed in /Applications. The user
asked for these items on 2026-11-30.

## Ground rules (must follow)

- Work only inside this repo. The repo is public: never commit personal data, absolute `/Users/...` paths,
  logs or secrets. Dev notes go in `docs/dev-history/` (PROGRESS.md there gets a "Round 7" section).
- **Running apps are off-limits.** `/Applications/CVA.app` (1.3.0) is the user's live orchestrator and your
  parent. Never kill, quit, restart or overwrite it, never install into /Applications, and never edit
  `~/Library/Application Support/CVA*`. Test from source with throwaway data dirs, and build into `build/`.
- No audio through the speakers, no mic, no screenshots/clicks/keys on the real screen, and no macOS
  permission prompts. Live Claude tests use `claude-haiku-5-5`.
- No sudo, no system installs, no connections to other machines. New pip packages only if unavoidable.
- Commit after each item. Keep all tests passing and add tests. At most 2 subagents at a time. Don't ask
  questions: decide and note it.
- GitHub (push, release) only in item 7.4. The gh token lacks the `workflow` scope, so don't add or change
  `.github/workflows` (CI stays in `docs/ci`).
- When done, finish the Round 7 section (status per item, a how-to-test list, a two-sentence spoken
  summary), commit, then create `build/round7.done`.

## Items

### 7.1 Chat auto-scroll steals the reading position
When the user has scrolled up to read an older message and starts speaking, the chat jumps to the bottom (live
transcription partials, the user's final message and new assistant messages all force-scroll). Fix it:
- Auto-scroll only when the view is already at or near the bottom (within ~80 px) at the moment new content
  arrives.
- Otherwise keep the exact position, even as content above or below changes height, and show a floating
  "↓ New messages" / jump-to-latest pill (with an unread count if easy). Clicking it, or sending a typed
  message, scrolls to the bottom.
- The same applies to helper/agent chat views, background chats (5.4's saved scroll positions) and the phone
  layout.
- Add UI smoke tests: scrolled-up + partial / final / assistant message ⇒ position unchanged and the pill shown;
  at-bottom ⇒ follows.

### 7.2 In-process kokoro-tts crash
In CVA 1.2.0 the voice died mid-session with
`SDK MCP server 'kokoro-tts' stopped: Attempted to exit a cancel scope that isn't the current tasks's current
cancel scope`. That's anyio cancel-scope misuse in the in-process TTS SDK MCP server (5.1 shared TTS),
probably interacting with 5.4's per-chat asyncio contexts, interrupts or barge-in stops. Find the cause
(reproduce with concurrent speak / stop / interrupt / chat switching in tests). Fix it so speak can't take
the server down. If the server does fail anyway, recreate it automatically and retry once, and show a small
notice instead of silently losing the voice. Add regression tests.

### 7.3 In-app updates from GitHub releases
Implement the Update feature designed in `docs/update-button.md` (adapt as needed):
- **Checking:** check `https://api.github.com/repos/dakshgarg114/claude-code-voice-agent/releases/latest`
  (unauthenticated, with a short timeout and an If-None-Match/ETag cache) at launch and then every 24 h, plus a
  **Check for updates** button in Settings > General. A setting **Check for updates automatically** (on by
  default). Compare versions properly (semver), skip drafts and prereleases, and remember a "Skip this
  version" choice.
- **UI:** when a newer version exists, show a small banner/badge ("CVA 1.x is available. What's new · Update ·
  Later"). Settings shows the current version, the latest version and the last check time. Voice/app tool:
  "check for updates" / "update CVA" (asks for confirmation first).
- **Updating:**
  1. Download the release's `CVA.dmg` (or `CVA.app.zip`) with progress.
  2. Verify its SHA-256 against the release's `SHA256SUMS.txt`, and abort on mismatch.
  3. Verify the new app's bundle id (`local.cva` or whatever the release uses) and that its code signature
     is intact.
  4. Hand off to a small detached helper script: it waits for CVA to quit, moves the old bundle to
     `~/Library/Caches/CVA/app-backups/` (keeping the last 3), copies the new one in with ditto, clears
     quarantine and relaunches.
  5. User data is never touched, and running helpers survive (4.3).
  6. Show clear errors, and offer to open the release page in the browser as a fallback.
- Works only for the release app (CVA.app). In CVA Dev, the button explains that dev builds update from source.
- **Test with a local fake release server** (a fake API JSON, plus DMG/zip and checksums from a test build
  in `build/`) and a temporary install folder. Never touch /Applications.
- Document it in the README (and in `docs/update-button.md`).

### 7.4 Release 1.4.0
1. Bump the version to 1.4.0 and update CHANGELOG (7.1–7.3) and the README if needed.
2. Run the full test suite. Build with `scripts/release.sh --version 1.4.0 --out build/release-1.4.0 --dmg`, and
   produce `CVA.dmg`, `CVA.app.zip` and `SHA256SUMS.txt` in the same format and with the same asset names the
   updater expects. Run the release checks on the build.
3. Push main, then `gh release create v1.4.0` with those assets and release notes. Include a note that 1.3.0
   users must install 1.4.0 manually once (download the DMG), and that later versions update from inside the
   app.
4. Verify the published release end to end against the real GitHub API with the updater's check function
   (from source, with a fake "installed version" of 1.3.0 ⇒ it must report 1.4.0 available, and the asset
   download plus checksum verification must succeed into `build/`). Don't install it.
5. Record the release URL in PROGRESS.

## Done means
All items done or explicitly blocked with a reason, tests pass, v1.4.0 is published, and `build/round7.done`
exists.
