# Build plan, round 4: claude-voice-agent → CVA

Rounds 1–3 are done (see PROGRESS.md). The user agreed these items by voice on 2026-11-29. The source draft
is `~/claude-orchestrator/plans/round-4-draft.md` (read-only for you).

Repo: `/Users/daksh/Desktop/Research/claude-voice-agent`, private GitHub repo `dakshgarg114/claude-code-voice-agent`.

## Ground rules (must follow)

- Work only inside this repo. Don't modify `~/Desktop/Research/voice-agent`, `~/Desktop/Research/MCP/TTS`,
  `~/.claude.json`, `~/.claude/settings*.json` or `~/claude-orchestrator`.
- **The user is talking through the running "Voice Agent Dev" app, and it is your parent.** Never kill,
  quit or restart it. Never overwrite `dist/Voice Agent Dev.app` or edit
  `~/Library/Application Support/Voice Agent Dev`. Test from source with throwaway data dirs
  (`VOICE_AGENT_DATA_DIR`), or build test bundles into `build/`.
- No audio through the speakers, and don't open the mic. Use muted TTS, the WAVs in `tests/` and no-mic
  test modes. Live tests use `claude-haiku-5-5`.
- No `git push`, no GitHub releases or tags, no sudo, no system installs, and no new pip packages unless
  unavoidable (say why in PROGRESS.md). PyObjC is already a pywebview dependency, so use it for macOS APIs.
- Commit after each item. Add a "Round 4" section to PROGRESS.md (status, what changed, how verified, one
  line per item so it can be read aloud). Keep every existing test passing, and add tests for the new
  behaviour.
- At most 2 subagents at a time, and commit often. The last build hit the 5-hour usage limit, so make sure
  progress survives a stop. Don't stop to ask questions. Make sensible decisions and note them in
  PROGRESS.md.

## Items, in build order

