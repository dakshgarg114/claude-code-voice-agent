# Build plan, round 5: CVA phase 2

Rounds 1–4 are done (see PROGRESS.md and BUILD_PLAN_*.md). The user agreed these items by voice on
2026-11-29. Build them overnight while the user sleeps. The supervisor restarts you after usage-limit
stops, so make progress survive a stop at any moment.

Repo: `/Users/daksh/Desktop/Research/claude-voice-agent` (remote: private GitHub
`dakshgarg114/claude-code-voice-agent`).

## Ground rules (must follow)

- Work only inside this repo, except where an item explicitly says otherwise. Don't modify
  `~/Desktop/Research/voice-agent`, `~/Desktop/Research/MCP/TTS`, `~/.claude.json` or `~/.claude/settings*.json`.
- **Running apps are off-limits.** The installed `/Applications/CVA.app` and the dev app running from
  source (`.venv/bin/python app/main.py`) are both live. One of them is the user's orchestrator and is your
  parent. Never kill, quit, restart or overwrite them, and never edit their data dirs
  (`~/Library/Application Support/CVA`, `.../CVA Dev`, `.../Voice Agent`, `.../Voice Agent Dev`). Never overwrite
  `/Applications/CVA.app`, `dist/CVA.app` or `dist/Voice Agent Dev.app`. Test from source with throwaway data dirs
  (`VOICE_AGENT_DATA_DIR`, or the round-4 equivalent), and build test bundles into `build/`. You may *read*
  the running apps' memory (`footprint`, `vmmap`, `ps`) for item 5.1.
- No audio through the speakers (the user is asleep), and don't open the mic. Use muted TTS, the WAVs in
  `tests/` and no-mic test modes. Live Claude tests use `claude-haiku-5-5`.
- No `git push`, no GitHub repo creation, releases or tags, no sudo, no system installs, and no SSH or
  network connections to other machines. New pip packages are allowed only when an item needs them (e.g. a
  denoiser). Pin them in requirements.txt, say why in PROGRESS.md, and prefer small, MIT/BSD/Apache-licensed,
  Apple-silicon-friendly ones.
- Commit after each item (or a meaningful part of one). Add a "Round 5" section to PROGRESS.md: one line
  per item, status / what changed / how verified, readable aloud. Keep all existing tests passing and add
  tests for new behaviour.
- At most 2 subagents at a time. Don't stop to ask questions: make sensible decisions and note them in
  PROGRESS.md.
- When everything is done or explicitly blocked, finish PROGRESS.md (Round 5 how-to-test list plus a
  two-sentence spoken summary), commit, then create the file `build/round5.done`. Create it only then.

## Items, in build order

### Batch 1

#### 5.1 Memory leak (high priority). Target: the whole app within 3–4 GB
Measured 2026-11-29 with `footprint`: the main app process (`app/main.py`) was **12 GB** in both the dev
app (up about 11 h) and `/Applications/CVA.app` (up about 3 h). About 11 GB of it was **"IOAccelerator
(graphics)" in about 7,800 regions**, which is GPU/Metal memory and almost certainly MLX in the main
process (Parakeet STT runs every ~0.4 s for live transcription, on inputs of varying length). Each TTS
server is about 680 MB, and the Claude CLI is under 200 MB. Likely cause: MLX's buffer cache growing
without bound. Find the real cause, then fix it (e.g. `mx.set_cache_limit`, `mx.clear_cache()` after
transcriptions, no arrays kept alive by partial transcripts, bounded caches anywhere else). Also look at
the extra TTS server the app starts for replay (about 680 MB). Share one if you can. Verify with a
long soak test from source: feed the test WAVs and partial transcriptions for at least 10 minutes,
sample `phys_footprint` over time, and record the numbers in PROGRESS.md (before and after; memory must
plateau).

#### 5.2 Unload models when idle
After N minutes without use, unload the STT (Parakeet), VAD and TTS (Kokoro) models and free their
memory. Reload them on demand when the user next talks or the agent next speaks. New setting **Unload
voice models after (minutes)**, default **5** (0 = never). It's covered by `change_setting`. Make sure
the first utterance after an unload isn't lost: buffer it while STT reloads. Measure the reload latency
and RAM when idle, and record both.

