# Build plan: claude-voice-agent

This repo is a dev copy of the user's voice agent (~/Desktop/Research/voice-agent) plus its Kokoro TTS
MCP server (now in `tts/`). The original app is in daily use and must keep working while this is built.

Architecture today: mic -> Silero VAD -> Parakeet STT -> Claude Code via the Agent SDK -> kokoro-tts MCP
(speaks). `voice_agent.py` is the CLI/core, `app/engine.py` + `app/main.py` + `app/ui/index.html` are the
desktop app (pywebview), and `tts/server.py` is the TTS MCP server.

## Ground rules (must follow)

- Work only inside `/Users/daksh/Desktop/Research/claude-voice-agent`. Never modify
  `~/Desktop/Research/voice-agent`, `~/Desktop/Research/MCP/TTS`, `~/.claude.json`, `~/.claude/settings*.json`,
  or `~/Library/Application Support/Voice Agent` (the live app's chats and settings).
- Never kill, restart or otherwise touch the running "Voice Agent" app or its processes. The user is
  talking to it right now.
- The dev app must be fully separate: app name "Voice Agent Dev", its own bundle id, its own data dir
  (`~/Library/Application Support/Voice Agent Dev`), and its own log file.
- Do NOT play audio through the speakers and do NOT open the microphone while testing. The user is in a
  live voice session. Test with the WAV files in `tests/`, render TTS to WAV files, and use
  `KOKORO_MUTE=1` / `--mute-tts` where real playback isn't needed.
- No `git push`, no creating GitHub repos, no installing system software (Homebrew, Tailscale, etc.),
  no sudo. Write the instructions for those steps in the README instead.
- Any network server binds to 127.0.0.1 by default. LAN/Tailscale exposure must be opt-in and protected
  by an auth token, because this agent controls the whole Mac.
- Create the repo's own `.venv` (via `setup.sh`, item 12). Don't modify the existing venvs. The existing
  venvs are a reference for package versions (`../voice-agent/.venv/bin/pip freeze`,
  `../MCP/TTS/.venv/bin/pip freeze`); Python 3.12 is what they use. Models are already in the Hugging Face
  cache, so no re-download is needed.
- Commit after each finished item with a clear message. Keep `PROGRESS.md` up to date: for each item,
  status (todo / in progress / done / blocked), what changed, and how it was verified. Write it so a voice
  assistant can read a one-line status aloud.
- Test as you go (`tests/offline_test.py`, new tests, headless runs with `voice_agent.py --text/--say
  --mute-tts`). Fix what you break. If an item is blocked, write down why and move on.
- You may use subagents to parallelise.

## Items, in build order

### Phase 1: foundation
- **8. Read the stream continuously.** Today the app reads Claude's messages only inside a user turn
  (`query` then `receive_response`). Messages that arrive between turns (for example a background
  subagent finishing, then Claude speaking its result) stay buffered and appear after the next user
  message, and replies can fall one turn behind because `receive_response` stops at a stale
  ResultMessage. Run one long-lived reader over `receive_messages()` that pushes every message to the UI
  as it arrives. Turn boundaries come from ResultMessages, not from the query call.
- **1. Full access.** A "Full access" setting that runs the main agent with every permission
  (permission_mode bypassPermissions or the equivalent). Subagents get what the main agent grants them.
  Keep the per-tool toggles for when full access is off.
- **14. Popups.** Today any tool not on the allow list is silently denied, and AskUserQuestion is
  refused. Add UI popups for permission requests and for AskUserQuestion (show the options), answerable
  by click or by voice ("yes", "no", "option two"). Item 11's spawn approval reuses this.
- **10. No duplicate output.** The chat shows the spoken text (big bubble) and Claude's written text
  (small line), which are usually near-identical. Hide the written line when it only repeats the spoken
  text (fuzzy match), and update VOICE_PROMPT so Claude writes only things that can't be spoken (file
  names, code, lists).

### Phase 2: audio
- **4. Follow the system audio devices.** Speech must always come out of the current macOS default
  output, even after switching mid-conversation (e.g. to Bluetooth earphones). The same goes for the mic.
  PortAudio caches the device list at init, so reopening the stream isn't enough. Reinitialise
  sounddevice/PortAudio (or detect default-device changes) before each utterance and when the default
  changes.
- **2. Fix the robotic voice.** It happens on the Mac speakers too. Suspects: buffer underruns /
  generation falling behind (Player tracks `gap_samples`), `latency="low"`, hard joins between chunks,
  very short first chunks (FIRST_CHUNK_WORDS=10) hurting prosody, CPU/GPU contention with STT. The user
  accepts about 500 ms more latency for clean audio. Plan: pre-buffer about 500 ms before playback, use
  whole-sentence chunks (larger first chunk), a safer output latency, short crossfades / zero-crossing
  joins, and check sample rate handling. Verify objectively: render several long multi-sentence texts
  to WAV through the real pipeline (no speakers), measure gaps, discontinuities and clipping before and
  after, and include the numbers in PROGRESS.md.
