# Build plan, round 6: bug fixes, screen control, open-source release

Rounds 1–5 are done (see PROGRESS.md and BUILD_PLAN_*.md). The user agreed these items by voice on
2026-11-30, while testing CVA 1.2.0 (installed in /Applications from round 5). The user is awake and using CVA
while you build.

Repo: `/Users/daksh/Desktop/Research/claude-voice-agent`, GitHub `dakshgarg114/claude-code-voice-agent`
(private for now). `gh` is installed and logged in as dakshgarg114.

## Ground rules (must follow)

- Work only inside this repo (and `../claude-voice-agent-public`, the round-5 export, which you may read).
  Don't modify `~/Desktop/Research/voice-agent`, `~/Desktop/Research/MCP/TTS`, `~/.claude.json` or
  `~/.claude/settings*.json`.
- **Running apps are off-limits.** `/Applications/CVA.app` is the user's live orchestrator and your parent, and
  the dev app may be running too. Never kill, quit, restart or overwrite them, and never edit their data dirs
  (`~/Library/Application Support/CVA`, `.../CVA Dev`, etc.). Never install over `/Applications/CVA.app` (the
  user decides when to update). Test from source with throwaway data dirs, and build test bundles into `build/`.
- **Don't take screenshots, move the mouse, click, press keys, or trigger macOS permission prompts on the
  user's real screen.** Test screen control (6.8) with mocks and fakes. Anything that needs a real permission
  prompt or a click goes in the how-to-test list as a manual step. (Last round a permission-dialog test sat
  blocked for hours.)
- No audio through the speakers and don't open the mic. The user is in a voice session. Use muted TTS, the
  WAVs in `tests/`, synthetic echo, and no-mic test modes. Live Claude tests use `claude-haiku-5-5`.
- No sudo, no system installs, no connections to other machines. New pip packages only when unavoidable:
  pin them and say why in PROGRESS.md.
- Commit after each item. Add a "Round 6" section to PROGRESS.md: one line per item, status / what changed /
  how verified, readable aloud. Keep all existing tests passing and add tests for new behaviour.
- At most 2 subagents at a time. Don't stop to ask questions: make sensible decisions and note them in
  PROGRESS.md.
- GitHub actions (push, release, visibility) are allowed only in item 6.9, in the order given there.
- When everything is done or explicitly blocked, finish PROGRESS.md (Round 6 how-to-test list plus a
  two-sentence spoken summary), commit, then create `build/round6.done`. Create it only then.

## Items, in build order

### 6.1 Settings opens empty
Clicking the Settings button shows a blank dialog until a tab (e.g. General) is clicked. Settings must open
with a tab selected and its content shown: the last tab used, or General the first time. This is probably a
regression from round 5's settings tabs (5.8). Check the phone layout too. Add a UI smoke test that opens
Settings and asserts the content is visible.

### 6.2 Better Mode control (and other dropdowns)
Settings > General > Mode (voice/typing) is a plain native dropdown the user dislikes. Replace it with a
**segmented toggle**: two side-by-side buttons with icons, 🎙 Voice and ⌨ Typing, styled like the app (the user
approved this). Apply the same styled control to the other dropdowns in Settings (segmented for 2–4 options,
a styled custom select otherwise) for consistency, on desktop and phone.

### 6.3 Barge-in triggered by the assistant's own voice on the Mac speakers
With the built-in **speakers**, barge-in still fires on CVA's own voice (echo), even with the round-4
voice-processing echo cancellation (`aec_mode` auto) and round-5 RNNoise. **Earphones are fine.** Steps:
1. Find out why. Is vpio really active in the release build (the native launcher changed in 5.11)? Check
   the order of RNNoise and AEC, the gate thresholds, and the warm-up.
2. Fix it. Use the known playback signal more strongly: a reference-based echo gate or correlation check,
   require sustained speech clearly louder than the echo estimate, and optionally confirm with a quick
   transcript (only interrupt if real words that don't match what CVA is saying are recognised).
3. Verify offline with synthetic echo: speaker-like coloured, delayed copies of TTS output mixed with and
   without a user voice. There should be zero false triggers, and real interruptions should still work.
4. Add a manual speaker test to how-to-test.

### 6.4 Fuzzy vocabulary missed "clot code"
In CVA 1.2.0, "clot code" was not corrected to "Claude Code", although "Fix near-misses" (`fuzzy_vocabulary`) is
on. Find out why. Check thresholds, phonetic keys (Soundex: clot C430 vs claude C430), the n-gram window,
whether fuzzy matching runs on final transcripts in the release build, and the default vocabulary entries.
Fix it so near-misses of the known terms are corrected while the over-correction safeguards still hold.
Add tests: "clot code", "clawed code", "cloud code", "plot code" → Claude Code; "C V A" → CVA; and negative
cases such as "a cloud computing course" staying unchanged. Don't add manual entries to the user's live
vocabulary.

### 6.5 Phone access: Tailscale only, and HTTPS
- Today "Allow LAN / Tailscale" binds 0.0.0.0, which exposes CVA to the whole Wi-Fi LAN. Add a **Tailscale
  only** mode (the new default for remote access) that binds only to the Mac's Tailscale address (100.x,
  detected via the `tailscale` CLI at `/Applications/Tailscale.app/Contents/MacOS/Tailscale` or the
  interfaces). Keep "LAN" as an explicit, clearly warned option. Tokens stay required.