#### 5.3 Background noise reduction for the mic
Real-time denoising before VAD and STT (RNNoise or DeepFilterNet, or similar; pick by quality, latency,
licence and ease of install on Apple silicon). New setting **Noise reduction** (on by default if it
measurably helps). Verify by mixing noise into the test WAVs and comparing VAD false triggers and the
transcripts with it on and off. Consider a slightly higher VAD start threshold only if the measurements
support it. Make sure it composes with the round-4 voice-processing echo cancellation.

#### 5.4 Chats keep running in the background
Today, switching chats stops the previous chat's session and its helper agents. Instead:
- Every chat keeps its own live session and helpers.
- The sidebar shows a **green dot** while a chat is working, and an **exclamation mark / unread count**
  when it has new replies.
- Background chats never speak and never take the mic. Only the chat on screen talks. Opening a chat
  **shows** its new replies and doesn't speak them.
- Extras (agreed):
  - A one-line status under each chat title.
  - A small toast when a background chat finishes or fails.
  - Permission and question popups from background chats wait on that chat with a badge instead of
    stealing focus.
  - A Stop button for each chat.
  - Each chat keeps its own draft and scroll position.
  - Keyboard shortcuts: Cmd+1–9, and Cmd+[ / ] for previous/next chat.
  - Voice/app tools: "switch to the X chat", and "what's happening in my other chats?" (a short summary).
  - A setting that limits how many chats run at once.
  - Running chats resume after an app restart.
- Watch RAM: share the voice models across chats, with one Claude CLI per active chat.

#### 5.5 Agent hub: parent finished too early
Seen in a nested-agent demo: a parent helper ("coordinator") was marked done when its turn ended, with
the final result "Got the owl facts. Still waiting on poet.", before its child "poet" finished. Fix it so
that a child's result reaching a parent whose turn has ended wakes the parent for another turn. A parent
doesn't count as done, and doesn't deliver a final result, while it still has running children (unless
it explicitly stops them). Also, reusing an existing agent name silently became "coordinator-2". Return
a clear message instead, or make the renaming explicit. Add a test with a nested tree (haiku).

#### 5.6 Model picker and Claude Code commands in the chat
- A **model picker in the main chat** (near the composer) that shows the current model and switches it
  (Opus / Sonnet / Haiku / Fable; use the SDK's model switching, not a restart if avoidable). Each helper
  shows its model in the Agents tab and the tree, and `spawn_agent` accepts an optional model.
- **Slash commands** typed in the composer, with autocomplete: `/compact [focus]`, `/clear`, `/context`,
  `/cost` or `/usage`, `/model`, plus project/user custom commands and skills. Find out which ones the
  CLI accepts as messages in stream-json mode, and implement the rest natively.
- Voice equivalents through app tools ("compact this chat", "switch to Sonnet").
- The Usage tab already shows context use, so don't add another meter. Do show a notice in the chat when
  auto-compact happens.

#### 5.7 Readable tool activity in the chat
Raw names like `mcp__kokoro-tts__speak` and `mcp__app__rename_chat` mean nothing to the user. Changes:
- Friendly label and icon per tool (Terminal with the command's description, Read file, Edit file, Web
  search, Speak, Rename chat, Start helper, Reminder, …). For MCP tools, show "server › tool" in plain words.
- Collapsible details showing input and output, and a clear error state.
- Hide routine speak calls, since the spoken text is the reply.
- Group consecutive calls ("ran 3 commands").
- Refusals and interruptions appear as small, clear notices.

### Batch 2

#### 5.8 Settings in tabs
Split Settings into tabs (grouping approved by the user):
- **General:** speak replies, mode, workspace.
- **Audio:** devices, barge-in/echo cancellation, pause to send, smart end of turn, live transcription,
  noise reduction.
- **Recording:** record my voice, retention.
- **Permissions & Security:** full access, tool toggles, auto-approve helpers, agent limits, phone/LAN.
- **Advanced:** usage warm-up, auto-resume, model unload timeout, and anything else.
- Plus the new **Tools** tab (5.9).
Works on the phone layout too.

#### 5.9 Tools tab
List every tool the agent can use:
- Built-in tools (Terminal/Bash, Read, Edit, Write, Grep, Glob, Web search, Web fetch, Agent, …).
- Each connected MCP server (kokoro-tts, the app's own tools, the user's other MCP servers), with its
  status (connected/failed) and its tools.
- On/off toggles, merged with the existing per-tool toggles.

Found during a review: in a CVA session the **Grep** tool wasn't available ("No such tool available:
Grep"). Find out why (allowed/disallowed tool lists, tool search settings, …) and fix it, so the tool set
matches what Settings says.

#### 5.10 Better custom vocabulary (learn from Handy)
Study how the open-source dictation app Handy (github.com/cjpais/Handy, MIT) implements custom words.
Read its source, e.g. a shallow clone into `build/handy-src` (git-ignored). It appears to use fuzzy
matching (edit distance and/or phonetic) rather than exact replacement. Adopt the best approach on top of the
current exact-replacement vocabulary: correct near-misses of known terms, with safeguards against
over-correcting common words. Document the approach, credit Handy, and add tests with real
mis-hearings from this project ("cloud code", "plot code" → Claude Code; "data scale", "DD scale" →
Tailscale; "C V A" → CVA).

#### 5.11 Permissions should name CVA, not python3.12
macOS asks for Accessibility (and Microphone, Automation, Screen Recording) for "python3.12" instead of
CVA, because the bundle's launcher execs the bundled Python. Build a small native launcher (compiled with
clang into `Contents/MacOS`) that embeds or spawns Python so that macOS attributes the permissions to the
CVA bundle id (e.g. embed libpython, or use `responsibility_spawnattrs_setdisclaim` / an equivalent
approach). Update `build_release.sh` and `build_app.sh`. Verify on a test bundle in `build/` (e.g. check
with `tccutil`/`codesign -dv` and that the mic prompt names the bundle; if verifying needs a human click,
write exact manual steps in PROGRESS.md). Don't touch `/Applications/CVA.app`. Note in the how-to-test
list that the user should remove the Accessibility grant for python3.12 afterwards.