### 4.1 Settings plumbing + auto-approve helpers
- New setting **Auto-approve helper agents** (`auto_approve_helpers`, default off). When it's on,
  `spawn_agent` skips the approval popup (it's still logged and shown in the tree). It appears in Settings and
  in the setup wizard's defaults step.
- Extend `mcp__app__change_setting` to cover every user-facing setting, including `phone_enabled`,
  `phone_lan`, `auto_approve_helpers` and each new setting in this round. Full access and phone LAN still
  need the popup confirmation.

### 4.2 Telling the user when it's done, even if they ask later
- Today, `notify_when_done` can only be set at spawn time. When the user later says "tell me when it's
  done" about a running helper, the result still arrives as a silent update and `speak` is blocked. Add
  an app tool (e.g. `notify_when_done(agent)`) that flips the flag on a running helper, so its result is
  spoken. Update the template CLAUDE.md and the skills.

### 4.3 Helpers survive app restarts, and resume only on request
- Run helper agents detached from the app process (their own process/session, e.g. the stream-json CLI in
  a new session, like `scripts/start_builder.sh`), with state, transcript and session id persisted in the
  data dir. When the app quits or crashes, they keep running. When the app restarts, it reattaches to
  helpers that are still running.
- Helpers that died while the app was down (or were interrupted) are **never** resumed automatically.
  On launch, show a popup per interrupted helper: "<name> was interrupted. Continue from where it left
  off?" with **Continue** (resume its session with a "continue where you left off" prompt) or
  **Discard**. It can be answered by voice like the other popups.
- Sub-agent trees are kept across restarts.

### 4.4 Usage-limit handling
- Detect a usage-limit stop (e.g. "You've hit your 5-hour limit · resets 12:30am") for the orchestrator
  and for helpers. Always post a visible chat note: "<name> paused: usage limit, resets <time>." It's
  visible even under the quiet-helper rule, but not spoken unless the user asked to be notified.
- Setting **Auto-resume after usage limit** (`auto_resume_after_limit`, default off):
  - on: resume automatically just after the reset time
  - off: at reset time, post "Usage limit has reset. Resume <name>?" with a Resume button (or
    voice). Paused helpers show a distinct state in the tree (grey or hatched, labelled "paused: limit").

### 4.5 Usage-window warm-up
- Setting **Warm up usage window** (`usage_warmup`, default off). When on: at app start, if no 5-hour window
  is active, and again just after each reset while the app is open, send one tiny hidden "hi" (cheapest
  model, no tools, own throwaway session, not in any chat, not spoken). Track the current window's start and
  the next reset (from the limit messages and the warm-up time). Show both in the Usage panel.

### 4.6 Full agent tree (full screen)
- A "Full tree" button opens a full-screen tree of every agent: the app-spawned helpers and their
  children, plus the **internal sub-agents** that helpers start themselves via the Task/Agent tool (from
  their stream: tool_use of Task/Agent plus parent_tool_use_id), marked "internal". Same status colours
  as the sidebar tree, plus paused. Clicking a node opens its chat view (for internal sub-agents, show their
  messages from the parent's stream). Esc closes it.

### 4.7 Scheduled tasks and reminders
- Voice/app tools: `schedule_reminder(text, when)`, `schedule_task(task, when/recurrence, agent_type?,
  notify)`, `list_schedules`, `cancel_schedule`, `pause_schedule`. Natural times ("at 5", "every weekday at
  9", "tomorrow morning") are resolved by Claude to explicit times/cron, so the app stores structured data.
- Stored in the data dir, survives restarts, runs only while the app is open. Reminder: a chat note,
  spoken in voice mode. Task: spawns a helper (auto-approved only if the setting is on, otherwise a
  popup). The result is quiet unless `notify` is set.
- Missed while the app was closed: a popup on launch, "Run missed <task>?"
- A **Schedules** tab in the right sidebar to list, pause, edit and delete.

### 4.8 Phone: a real mobile UI
- When served to a phone (narrow viewport / touch / the phone bridge), use a phone-first layout, not the
  desktop one: full-width chat, a big round mic button, a bottom input bar with safe-area insets, a top bar
  with name/status, agents and the agent chat view as full-screen sheets, settings as a sheet, no right
  sidebar, touch-sized controls (≥44px), no hover-only controls, and it works as an installed home-screen
  PWA (manifest, icons, standalone display, theme colour). Desktop is unchanged.
- Test in the hidden webview at phone viewport sizes (e.g. 390×844) and at desktop size: no horizontal
  scrolling, every control reachable, no JS errors.

### 4.9 Barge-in that works on speakers (echo cancellation)
- Make barge-in reliable without headphones. Use Apple's voice-processing I/O (AVAudioEngine input node
  with `setVoiceProcessingEnabled_(True)` via PyObjC, or the VoiceProcessingIO audio unit) for mic capture
  while barge-in is on, so the TTS playback is cancelled from the mic signal. If TTS playback stays in the
  separate kokoro-tts process, check that the system-level echo cancellation still covers it (VPIO cancels
  the device output). If not, route the playback through the same engine or feed it as the reference.
- Keep the echo-level gate as a fallback. When barge-in is off, nothing changes.
- You can't test with real audio here. Unit-test what you can (device setup, fallback path, gate logic),
  make it switchable (`aec_mode`: auto/vpio/gate), log which mode is active, and write a precise manual
  test for the user in PROGRESS.md (speakers, barge-in on, long answer, talk over it). Mark the item
  "done, needs user audio test".

### 4.10 Rename to CVA
- The app's display name becomes **CVA**: `CVA.app`, `CVA.dmg`, the Dock/Finder name, the window title
  "CVA – Claude Code Voice Agent", and the full name "Claude Code Voice Agent" in the About block, the wizard
  welcome and the README. Dev build: **CVA Dev**.
- New bundle ids `local.cva` / `local.cva-dev`, data dirs `~/Library/Application Support/CVA` (and `CVA Dev`),
  logs `~/Library/Logs/CVA.log` (and `CVA Dev.log`).
- **Migration:** on first launch of the renamed build, if the new data dir doesn't exist and the old one
  (`Voice Agent` / `Voice Agent Dev`) does, **copy** it over (never move or delete the old one), so
  settings, chats, vocabulary and recordings carry across, and `setup_completed` is kept. Test this with
  temp dirs only. Don't run the migration against the user's real data dirs.
- Update `build_app.sh` and `build_release.sh` to output `dist/CVA Dev.app`, `dist/CVA.app` and `dist/CVA.dmg`,
  but **don't** run `build_app.sh` against `dist/` while Voice Agent Dev runs. A release build into `dist/`
  (`CVA.app`, `CVA.dmg`) is fine, since it doesn't touch the Dev bundle. Leave the old `dist/Voice Agent*.{app,dmg}`
  in place.
- The macOS mic permission is per bundle id, so the renamed app will ask again. Say so in the README and
  the How to test section.

## Finish
- At the end, build a fresh release (`dist/CVA.app` + `dist/CVA.dmg`) with `build_release.sh` and run the
  round 3 release checks against it.
- README updated: name, new settings, schedules, phone UI, how helpers survive restarts.
- PROGRESS.md Round 4: a test list, "How to test (for you)" (including the barge-in audio test and the
  phone test via Tailscale), and a 2-3 sentence spoken summary.
- Tell the user they must quit the app and run `./build_app.sh` themselves to get the new Dev build.