- **3. Replay.** Don't save assistant audio. Each assistant message gets a speaker icon that regenerates
  the speech from its text.
- **16. Record the user's voice.** Save each utterance as an audio file next to its transcript (inside
  the chat's data dir, git-ignored), with a play button on the user's bubble. Keep everything by default,
  with a retention setting (keep forever / N days).
- **17. Custom vocabulary.** A user-editable corrections file (mis-hearing -> correct word, e.g.
  "cloud code"/"plot code" -> "Claude Code", "data scale"/"DD scale"/"TL scale" -> "Tailscale"), applied
  to every transcript, word-boundary and case-insensitive. Give Claude a tool (or instructions plus file
  access) to add entries when the user corrects a word or a mis-hearing is obvious from context.

### Phase 3: conversation flow
- **5. Live transcription.** Show the user's words in their bubble while they speak (re-transcribe the
  growing buffer every ~300-500 ms on a background thread; Parakeet is fast enough).
- **6. Keep listening while Claude works.** A new user message interrupts the current turn
  (`client.interrupt()`), and Claude restarts with the new input plus the earlier context.
- **7. Barge-in.** Talking over the voice stops speech at once (KOKORO_STOP_FILE exists for this) and
  interrupts the agent. Needs echo cancellation so the assistant's own voice doesn't trigger it: use the
  macOS voice-processing I/O unit if reachable, otherwise subtract or gate with the known playback
  signal. Make it a setting. Half duplex stays the fallback.
- **20. Smart end of turn (optional, setting on/off).** The existing silence slider stays. When on: at
  each pause, transcribe what's been said so far. If it ends in a filler or conjunction ("and", "uh",
  "um", "so", "like", "but", "because") or is clearly unfinished, wait about 3 s instead of the normal
  silence time. A small turn-detection model is optional.

### Phase 4: app control and UI
- **22. Right sidebar** containing: the **usage meter (18)** (session cost/tokens from ResultMessages
  and plan usage if obtainable, styled like Claude Code's usage view), the **Remote Control button
  (21)**, a **file browser/editor** for the orchestrator workspace's CLAUDE.md, `.claude/agents/` and
  `.claude/skills/` (13), and the **agent view (9/11)**.
- **19. Voice control of the whole app.** Expose app actions to Claude as tools (an in-process SDK MCP
  server is ideal): rename chat, new chat, switch chat, delete chat (with confirmation), change settings
  and tool toggles, mic on/off, open sidebar panels, replay a message.
- **13. Orchestrator workspace.** A template folder (`workspace-template/`) with CLAUDE.md,
  `.claude/agents/` and `.claude/skills/` examples, a setting to choose the workspace folder the
  orchestrator runs in, and a setup step that creates `~/claude-orchestrator` from the template if it
  doesn't exist (git init'd).
- **21. Remote Control toggle.** First find out whether Claude Code Remote Control can be enabled for an
  Agent SDK session (check the SDK, the bundled CLI's options and docs). If yes, wire up the sidebar
  button. If not, document why in PROGRESS.md and leave the button disabled with a tooltip.

### Phase 5: multi-agent and phone
- **9 + 11. Multi-agent orchestration.** The voice agent is the orchestrator. It can spawn agents, and
  those can spawn more (a tree of any depth). The app runs each agent as its own SDK session, acts as
  the message hub (agents can message parent, children and siblings through app-provided tools), and
  enforces configurable limits on depth and agent count. Every new agent at any level needs the user's
  approval first: a popup (item 14) saying which agent wants a helper and why, answered yes/no by voice
  or click. The agent view shows the live tree with status, current activity, messages and results.
  Results reach the orchestrator, which tells the user.
- **15. Phone web app.** Serve the UI to a phone browser. The phone streams mic audio to the Mac (Mac
  runs STT/TTS) and the Mac streams TTS audio back to the phone. Bound to localhost by default; opt-in
  LAN/Tailscale mode with an auth token. HTTPS is needed for phone mic access: support Tailscale's
  `tailscale serve`/cert, documented in the README (the user will install Tailscale). Make it installable
  to the home screen (PWA manifest).

### Phase 6: packaging
- **12. Repo + setup.** `setup.sh` (create .venv with Python 3.12, install pinned requirements,
  pre-download Kokoro, Parakeet and Silero VAD), `requirements.txt`, an updated `build_app.sh` for
  "Voice Agent Dev", and a README (architecture, setup, settings, phone/Tailscale steps). Keep models,
  .venv and recordings out of git. Point the default TTS dir at `tts/` in this repo. Do NOT push. The
  user decides public/private later. Check that no personal data or secrets are committed (flag the
  test WAVs in PROGRESS.md if they contain the user's voice).

## Done means
Every item is done or explicitly blocked with a reason in PROGRESS.md, all tests pass, `setup.sh` and
`build_app.sh` work, and the end of PROGRESS.md has a short "How to test" guide for the user plus a
two-sentence spoken summary.