#### 5.12 Release script
`scripts/release.sh`: build the release app (reuse `build_release.sh`), then optionally install it to a
given Applications folder: quit-and-replace with a backup of the old bundle, keeping user data. Also
optionally copy and install it to another Mac over SSH (`--remote user@host.local`). Document it in the
README. Test only with a temporary destination folder. Don't install over `/Applications/CVA.app` and
don't connect to any other machine. Also design (and document) a later in-app "Update" button that pulls
releases from GitHub once the repo is public. Don't implement the network part now.

#### 5.13 Open-source-ready export (MIT)
Make a polished open-source version without touching this repo's history:
- Create a clean export in `/Users/daksh/Desktop/Research/claude-voice-agent-public` with a **fresh git
  history** (one initial commit, author from the existing git config).
- Exclude:
  - personal material: the user's voice WAVs (replace test audio with synthetic Kokoro-rendered or
    clearly licensed audio, and fix the tests);
  - all BUILD_PLAN*.md, PROGRESS.md, `scripts/start_builder.sh` and the supervisor;
  - build logs;
  - hard-coded `/Users/daksh` paths and anything else personal (scan for names, emails, tokens and
    absolute home paths).
- Add an MIT LICENSE, a clean README (what it is, architecture diagram, requirements, setup, usage,
  settings, phone/Tailscale, privacy notes, credits including Kokoro, Parakeet, Silero, Handy),
  CONTRIBUTING.md, a sensible `tests/` layout, and a `.gitignore`.
- Write a privacy scan report in PROGRESS.md.
- Don't create a remote or push. The user decides public/private later.

#### 5.14 Orchestrator skills and agents repo (prepare only)
The user wants a separate repo for the orchestrator's CLAUDE.md, `.claude/agents/` and `.claude/skills/`.
Prepare it in `/Users/daksh/Desktop/Research/cva-orchestrator-kit`, starting from this repo's
`workspace-template/`:
- Add a README explaining how CVA uses it and how to point CVA's workspace at it, an MIT LICENSE, and
  `.gitignore`. Git init and commit there.
- Don't modify the user's live workspace folder(s) and don't push.
- Note in PROGRESS.md how the user can move their live workspace into it.

## Done means
Every item is done or explicitly blocked with a reason in PROGRESS.md, all tests pass, the dev app still
starts from source, and `build/round5.done` exists.
