# CVA – Claude Code Voice Agent

**CVA** (Claude Code Voice Agent; called "Voice Agent" before round 4) lets you talk to Claude Code out
loud on your Mac. You speak, Claude Code does the work with its normal
tools, and it answers in a natural voice. Everything except Claude itself runs locally on Apple
Silicon: voice detection, speech-to-text and text-to-speech.

## Architecture

```
mic ─▶ Silero VAD ─▶ Parakeet STT ─▶ Claude Agent SDK ─▶ kokoro-tts MCP server ─▶ speakers
       (end of turn)  (parakeet-mlx)  (Claude Code session)  (Kokoro-82M on MLX)
```

- **Silero VAD** detects when you start and stop talking. The silence length is a setting.
- **Parakeet** (`mlx-community/parakeet-tdt-0.6b-v2` via `parakeet-mlx`) turns your speech into text.
  A user-editable vocabulary file corrects common mis-hearings.
- **Claude Agent SDK** (`claude-agent-sdk`) runs one continuous Claude Code session. Every message is
  read from a long-lived stream, so results that arrive between your turns (for example a helper
  agent finishing) show up right away.
- **kokoro-tts** (`tts/server.py`) is an MCP server that Claude calls to speak (`mcp__kokoro-tts__speak`).
  It streams Kokoro-82M (`mlx-community/Kokoro-82M-bf16`) to the current macOS output device.
- **App** (`app/`): a pywebview desktop window (`app/main.py`, `app/engine.py`, `app/ui/`). It shows the
  chat and the agent tree and handles settings. In-process app tools (`mcp__app__*`) let Claude control
  the app.
- **CLI / core**: `voice_agent.py`.
- **Orchestrator workspace**: the folder the session runs in. It holds `CLAUDE.md`, `.claude/agents/`
  and `.claude/skills/`, created from `workspace-template/` (default `~/Desktop/Orchestrator`; installs
  that already use `~/claude-orchestrator` keep it).

## Install on another Mac (release app)

`CVA.dmg` holds a self-contained **CVA.app**: its own Python, every package, the
Claude Code CLI, the voice server and the workspace template are inside it. You don't need this repo,
Python, a `.venv` or Homebrew on that Mac. The speech models aren't inside; the setup wizard downloads
them (about 2.9 GB) on first launch.

**Requirements:** an Apple Silicon Mac (M1 or newer; on an Intel Mac the app says so and quits),
macOS 13 Ventura or later, internet on the first run (models and sign-in), and a Claude account
(Pro, Max, Team or Enterprise, or an Anthropic Console account).

