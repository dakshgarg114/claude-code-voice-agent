# CVA: Claude Code Voice Agent

**Talk to Claude Code. A hands-free voice agent and orchestrator for macOS.**

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/dakshgarg114/claude-code-voice-agent?label=release)](https://github.com/dakshgarg114/claude-code-voice-agent/releases/latest)
[![macOS 13+](https://img.shields.io/badge/macOS-13%2B-black?logo=apple)](#requirements)
[![Apple silicon](https://img.shields.io/badge/Apple%20silicon-M1%20or%20newer-blue)](#requirements)

<!-- TODO: add a screenshot or short GIF of the main window (chat + agent tree) as docs/images/cva-main.png
     (or .gif) and show it here: ![CVA](docs/images/cva-main.png). See docs/images/README.md. -->

You speak. Speech recognition on your Mac turns it into text. [Claude Code](https://docs.claude.com/en/docs/claude-code)
does the work in your project folder with all its usual tools. A voice on your Mac reads the answer back. You
can interrupt at any time, keep several chats going, and let Claude start helper agents for the long jobs
while you carry on talking.

```bash
curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash
```

**Contents:** [Why](#why) · [Features](#features) · [Requirements](#requirements) · [Install](#install) ·
[Updating and uninstalling](#updating) · [Using it](#using-it) · [Phone](#phone-access-with-tailscale) ·
[Privacy & security](#privacy--security) · [Troubleshooting](#troubleshooting) · [Architecture](#architecture) ·
[Development](#development) · [Roadmap](#roadmap) · [Credits](#credits)

## Why

- **Local-first and private.** Speech-to-text, voice detection, noise reduction, echo handling and the voice
  all run on your Mac (MLX on Apple silicon). Your audio never leaves the Mac. Only text goes to Claude.
- **Hands-free.** Talk naturally. A short pause sends what you said, and with barge-in on you can talk over
  Claude to stop it, even on the Mac's speakers.
- **Claude Code is the brain.** It isn't a separate chatbot. Every chat is a real Claude Code session, with
  its tools, skills, agents, MCP servers, slash commands and your Claude login.
- **An orchestrator, not just a chatbot.** Claude can start helper agents that work in parallel, start helpers
  of their own, and tell you when they're done.
- **You stay in control.** Permission requests and questions pop up (and you can answer them by voice). New
  helpers need your approval, and every tool call shows in the chat in plain words.
- **Open source**, MIT licensed.

## Features

**Voice**
- Live transcription: your words appear as you speak.
- Smart end of turn: it waits longer when you pause after "and…", "um" or "the file called…".
- Barge-in with echo cancellation: talk over Claude to stop it. On speakers, CVA uses macOS voice processing
  or its own echo gate, so its own voice doesn't count as you ([how](docs/barge-in.md)).
- Noise reduction (RNNoise) before speech detection and transcription.
- Replay any reply, and keep recordings of what you said (play button on your message; optional, with a
  retention period).
- Custom Words with near-miss correction ("clawed code" → Claude Code) ([details](docs/vocabulary.md)).

**Agents**
- The orchestrator: your main chat runs in a workspace folder (default `~/Desktop/Orchestrator`) set up with a
  `CLAUDE.md`, agent types and skills, and can start helpers for bigger jobs.
- Nested helpers: helpers can start their own helpers, within limits you set (how many at once, how deep).
- A live agent tree shows every helper and what it's doing. Open one to read its chat.
- Helpers keep running when the app quits and are picked up again at the next launch.
- New helpers ask for approval first, or turn on auto-approve. Ask "tell me when it's done" and CVA speaks up
  when a helper finishes.

**Chats**
- Several chats, each its own Claude Code session, all working in the background. The sidebar shows which are
  working, unread replies and popups waiting for you.
- Model picker per chat, and Claude Code's slash commands (`/compact`, `/clear`, `/context`, `/usage`, your
  custom commands and skills).
- A note in the chat when Claude Code compacts the conversation.

**Control**
- Permission and question popups, answered by click or voice ("yes", "option two").
- Full-access mode for when you don't want to be asked (off by default).
- A Tools tab listing every built-in tool and MCP server, with on/off switches and "asks first" or "allowed".
- Readable tool activity: "Terminal: run the tests", "Read file app.py", grouped and expandable.
- Voice control of the app: "new chat", "switch to Sonnet", "turn on barge-in", "open settings".
- Screen control (optional, off by default): Claude can take screenshots and click, scroll and type.

**Anywhere**
- The whole app on your phone over Tailscale (hands-free voice chat included), with an HTTPS address and a pairing QR code.
- Claude Remote Control: continue a chat from claude.ai or the Claude app (needs a claude.ai login).

**Housekeeping**
- Memory-safe: the voice models unload after 5 idle minutes (from about 2.2 GB to 0.3 GB) and reload in
  about a second when you talk.
- Reminders and scheduled tasks while the app is open ("remind me in 10 minutes to stretch").
- A usage panel for the 5-hour window, and auto-resume after a usage limit.
- In-app updates from GitHub releases, with checksum and signature checks.

## Requirements

- A Mac with **Apple silicon** (M1 or newer) and **macOS 13 Ventura or newer**. macOS 15+ is recommended:
  noise reduction needs it and turns itself off on older versions.
- A **Claude plan with Claude Code** (Pro or Max), or an Anthropic API key. You sign in once in the setup
  wizard. CVA uses the Claude Code CLI that comes with the Claude Agent SDK.
- **Disk:** about 4 GB: the app is about 0.85 GB, and the speech models download once on first launch (about 2.9 GB:
  Parakeet 2.5 GB and Kokoro 0.4 GB).
- **Memory:** while you talk, CVA uses about 2.2 GB (1.5 GB for speech recognition and the app, 0.7 GB for the
  voice), plus up to 0.2 GB per running chat. After 5 idle minutes it drops to about 0.3 GB. 16 GB of RAM is
  comfortable; 8 GB works if you keep other heavy apps closed.

## Install

### Install in 1 minute

You need a Mac with Apple silicon (M1 or newer), macOS 13 or later, and a Claude Pro or Max plan (or an
Anthropic API key).

1. Open **Terminal** (press ⌘ Space, type "Terminal", press Return), paste this line and press Return:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash
   ```
2. CVA opens by itself. Follow the short setup: sign in to Claude, allow the microphone, download the speech
   models (about 2.9 GB, once), say something to test, and pick voice or typing.
3. Talk to it.

**Downloaded the DMG instead?** Drag CVA to Applications and open it. If macOS says **"CVA" Not Opened**,
that's because CVA isn't notarized by Apple (it's a free open-source app). Click **Done** (not "Move to
Trash"), then:
1. open **System Settings** (Apple menu) > **Privacy & Security**;
2. scroll down to the line that says *"CVA" was blocked to protect your Mac* and click **Open Anyway**;
3. click **Open Anyway** again in the dialog and confirm with your password or Touch ID.

You only do this once. The Terminal install above skips this step entirely.

The details of each way to install follow.

### a) One line in Terminal (recommended)

```bash
curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash
```

It checks your Mac (Apple silicon, macOS 13+), downloads the latest release's `CVA.app.zip`, verifies it
against the release's `SHA256SUMS.txt`, checks the app inside (bundle id, version, code signature), installs
it into `/Applications` (or `~/Applications` if that isn't writable) and opens it. If CVA is already running it
asks it to quit first, and the old version is kept in `~/Library/Caches/CVA/app-backups/`. Files downloaded
with curl aren't quarantined, so you don't get the "CVA Not Opened" dialog. No sudo.

Options go after `bash -s --`:

```bash
curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash -s -- --version 1.4.0
```

| Option | What it does |
|---|---|
| `--version X.Y.Z` | install that release instead of the latest |
| `--dir DIR` | install somewhere else (default `/Applications`) |
| `--no-open` | don't open CVA afterwards |
| `--force` | reinstall the same version |
| `--uninstall` | remove CVA (your data is kept) |
| `--uninstall --purge` | also delete your chats, settings, caches and logs (asks first; `--yes` skips the question) |

Prefer to read it first? `curl -fsSLO https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh`,
read `install.sh`, then `bash install.sh`.

### b) The DMG from Releases

1. Download **CVA.dmg** from the [latest release](https://github.com/dakshgarg114/claude-code-voice-agent/releases/latest),
   open it, and drag **CVA** to Applications.
2. The first time you open it, macOS says **"CVA" Not Opened** (or "can't be opened"). CVA is ad-hoc signed,
   not notarized by Apple, and browsers mark downloads as quarantined. Either:
   - open **System Settings > Privacy & Security**, scroll down to the message about CVA, click **Open Anyway**,
     then confirm with **Open** (and your password or Touch ID); or
   - clear the quarantine flag in Terminal, then open it normally:
     ```bash
     xattr -dr com.apple.quarantine /Applications/CVA.app
     ```

### c) Build from source

You need Python 3.12 (for example via [uv](https://github.com/astral-sh/uv)) and the Xcode command line tools
(`xcode-select --install`).

```bash
git clone https://github.com/dakshgarg114/claude-code-voice-agent.git
cd claude-code-voice-agent
./setup.sh            # .venv, packages, models, default workspace (~/Desktop/Orchestrator)
./build_app.sh        # dist/CVA Dev.app: a native launcher that runs this folder's code
open "dist/CVA Dev.app"
```

`CVA Dev` keeps its own data (`~/Library/Application Support/CVA Dev`), so it can sit next to the release
app. More in [Development](#development).

### First run

A short setup walks you through it. Every step can be skipped, and you can run it again from
**Settings > About > Run setup again**:

1. **Welcome:** what CVA is.
2. **Claude sign-in:** checks whether Claude Code is signed in; **Sign in** opens a Terminal window that opens
   your browser, and the page updates by itself when you're done.
3. **Permissions:** Microphone (needed), plus Accessibility and Screen Recording (only for the optional screen
   control). Each has a status dot and a **Grant** button that opens the right System Settings page; the
   page re-checks by itself.
4. **Models:** downloads Parakeet (speech recognition, 2.5 GB) and Kokoro (the voice, 0.4 GB) with progress
   bars and **Retry**; voice detection is included in the app.
5. **Test:** a mic level meter, your words as you speak, and **Play test voice**.
6. **Finish:** voice or typing mode and the workspace folder (default `~/Desktop/Orchestrator`; it gets a
   `CLAUDE.md` and `.claude/`, and existing files are never overwritten). More options (speak replies, mic
   at launch, barge-in, full access, ...) are one click away.

## Updating

From 1.4.0, CVA updates itself. It checks GitHub at launch and once a day (turn that off in **Settings >
General > Check for updates automatically**, or press **Check for updates**). When a new version is out, a bar
offers **What's new · Update · Later**. Update downloads it, checks the SHA-256 and the code signature, quits,
swaps the app (the old one goes to `~/Library/Caches/CVA/app-backups/`) and reopens. You can also say "check
for updates" or "update CVA" (it asks first). Details: [docs/update-button.md](docs/update-button.md).

Or run the install line again: it installs the latest version over the old one, the same way.

Coming from 1.3.0 or older: install 1.4.0 once with the install line or the DMG. Later versions update from
inside the app.

### Uninstalling

```bash
curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash -s -- --uninstall
# also delete chats, settings, recordings, caches and logs (asks y/N):
curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash -s -- --uninstall --purge
```

By hand: quit CVA and delete `/Applications/CVA.app`. Your data is in:

| Path | What |
|---|---|
| `~/Library/Application Support/CVA` | chats, settings, custom words, recordings, schedules |
| `~/Library/Caches/CVA` | update downloads and app backups |
| `~/Library/Logs/CVA.log`, `~/Library/Logs/CVA-updater.log` | logs |
| `~/.cache/huggingface/hub/models--mlx-community--parakeet-tdt-0.6b-v2`, `…--Kokoro-82M-bf16` | the speech models (a shared cache; `--purge` leaves them) |
| `~/Desktop/Orchestrator` (or the folder you chose) | your workspace: your files, never deleted |

## Using it

**First conversation.** The mic turns on when the app opens (or click it). Say something like "what's in this
folder?" and pause for about a second: what you said is sent, Claude works, and you hear the answer. Press Esc
or Stop to interrupt, or just talk over it if barge-in is on.

**Things to say:**
- Work: "fix the failing test", "summarize the README", "start a helper to research note-taking apps and tell
  me when it's done", "what are my helpers doing?"
- Chats: "new chat", "switch to the trip chat", "what's happening in my other chats?", "rename this chat to
  Taxes", "compact this chat", "switch to Sonnet"
- The app: "turn on barge-in", "switch to typing mode", "mute the mic", "open settings", "play that again",
  "add Kubernetes to my custom words", "check for updates"
- Time: "remind me in 10 minutes to stretch", "every weekday at 9, summarize my inbox folder"
- The screen (when screen control is on): "check my screen", "click Allow"

**Modes.** **Voice**: talk and hear the replies. **Typing**: no mic and no speech; type and read (markdown). Switch
in Settings > General, or say "switch to typing mode".

**Keyboard:** ⌘N new chat, ⌘1–9 open a chat, ⌘[ / ⌘] previous/next chat, ⌘, Settings, Esc stop. Type `/` in
the message box for slash commands.

**The side panel** (top right) has **Usage** (the 5-hour window), **Remote** (Claude Remote Control),
**Agents & Skills** (the workspace's agent types and skills: add, edit, turn off), **Agents** (the live helper
tree) and **Schedules**.

**Settings** are in tabs ([all of them](docs/settings.md)):

| Tab | What's there |
|---|---|
| General | voice or typing mode, speak replies, show CVA in the notch, workspace folder, updates, run setup again |
| Audio | the mic and speaker in use (CVA follows the Mac's defaults), mic on at launch, pause to send, live transcription, smart end of turn, barge-in, echo cancellation, noise reduction, remove filler words, custom words, fix near-misses |
| Models | speech recognition models: installed, recommended, Hugging Face search, download, switch, delete, test on your recordings |
| Recording | keep my recordings, and for how long |
| Permissions & Security | full access, auto-approve helpers, helper limits, screen control, phone access |
| Tools | every tool and MCP server: on/off, asks first or allowed |
| Context | the main agent's system prompt text |
| Advanced | usage warm-up, auto-resume after limits, unload voice models after, running chats at once |
| Feedback | report a bug or an idea (pre-filled GitHub issue or email), optional diagnostics |
| About | who made CVA and why, links, version, run setup again |

## Phone access with Tailscale

Settings > Permissions & Security > **Phone access** serves the whole CVA window to your phone's browser, laid
out for a phone: chats, every Settings tab, Agents & Skills, helper agents, schedules, usage, popups, photos
(camera or library) and hands-free voice chat (you talk to the phone, Claude answers out loud on the phone, and
the Mac's mic pauses meanwhile). It's off by default, and a random token protects every request.

1. Install [Tailscale](https://tailscale.com) on the Mac and the phone, signed in to the same account.
2. Turn on **Phone access** (Who can connect: **Tailscale only**, the default).
3. Click **Set up secure address (Tailscale)** to get an `https://….ts.net` address. iPhone browsers (Safari and
   Chrome) only allow the microphone on HTTPS, so voice chat needs this address.
4. Click **Pairing QR…** and scan it with the phone's camera. Add it to the home screen to use it like an app.

Details, the other network options and using your own domain: [docs/phone-access.md](docs/phone-access.md).

## Privacy & security

- **What leaves the Mac:** the text of what you say and Claude's work go to Anthropic through Claude Code, under
  your Claude account's terms (plus screenshots, if you turn on screen control and Claude takes one). Your
  audio, recordings, chats and settings stay on the Mac. The models download once from Hugging Face. The update
  check asks GitHub's public API for the latest release (no account, no data about you); turn it off in
  Settings > General. Remote Control and Tailscale, when you turn them on, go through claude.ai and your
  tailnet.
- **The phone token:** anyone with the phone link (it includes the token) or the QR code can do everything the
  CVA window can on your Mac, settings included. Keep it to yourself; **Tailscale only** limits access to your own devices, and **LAN** opens it to
  your whole Wi-Fi (with a warning).
- **Full access** lets Claude and its helpers use every tool (edit files, run commands) without asking. Leave it
  off unless you trust the task; with it off, anything outside the allowed tools asks with a popup, and a popup
  nobody answers counts as "no" after 5 minutes. **Auto-approve helpers** lets helpers start without asking.
- **Screen control** is off by default. When on, Claude can read anything on screen, and its clicks and keys are
  real. It asks before clicking or typing in password fields or anything that looks like a payment, and every
  action shows in the chat. It needs Screen Recording and Accessibility permissions for CVA.
- Releases are ad-hoc signed, not notarized. The installer and the updater check each download's SHA-256
  against the release's `SHA256SUMS.txt` and verify the code signature. See [SECURITY.md](SECURITY.md) to
  report a problem.

## Troubleshooting

| Problem | What to do |
|---|---|
| **"CVA" Not Opened** / "can't be opened" | Use the install line, or System Settings > Privacy & Security > **Open Anyway**, or `xattr -dr com.apple.quarantine /Applications/CVA.app` (see [Install](#b-the-dmg-from-releases)). |
| It doesn't hear me | Allow the microphone for **CVA** in System Settings > Privacy & Security > Microphone (**CVA Dev** for the source build; **Terminal** or **Python** when run from Terminal). Then turn the mic off and on. |
| Wrong mic or speaker | CVA follows the Mac's default input and output and switches when they change (AirPods, a USB mic). Pick them in System Settings > Sound or the menu bar. Settings > Audio shows what's in use. |
| Claude hears itself on speakers | Use earphones, or keep Echo cancellation on **Auto**, or turn barge-in off (then the mic is ignored while Claude speaks). See [docs/barge-in.md](docs/barge-in.md). |
| Model download fails or stalls | Settings > General > Setup > Run setup again, and **Retry**. It needs about 3 GB free; downloads resume. |
| "You've hit your usage limit" | CVA pauses the chat and helpers and says when the limit resets. It asks "Resume?" then, or carries on by itself with **Auto-resume after usage limit** (Settings > Advanced). The Usage panel shows the 5-hour window. |
| Claude Code isn't signed in | Settings > General > Setup > Run setup again > **Sign in**, or run `claude` in Terminal once. |
| Something else | The log is `~/Library/Logs/CVA.log`. [Open an issue](https://github.com/dakshgarg114/claude-code-voice-agent/issues) with what you did and the relevant lines (check them for anything private first). |

## Architecture

```
 mic ─► voice processing / echo gate ─► RNNoise ─► Silero VAD ─► Parakeet/Whisper STT (MLX) ─► custom-word fixes
                                         (noise)    (turns, barge-in)                          │
                                                                                               ▼
 speakers ◄─ Kokoro TTS (MLX, one server) ◄─ Engine: one chat = one Claude Code session (Agent SDK) ─► Claude
                                                │   in-process tools: app control, voice, helpers, screen
 pywebview UI (chats, agents, settings) ◄──────┤
 phone web app (token, Tailscale HTTPS) ◄──────┤
                                                └─► helper agents: detached runners, each a Claude Code session
```

- `app/main.py`: the window and the API the page calls. `app/engine.py`: chats, sessions, the mic, popups, usage
  limits. `app/orchestrator.py`: the helper agent hub. `app/app_tools.py`: the tools Claude uses to control the app
  (and the screen). `app/voice.py`: the shared Kokoro voice. `app/ui/`: the web UI.
- `voice_agent.py`: the listening pipeline (VAD, end of turn, barge-in). `app/echo_guard.py`: telling your voice
  from CVA's own. `tts/server.py`: the Kokoro voice server. `native/launcher.c`: the app's executable.

## Development

```
app/                 the app: engine, UI (app/ui), tools, orchestrator, updater
tts/                 the Kokoro TTS server (an MCP server)
voice_agent.py       listening pipeline, and a terminal-only voice mode
native/              the native launcher (C)
workspace-template/  the default orchestrator workspace (CLAUDE.md, .claude/agents, .claude/skills)
scripts/release.sh   build the self-contained CVA.app, DMG, zip and checksums; install locally or over SSH
install.sh           the one-line installer
tests/               offline tests (fakes for Claude, audio and GitHub) and a few live ones
docs/                detail pages; docs/dev-history has the build plans and progress notes
```

- Run from source: `.venv/bin/python app/main.py`. Use `VOICE_AGENT_DATA_DIR=/tmp/cva-dev` for a separate set
  of chats and settings.
- Tests: see [tests/README.md](tests/README.md). Most run offline with fake Claude clients, muted audio and no
  mic or screen. `tests/run_ci.py` runs the light ones (what CI runs; the workflow is in [docs/ci](docs/ci)).
  Live tests make small requests with Claude Haiku.
- A self-contained release: `scripts/release.sh --version X.Y.Z --out build/release --dmg` writes `CVA.app`,
  `CVA.dmg`, `CVA.app.zip` and `SHA256SUMS.txt`.
- See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## Roadmap

- A speech-recognition model picker with a Models manager (download, switch, delete).
- Custom-word biasing inside Parakeet too (Whisper models already get them as a prompt).
- Notarization, so the DMG opens without the Gatekeeper step.
- Roll back automatically when a new version doesn't start.

## Credits

- [Claude Code](https://docs.claude.com/en/docs/claude-code) and the
  [Claude Agent SDK](https://docs.claude.com/en/api/agent-sdk/overview) by Anthropic.
- [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) text-to-speech by hexgrad (Apache 2.0), run with
  [mlx-audio](https://github.com/Blaizzy/mlx-audio).
- [Parakeet TDT 0.6B](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) speech recognition by NVIDIA
  (CC-BY-4.0), run with [parakeet-mlx](https://github.com/senstella/parakeet-mlx).
- [MLX](https://github.com/ml-explore/mlx) by Apple.
- [Silero VAD](https://github.com/snakers4/silero-vad) voice activity detection (MIT).
- [RNNoise](https://github.com/xiph/rnnoise) noise suppression by Xiph (BSD), via
  [pyrnnoise](https://github.com/pengzhendong/pyrnnoise) (Apache 2.0).
- [Handy](https://github.com/cjpais/Handy) by CJ Pais (MIT): the fuzzy custom-word matching approach.
- [pywebview](https://pywebview.flowrl.com), [python-build-standalone](https://github.com/astral-sh/python-build-standalone),
  [Tailscale](https://tailscale.com).

## License

MIT, see [LICENSE](LICENSE). The models and libraries above have their own licenses.