- **HTTPS for the phone mic:** add a Settings button "Set up secure address (Tailscale)" that runs
  `tailscale serve --bg <port>` (to localhost) and shows the resulting https://….ts.net URL. Offer a QR code
  of the URL plus token for one-time pairing (a pure-Python QR generator if no package is installed, or a
  small pinned package). **Do not run `tailscale serve` yourself.** Test the command building and parsing with
  fakes, and leave the real click to the user (how-to-test).
- Document the custom-domain option (subdomain → Tailscale IP, Let's Encrypt DNS-01, Caddy) in the README as
  an advanced, later option. Don't implement it.

### 6.6 Smart end of turn on by default
The user got cut off mid-sentence many times. Make **Smart end of turn** default to on for new installs, and
turn it on once for existing users who never changed it (migration). Re-check its tuning against the test WAVs.

### 6.7 Small fixes found while testing (do if quick)
- PROGRESS.md has stale duplicate "todo" rows for 5.9 and 5.12. Remove them.
- Settings > Tools should show the user's MCP servers' status correctly in the release app.

### 6.8 Screen control setting
New setting **Screen control** (Permissions & Security tab, off by default, with a clear warning). When it's on,
the agent gets app tools:
- `screenshot` (full screen or a window; returns an image the model can see, downscaled sensibly)
- `click(x, y, button, double)`, `move(x, y)`, `scroll`
- `type_text`, `press_keys` (shortcuts)
- `list_windows` / `focus_app`

Use Quartz/PyObjC (CGEvent, CGWindowList / ScreenCaptureKit), mapping coordinates correctly on Retina and
multiple displays. This needs Screen Recording and Accessibility, which should be attributed to CVA via
the 5.11 launcher. Settings shows each permission's status, with buttons that open the right System
Settings pane.

Use case the user named: when a builder or helper is stuck on a permission dialog, the orchestrator can
look at the screen, see what it is, and approve it. Add an orchestrator instruction for that, plus a voice
command ("check my screen").

Safety:
- Never act on password fields or payment confirmations without asking the user.
- Log every action in the chat as a readable tool card (5.7).
- Some macOS security prompts may ignore synthetic clicks. Detect that and alert the user instead.

Test with fakes only (see ground rules), and add manual steps to how-to-test.

### 6.9 Open-source ready, release, then make it public (last item, in this exact order)
The user decided: use the **existing repo** `dakshgarg114/claude-code-voice-agent` and make it public at the end
(no new repo). Old history becoming public is accepted. License: **MIT, copyright holder "Daksh Garg"**.
1. **Tidy the tree to open-source standard.** Bring over the round-5 export's README, LICENSE,
   CONTRIBUTING and synthetic test audio (`../claude-voice-agent-public`). Put the LICENSE holder as
   "Daksh Garg" and replace `YOUR_GITHUB_USER` with `dakshgarg114`. Move BUILD_PLAN*.md, PROGRESS.md and the
   builder scripts into `docs/dev-history/`. Remove the user's voice WAVs from the current tree, replacing
   them with synthetic audio and keeping the tests passing. Remove hard-coded `/Users/daksh` paths from code
   (docs examples may use `~`). Add CHANGELOG.md, SECURITY.md, `.github/ISSUE_TEMPLATE`, and a PR template.
   Write a README that people can actually follow: what it is, screenshots or an architecture diagram,
   requirements (Apple silicon, macOS 13+, a Claude subscription and Claude Code login), install from the
   release DMG, build from source, settings, phone/Tailscale, privacy, credits, license.
2. **CI:** `.github/workflows/ci.yml` on `macos-14` runs the lightweight tests that need no models, mic or GUI
   (unit tests, lint, syntax checks, offline tests with fakes). Mark heavy or live tests so CI skips them.
   Make it pass locally first.
3. **Secret scan of the FULL git history** (all commits, all files): API keys, tokens (gho_, ghp_,
   sk-ant-, AWS, etc.), passwords, private keys, .env files, cookies, emails beyond the author identity.
   Write the report to PROGRESS.md. **If anything real is found, STOP: don't push or publish, and mark 6.9
   blocked** with what was found.
4. **Push** main to origin (`git push origin main`). If GitHub rejects workflow files because the token lacks
   the `workflow` scope, note it as blocked: the user must run `gh auth refresh -s workflow`. Push
   everything else anyway, then continue without CI.
5. **Wait for CI to go green** on GitHub (`gh run watch` / `gh run list`). Fix and push until it passes.
6. **Release:** build with `scripts/release.sh --version 1.3.0 --out build/release-1.3.0 --dmg` (never into
   `/Applications`). Then `gh release create v1.3.0` with CVA.dmg (and a zipped CVA.app if under GitHub's 2 GB
   limit), release notes from CHANGELOG (rounds 1–6 highlights), and install notes. The app is ad-hoc signed,
   so tell users how to open it the first time (right-click → Open, or System Settings > Privacy & Security >
   Open Anyway).
7. **Make it public, only if** steps 3–6 all succeeded (no secrets, CI green or explicitly blocked only by
   the workflow scope, release created):
   `gh repo edit dakshgarg114/claude-code-voice-agent --visibility public --accept-visibility-change-consequences`.
   Then add a description and topics (claude-code, voice-assistant, macos, mlx, kokoro-tts, parakeet,
   agent-sdk). Record the public URL in PROGRESS.md.

## Done means
Every item is done or explicitly blocked with a reason in PROGRESS.md, all tests pass, the dev app still starts
from source, and `build/round6.done` exists.