1. **Copy the DMG over**: AirDrop `dist/CVA.dmg`, or put it on a USB stick or a shared drive.
2. **Install**: double-click the DMG and drag **CVA** onto **Applications**. Eject the DMG.
3. **First launch**: the app is ad-hoc signed, not notarized, so macOS blocks a plain double-click
   the first time. Do one of these:
   - In Terminal: `xattr -dr com.apple.quarantine "/Applications/CVA.app"`, then open it
     normally (the most reliable way), or
   - right-click (Control-click) the app in Applications > **Open** > **Open**, or
   - double-click it once, then System Settings > **Privacy & Security** > scroll down >
     **Open Anyway** next to "CVA was blocked" (on macOS 15 and later this is the way if
     right-click > Open doesn't offer Open).
4. **Setup wizard**: pick the workspace folder (default `~/Desktop/Orchestrator`), click Download for
   both speech models (progress bars; Retry if the network drops; Skip for now is fine too).
5. **Claude Code sign-in** (wizard step "Permissions and sign-in"): click **Sign in**. A Terminal
   window runs the app's own Claude Code CLI (`claude auth login`) and your browser opens; sign in
   with your Claude account, close Terminal and click **Check again**: it should say "Signed in". If
   that Mac already has Claude Code signed in, it shows "Signed in" straight away. (Manual way:
   `"/Applications/CVA.app/Contents/Resources/python/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude" auth login`.)
6. **Microphone**: macOS asks for the microphone the first time the mic turns on (the wizard's voice
   test, or the first time you talk). Click **Allow**. If you clicked Don't Allow: System Settings >
   Privacy & Security > Microphone > turn on CVA.
7. Finish the wizard and talk.

**Updating:** build a new DMG, quit CVA on the other Mac, drag the new app over the old one
(Replace) and clear the quarantine flag again. Settings, chats and models are kept. Because the app is
ad-hoc signed, macOS may ask for the microphone again after an update.

**Coming from "Voice Agent" (before the rename):** install CVA.app next to the old Voice Agent.app.
On its first launch CVA **copies** `~/Library/Application Support/Voice Agent/` to
`~/Library/Application Support/CVA/` (only if the CVA folder doesn't exist yet; the old folder is never
moved or deleted), so settings, chats, vocabulary and recordings carry over and the setup wizard doesn't
run again. The microphone permission belongs to the bundle id (now `local.cva`), so **macOS asks for
the microphone again**: click Allow. Once CVA works you can delete the old app and its folder.

The release app keeps its data in `~/Library/Application Support/CVA/` and logs to
`~/Library/Logs/CVA.log`. To uninstall, drag the app to the Trash and delete those two, plus
`~/Library/Caches/CVA/` and (for the models) `~/.cache/huggingface/hub/models--mlx-community--*`.

## Building the release (`build_release.sh`)

```bash
./build_release.sh                    # dist/CVA.app + dist/CVA.dmg
./build_release.sh --version 1.0.1    # set the version for this build
./build_release.sh --no-dmg           # only the .app
./build_release.sh --out build/test   # write somewhere other than dist/
.venv/bin/python tests/release_check.py   # verify both (silent; one haiku turn)
```

It copies a relocatable Python 3.12 (python-build-standalone: `$PBS_PYTHON`, else uv's managed
CPython 3.12, else it downloads the pinned build into `build/release/`) into
`Contents/Resources/python`, pip-installs the pinned `requirements.txt` and spaCy `en_core_web_sm`
3.8.0 into it, copies `app/`, `tts/`, `workspace-template/` and `voice_agent.py` under
`Contents/Resources/`, strips caches, test suites, headers, pip and Tk, compiles the native launcher
(`Contents/MacOS/CVA`, from `native/launcher.c`: it checks for Apple Silicon and macOS 13, then runs
the app with the bundled Python embedded in its own process, configured by
`Contents/Resources/launcher.cfg`, and logs to `~/Library/Logs/CVA.log`; because the bundle's own
executable is the process, macOS asks for the microphone, Accessibility, Automation and Screen
Recording for "CVA", not for "python3.12") and `Info.plist`, ad-hoc signs the bundle
(`codesign --force --deep --sign -`, then `codesign --verify`), and makes a UDZO DMG with an
Applications link (volume name "CVA"). Takes about 10 minutes; nothing outside the repo is
changed; `dist/CVA Dev.app` and the old pre-rename `dist/Voice Agent*.{app,dmg}` are never touched. `dist/` and `build/` are git-ignored.

**Bump the version:** change `DEFAULT_VERSION` at the top of `build_release.sh` (or pass
`--version X.Y.Z`). It goes into `CFBundleShortVersionString` and `Contents/Resources/VERSION`
(what the app reports); `CFBundleVersion` is the repo's commit count, so it rises by itself.

## Release script (`scripts/release.sh`)

Builds the release app and, optionally, installs it here and/or on another Mac:

```bash
scripts/release.sh                                   # build dist/CVA.app (like build_release.sh --no-dmg)
scripts/release.sh --version 1.3.0 --dmg             # with a version and the DMG
scripts/release.sh --install /Applications --open    # build, then quit-and-replace /Applications/CVA.app
scripts/release.sh --remote me@other-mac.local       # build, copy over SSH, install in its /Applications
scripts/release.sh --app dist/CVA.app --install ~/Applications   # install an existing build
scripts/release.sh --remote me@other-mac.local --dry-run          # show the commands, do nothing
```

Installing is quit-and-replace. If CVA is running from that folder it is asked to quit normally,
so it saves its running chats and helpers keep going, and it is stopped after 20 s if it doesn't.
A CVA running from anywhere else is left alone. The old bundle is moved to
`~/Library/Caches/CVA/app-backups/` (the last 3 are kept), the new one is copied in with `ditto`, the
quarantine flag is cleared, and `--open` starts it. User data in `~/Library/Application Support/CVA`
is never touched. `--remote` zips the app, copies it and this script with `scp`, and runs the same
install there. The other Mac only needs Remote Login (SSH) turned on and an Apple silicon Mac on
macOS 13+. macOS asks for the microphone again after a reinstall (the app is ad-hoc signed).

A later in-app **Update** button that pulls releases from GitHub, once the repo is public, is designed
in [docs/update-button.md](docs/update-button.md). It is not built yet.

**Release vs dev:** the same code runs both. Code inside an `.app/Contents/Resources` folder is the
release "CVA" (bundle id `local.cva`); run from source it is "CVA Dev" (`local.cva-dev`)
(`app/paths.py`; `VOICE_AGENT_DEV=1` forces dev, `VOICE_AGENT_RELEASE=1` forces release).

## Setup (from source)

Requirements: an Apple Silicon Mac, macOS 13 or later, Python 3.12, and a signed-in
[Claude Code](https://code.claude.com) (the Agent SDK bundles its own CLI and uses your login).

```bash
./setup.sh
```

`setup.sh` is safe to re-run, and it's quick when everything is already in place. It:

1. finds Python 3.12 (`python3.12` on PATH, uv-managed Pythons, or `uv python find 3.12`) and creates
   `.venv`. If none is found it prints install instructions.
2. installs `requirements.txt` and the spaCy model `en_core_web_sm` 3.8.0 that Kokoro's phonemizer
   needs.
3. links `tts/.venv` to `.venv` so the TTS server uses the same environment.
4. downloads Kokoro and Parakeet into the Hugging Face cache (`~/.cache/huggingface`) if they're
   missing. Silero VAD ships inside the `silero_vad` package.
5. creates the orchestrator workspace `~/Desktop/Orchestrator` from `workspace-template/` and
   git-inits it, but only if the folder doesn't exist. An existing folder is never touched. If you
   already have `~/claude-orchestrator` (the old default) and no `--workspace`, that one is kept.

Options: `--workspace DIR` (another workspace location), `--no-workspace`, `--no-models`,
`--force-pip`.

### First-run setup wizard

The first time the app opens (no `setup_completed` in its settings) a wizard covers the window:
welcome, workspace folder (default `~/Desktop/Orchestrator`; it adds `CLAUDE.md`, `.claude/agents/`
and `.claude/skills/` from the template without overwriting anything), speech model downloads
(Parakeet and Kokoro, with size, progress, Retry and "Skip for now"; models already in the Hugging Face
cache show as done), microphone permission (with a button for System Settings), a voice test (your
sentence is shown, not sent to Claude, and the app answers out loud; "Using headphones?" turns on
barge-in), default settings, and done. The mic stays off until the wizard is finished. Run it again
from Settings > "Run setup again". Installs from before the wizard whose settings already name an
existing workspace folder skip it (decided at load time; the settings file isn't rewritten).

## Running

**Desktop app (from source):**

```bash
.venv/bin/python app/main.py
```

**Desktop app (.app bundle):**

```bash
./build_app.sh          # builds dist/CVA Dev.app (does not launch it)
open "dist/CVA Dev.app"
```

The bundle runs the code in this folder with this folder's `.venv`, so keep the repo where it is.
Code edits take effect on the next launch. macOS asks for microphone access on first use (and again
after the rename, because "CVA Dev" has a new bundle id). On its first launch CVA Dev copies the old
`Voice Agent Dev` data folder (see "Where data lives"). The old `dist/Voice Agent Dev.app` is left in
place; delete it yourself once CVA Dev works.

**CLI:**

```bash
.venv/bin/python voice_agent.py                       # talk through the microphone
.venv/bin/python voice_agent.py --text                # type instead of speaking
.venv/bin/python voice_agent.py --text --mute-tts     # type, and don't play speech
.venv/bin/python voice_agent.py --say "hello" "what time is it?" --mute-tts   # scripted test run
```

Other flags: `--cwd DIR`, `--silence SECONDS`, `--model NAME`, `--allow TOOL...`, `--full-access`,
`--tts-dir DIR`. See `--help`.

**Tests:** `tests/offline_test.py` and the other scripts in `tests/` run against the WAV files in
`tests/`. They don't use the microphone. Set `KOKORO_MUTE=1` to keep the TTS server silent.
`tests/release_paths_test.py` checks the release/dev identity; `tests/release_check.py` verifies a
built release app and DMG (see "Building the release").

## Where data lives

| What | Where |
|---|---|
| Dev app chats, settings, vocabulary, voice recordings | `~/Library/Application Support/CVA Dev/` (`chats/`, `settings.json`, `vocabulary.json`, `recordings/`) |
| Helper agents (state, transcript, session, runner log) | `agents/<id>/` in the data folder (`agent.json`, `log.jsonl`, `runner.json`, `runner.log`) |
| Schedules, usage window | `schedules.json`, `usage_window.json` in the data folder |
| Dev app log | `~/Library/Logs/CVA Dev.log` |
| Models | `~/.cache/huggingface/hub/` |
| Orchestrator workspace | `~/Desktop/Orchestrator/` (changeable in the wizard and settings; older installs keep `~/claude-orchestrator/`) |
| Python environment | `.venv/` in this repo |
| Release app data / log / caches | `~/Library/Application Support/CVA/`, `~/Library/Logs/CVA.log`, `~/Library/Caches/CVA/` (Python bytecode and numba caches; never written into the bundle) |

The dev app ("CVA Dev", bundle id `local.cva-dev`) is fully separate from the release "CVA" app
(`local.cva`, built by `build_release.sh`): own name, bundle id, data folder and log. Before round 4
they were "Voice Agent Dev" (`local.research.voice-agent-dev`) and "Voice Agent" (`local.voice-agent`);
on the first launch after the rename each one copies its old data folder to the new one if the new one
doesn't exist (never moving or deleting the old one). The two can run side by side, but don't let both listen at once. The data folder can be overridden
with `VOICE_AGENT_DATA_DIR`. `.venv`, recordings, build outputs, model caches and user data are kept
out of git (see `.gitignore`).

## Settings

- **Full access**: Claude, and every helper agent it starts, may use any tool without asking. When off, the read-only tools are always allowed, the per-tool toggles (Edit files, Create files, Run commands) allow more, and anything else opens a permission popup.
- **Permission popups** (always on): a card above the input box for tool permissions, helper-agent approvals and Claude's multiple-choice questions. Answer by clicking, or by voice: "yes", "no", "go ahead", "option two", "the second one", or the option's name. Unanswered cards count as "no" after 5 minutes.
- **Barge-in** (off by default): talking over Claude stops its speech at once and interrupts the turn. Off = half duplex: the mic is ignored while Claude speaks.
- **Echo cancellation** (`aec_mode`, auto): with barge-in on, the mic goes through Apple's voice-processing echo canceller and Claude's voice is played through the same audio engine, so the mic doesn't hear it and barge-in works on the Mac's speakers. If that can't start, it falls back to the echo gate (only a confident voice clearly louder than the echo counts; best with headphones). Choose Auto, Voice processing or Echo gate; the log says which is active. Not tested with real audio yet: see PROGRESS.md "4.9 manual audio test".
- **Auto-approve helper agents** (`auto_approve_helpers`, off): new helpers start without the approval popup (still logged and shown in the tree).
- **Auto-resume after usage limit** (`auto_resume_after_limit`, off): when a usage limit stops Claude or a helper, a chat note says so with the reset time and the agent shows "paused: limit". On = it carries on by itself just after the reset; off = at the reset the chat asks "Resume <name>?" (Resume / Not now, by voice or click).
- **Warm up usage window** (`usage_warmup`, off): the 5-hour usage window starts at your first message, so the app sends one tiny hidden "hi" (Haiku, no tools, a throwaway session) at launch if no window is active and just after each reset while it's open. The Usage panel shows the window's start and next reset.
- **Smart end of turn** (off by default): at each pause, what you said so far is transcribed; if it ends in a filler or conjunction ("and", "um", "so", "because", "can you"...), the app waits about 3 s instead of the "Pause to send" time.
- **Keep my recordings**: every utterance is saved as FLAC in `~/Library/Application Support/CVA Dev/recordings/<chat>/`, with a play button on your message. Don't record / forever (default) / 1, 7, 30 or 90 days.
- **Custom vocabulary**: `vocabulary.json` in the data folder maps mis-hearings to the right words ("cloud code" -> "Claude Code", "tail scale" -> "Tailscale"...), applied to every transcript (whole words, any case). Edit it from Settings, or just correct Claude out loud: it adds entries itself. On top of that, near-misses of known names are corrected too ("clawed code" -> Claude Code, "C V A" -> CVA), using fuzzy matching adapted from the open-source dictation app [Handy](https://github.com/cjpais/Handy) (MIT), with safeguards so ordinary words are left alone; see [docs/vocabulary.md](docs/vocabulary.md).
- **Workspace folder**: where the orchestrator runs (default `~/Desktop/Orchestrator`, created by the setup wizard or `setup.sh` from `workspace-template/`). Change it in Settings, with the sidebar's folder button, in the wizard or by voice ("change the workspace to ..."). If the new folder has no `CLAUDE.md` or `.claude/`, you pick: **Copy the current setup**, **Move it**, **Start fresh from the template** or **Cancel**. Copy and move carry `CLAUDE.md`, `.claude/agents`, `.claude/skills` and Claude Code's project memory (`~/.claude/projects/<path-slug>/memory/`), never overwriting anything. The orchestrator session restarts in the new folder (a new chat; helpers stop).
- **Voice / Typing mode** (toggle in the top bar, or say "switch to typing mode"): voice mode is mic + short spoken replies; typing mode turns the mic and speech off and Claude writes full replies (markdown). Saved in the settings (`mode`).
- **Source folder** (`source_dir`, settings file only): the app tells the orchestrator where its own source code is (this repo, detected at runtime) along with its data dir, log, settings and models ("About this app" in its system prompt). Set this only if the detection is wrong.
- **Live transcription** (on): your words appear while you speak.
- **Phone access** (off) and **Allow LAN / Tailscale** (off): serve the app to a phone browser; the settings show the link with its token (`phone_enabled`, `phone_lan`, `phone_port` 8765, `phone_token`). See Phone / Tailscale below.
- **Voice control**: you can ask Claude to rename, switch, start or delete chats, change any of these settings (including phone access, LAN, auto-approve, auto-resume, warm-up and echo cancellation; full access and LAN still ask in a popup), turn the mic off, open sidebar panels, replay a message, switch voice/typing mode, change the workspace, or create, disable and delete agent types and skills.

## Helper agents

- The orchestrator hands long work to helper agents (`mcp__app__spawn_agent`); every new helper needs your OK (popup, by voice or click) unless **Auto-approve helper agents** is on. Helpers can start their own helpers (max depth and count in the settings).
- **Helpers survive app restarts.** Each helper runs in its own detached process (`app/agent_runner.py`), with its state, transcript and session id in the data folder. Quit or crash the app and they keep working; the next launch reattaches to them and delivers results that arrived meanwhile. A helper that died while the app was closed is never resumed by itself: you get a popup "<name> was interrupted. Continue from where it left off?" (Continue / Discard, by voice too). While the app is closed, a helper that needs a permission waits briefly, then carries on without it.
- **Results are quiet by default.** When a helper finishes or fails, its result goes to the orchestrator in the background: nothing appears in the chat and nothing is spoken. Ask "status" or "what did the clock agent say" to hear it. Say "tell me when it's done" when you start a task and the orchestrator sets `notify_when_done`, so that result is spoken as soon as it arrives; say it later about a running helper and it uses `mcp__app__notify_when_done`.
- **Agents panel** (right sidebar): a live tree with connector lines and collapsible parents. Colours, each with a label: green pulsing = working, yellow = done or waiting for its helpers, red = failed, blue = needs your approval.
- **Full tree**: the ⤢ Full tree button opens a full-screen tree of every agent, including the internal sub-agents helpers start themselves with the Task/Agent tool (marked "internal", read-only chat view). Esc closes it.
- **Agent view**: click an agent for a full-window transcript: its task, live activity (tool calls on one line, click to expand), helpers it started, and the result. Type at the bottom (or just talk, while the view is open) to message that agent directly, even after it finished; the main chat isn't touched, but the orchestrator can see the exchange when asked. Esc closes it.
- **Agents & Skills panel**: lists the workspace's agent types (`.claude/agents/`) and skills (`.claude/skills/`). New agent / New skill forms, view and edit, duplicate, disable/enable (moved to `disabled/`), delete (to the Trash), and **Start agent** to run a helper of that type with a task you type.

## Reminders and scheduled tasks

Say "remind me at 5 to call Sam", "remind me in 20 minutes to stretch", or "every weekday at 9, have a
helper check my inbox and tell me". Claude turns the time into an explicit local time or a cron
expression (`mcp__app__schedule_reminder`, `schedule_task`, `list_schedules`, `pause_schedule`,
`cancel_schedule`). A reminder appears as a chat note and is spoken in voice mode; a task starts a
helper (approval popup unless auto-approve is on; its result is quiet unless you asked to be told).
They're kept in `schedules.json` and run only while the app is open; at the next launch missed
reminders are shown and missed tasks ask "Run missed <task>?". The **Schedules** tab in the right
sidebar lists them with Pause / Resume, Edit and Delete.

## Phone / Tailscale

The Mac can serve the app to your phone's browser. The phone sends microphone audio to the Mac (the
Mac does speech-to-text, Claude and text-to-speech) and plays the voice the Mac streams back.

**Security model.** This agent can control your whole Mac, so:

- By default the phone server listens only on `127.0.0.1:8765` (`phone_port`). Nothing else on the
  network can reach it.
- LAN/Tailscale mode is opt-in (`phone_lan`), and every request must carry the auth token
  (`phone_token`, shown in settings). Anyone with the token can control the agent. Treat it like a
  password. To regenerate it, quit the app, delete `phone_token` from
  `~/Library/Application Support/CVA Dev/settings.json` and start the app again. The token is
  required on localhost too: the first load uses `?token=`, after that an HttpOnly, SameSite=Strict
  cookie. State-changing requests from another origin are refused.
- The phone can't turn phone access/LAN on or off, change the token, or switch on Full access, and it
  can't open Mac dialogs.
- Phone browsers only allow microphone access over HTTPS. The simplest way to get HTTPS is Tailscale,
  which also keeps the server off the public internet.

**Setup with Tailscale (recommended):**

1. Install Tailscale on the Mac: `brew install --cask tailscale` or the Mac App Store. Open it and log
   in.
2. Install Tailscale on the phone (App Store / Play Store) and log in with the same account.
3. In the Tailscale admin console (https://login.tailscale.com/admin/dns), turn on **MagicDNS** and
   **HTTPS Certificates**.
4. In the app settings, turn on phone access (`phone_enabled`) and copy the token. If you use
   `tailscale serve` (next step), the app can stay bound to `127.0.0.1`. Turn on `phone_lan` only if
   you want the phone to connect to the Mac's port directly.
5. On the Mac, publish the local server over HTTPS inside your tailnet only:

   ```bash
   tailscale serve --bg --https=443 http://127.0.0.1:8765
   tailscale serve status      # shows the https://<mac-name>.<tailnet>.ts.net URL
   ```

   To stop serving it: `tailscale serve --https=443 off`.
   (The app's server speaks plain HTTP itself; `tailscale serve` adds HTTPS with the tailnet's
   certificate. Plain `http://<lan-ip>:8765` with `phone_lan` on works for the chat, but phone
   browsers will refuse the microphone there.)
6. On the phone, open `https://<mac-name>.<tailnet>.ts.net/?token=<your token>`, allow the
   microphone, then use **Share > Add to Home Screen** for an app-like icon (it's a PWA).

**Phone layout.** On a phone the page switches to a phone-first layout: full-width chat, a top bar
(chats menu, chat name, status, voice/typing, agents), a bottom bar with the input, send and a big
round mic button, and full-screen sheets for chats, agents (plus Usage, Schedules and the other tabs),
the agent view and settings. Controls are touch-sized, nothing depends on hover, and it respects the
notch and home indicator. Added to the home screen it runs as a standalone app (CVA icon). The Mac
window keeps the desktop layout.

**Using it.** On the phone the mic button streams the phone's microphone (not the Mac's) to the Mac;
your speech goes through the same speech recognition, vocabulary and recordings as on the Mac. Tap
anywhere once so the browser allows sound: from then on, while the phone page is open, Claude's voice
plays on the phone instead of the Mac speakers (stop/interrupt work as usual). Close the page and
speech returns to the Mac.

How it works (`app/web_server.py`): `/` serves the same `app/ui/index.html` plus `phone_bridge.js`,
which replaces pywebview with `POST /rpc` (allowlisted methods only) and Server-Sent Events
(`/events`). Mic audio is posted to `/audio/in` as 16 kHz float32. The TTS server sends audio to a
local-only TCP port (`tts/remote_sink.py`, named in the file `KOKORO_SINK_FILE` while a phone listens),
and the phone receives it over `/audio/out`.

Use `tailscale serve`, not `tailscale funnel`. Funnel exposes the server to the public internet.

## Repository layout

```
voice_agent.py         CLI and core (STT, VAD, Agent SDK session)
app/                   desktop app (pywebview): main.py, engine.py, orchestrator.py (helper agents),
                       agent_runner.py (one detached helper), app_tools.py, app_info.py, paths.py,
                       library.py (agents & skills), setup_wizard.py, workspace.py, usage.py (limits,
                       usage window), schedules.py, aec.py (echo cancellation), labels.py,
                       ui/ (index.html, agents.js, library.js, wizard.js, phone_bridge.js)
tts/                   kokoro-tts MCP server
workspace-template/    template for the orchestrator workspace (CLAUDE.md, agents, skills)
docs/                  design notes (e.g. docs/remote-control.md)
tests/                 offline tests and test WAVs
setup.sh, build_app.sh, requirements.txt
build_release.sh       the self-contained release: dist/CVA.app + dist/CVA.dmg
```
