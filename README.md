# CVA: Claude Code Voice Agent

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Talk to [Claude Code](https://docs.claude.com/en/docs/claude-code) on your Mac, hands-free, and hear it
answer. CVA is a native macOS app. You speak, local speech recognition turns your words into text, Claude
Code does the work in your project folder with its usual tools, and a local voice speaks the reply.
Everything except Claude itself runs on your Mac: speech recognition, voice detection, noise reduction,
echo handling and text-to-speech.

- **Voice or typing.** Talk with live transcription, or type and read written replies (markdown).
- **Several chats at once.** Each chat keeps its own Claude Code session and keeps working in the
  background. The sidebar shows which chats are working, unread replies, and popups waiting for you.
- **Helper agents.** Claude can start helpers (their own Claude Code sessions) that work in parallel,
  start helpers of their own, and keep running when the app quits. A live agent tree shows them all.
- **Popups you answer by voice.** Permission requests and multiple-choice questions ("yes", "option two").
- **Barge-in, even on the Mac's speakers.** Talk over Claude to stop it. CVA knows exactly what it is
  playing, so its own voice coming back through the mic doesn't count as you.
- **Screen control (optional).** Claude can look at your screen and click, scroll and type, for example to
  approve a dialog a helper is stuck on, or when you say "check my screen". It asks before password
  fields and payments.
- **Your phone as a remote.** The same UI on your phone over Tailscale, with an HTTPS address and a
  pairing QR code.
- **Reminders and scheduled tasks**, a **model picker** and Claude Code's slash commands (`/compact`,
  `/clear`, `/context`, `/usage`, custom commands and skills).
- **Readable activity.** Tool calls appear as "Terminal: run the tests", "Read file app.py",
  "Click at 190, 246" and so on, grouped and expandable.

## How it works

```
        ┌──────────────────────────── CVA.app (one process: native launcher + embedded Python) ─────────────┐
 mic ──►│ voice processing* ─► RNNoise ─► Silero VAD + echo gate ─► Parakeet (MLX) ─► vocabulary fixes ─┐     │
        │   (*when it can)      (noise)    (turns, barge-in)        (speech to text)  (exact + fuzzy)   │     │
        │                                         ▲ what is playing                                      ▼     │
        │  pywebview UI (chats, agents, settings) │◄──── Engine: one ChatSession per chat ──► Claude Code CLI ──┼──► Claude
        │        ▲                                │      in-process MCP tools: app control,  (one per running chat)
        │        │ phone web app (token, Tailscale)│     voice, helpers hub, screen control  │                  │
        └────────┼────────────────────────────────┼──────────────────────────────────────────┼─────────────────┘
                 │                                └── one Kokoro TTS server (MLX) ──► speakers / phone
              phone                                   detached helper runners (agent_runner.py) ─► Claude Code
```

- `app/main.py`: the window and the API the page calls. `app/engine.py`: chats and sessions, the mic,
  speech recognition, popups, usage limits. `app/orchestrator.py`: helper agents. `app/app_tools.py`:
  the tools Claude uses to control the app (and the screen, when allowed). `app/ui/`: the web UI.
- `voice_agent.py`: the listening pipeline (VAD, end of turn, barge-in) and a terminal-only voice mode.
  `app/echo_guard.py`: telling your voice from CVA's own on speakers. `tts/server.py`: the Kokoro voice
  (an MCP server). `native/launcher.c`: the app's executable.
- `workspace-template/`: the default orchestrator workspace (`CLAUDE.md`, `.claude/agents`, `.claude/skills`).

## Requirements

- A Mac with **Apple silicon** (M1 or newer) and **macOS 13 or newer**. macOS 15+ is recommended:
  noise reduction's library needs it, and turns itself off on older versions.
- **[Claude Code](https://docs.claude.com/en/docs/claude-code), logged in** with a Claude subscription
  (Pro or Max) or an API key. Run `claude` in Terminal once and sign in. CVA uses the Claude Code CLI that
  ships with the Claude Agent SDK, and your login.
- About **3 GB of disk** for the models (Parakeet 0.6B, Kokoro 82M, Silero VAD). They download once, on
  first launch.

## Install (release DMG)

1. Download **CVA.dmg** from the [latest release](https://github.com/dakshgarg114/claude-code-voice-agent/releases/latest).
2. Open it and drag **CVA** to Applications.
3. **The first time, open it with right-click → Open**, then Open again. The app is ad-hoc signed, not
   notarized by Apple, so a plain double-click shows "CVA can't be opened". If macOS still refuses, go to
   System Settings → Privacy & Security, scroll down, and click **Open Anyway** next to the CVA message.
4. The setup wizard picks a workspace folder (default `~/Desktop/Orchestrator`), downloads the models,
   checks the microphone, runs a short voice test and sets the defaults. Allow the microphone when macOS
   asks for "CVA".

### Updates

From 1.4.0, CVA updates itself from this repo's GitHub releases. It checks at launch and once a day; turn
that off in **Settings > General > Check for updates automatically**, or press **Check for updates**
there. Settings shows your version, the latest release and when it last checked. When a newer version
exists, a bar at the top says "CVA 1.x is available" with **What's new**, **Update** and **Later**, and
the notes window has **Skip this version**. You can also say "check for updates" or "update CVA". CVA
asks you to confirm first.

**Update** downloads `CVA.app.zip` from the release, checks its SHA-256 against the release's
`SHA256SUMS.txt`, and checks that the app inside is CVA (bundle id `local.cva`, the right version, an intact
code signature). Then CVA quits and a small helper swaps the app. The old one goes to
`~/Library/Caches/CVA/app-backups/` (the last 3 are kept). The helper clears the quarantine flag and opens
the new one. Your chats, settings and helpers are not touched (helpers keep running). If anything fails,
nothing is replaced, and the bar offers to open the release page so you can install it by hand.

**Coming from 1.3.0 or older:** install 1.4.0 by hand once (download CVA.dmg and replace the app). Later
versions update from inside the app. Your chats and settings are kept in
`~/Library/Application Support/CVA`. The developer build (CVA Dev) doesn't install updates: update it from
source with `git pull`, `./setup.sh` and `./build_app.sh`.

## Build from source

You need Python 3.12 (for example via [uv](https://github.com/astral-sh/uv)) and the Xcode command line
tools (`xcode-select --install`, for `clang`).

```bash
git clone https://github.com/dakshgarg114/claude-code-voice-agent.git
cd claude-code-voice-agent
./setup.sh            # .venv, packages, models, default workspace (~/Desktop/Orchestrator)
./build_app.sh        # dist/CVA Dev.app: a native launcher that runs this folder's code
open "dist/CVA Dev.app"
```

You can also run it straight from Terminal with `.venv/bin/python app/main.py`. Use
`VOICE_AGENT_DATA_DIR=/tmp/cva-dev` to keep a separate set of chats and settings while developing.

**A self-contained app** (bundled Python, nothing to install on the target Mac):

```bash
scripts/release.sh --version 1.4.0 --out build/release --dmg      # CVA.app, CVA.dmg, CVA.app.zip, SHA256SUMS.txt
scripts/release.sh --version 1.4.0 --install /Applications --open # build, then quit and replace the installed app
scripts/release.sh --remote me@other-mac.local                     # copy and install on another Mac over SSH
```

## Using it

- Click the mic (or let it start at launch) and talk. A pause of about a second sends what you said.
  **Smart end of turn** (on by default) waits longer when you stop after "and…", "um", "the file called…".
  Esc or Stop interrupts Claude.
- Ask for anything Claude Code can do: "what's in this folder?", "fix the failing test", "start a helper to
  research note-taking apps and tell me when it's done".
- Control the app by voice: "new chat", "switch to the trip chat", "what's happening in my other chats?",
  "switch to Sonnet", "compact this chat", "turn on barge-in", "remind me in 10 minutes to stretch",
  "check my screen".
- Shortcuts: ⌘N new chat, ⌘1–9 open a chat, ⌘[ / ⌘] previous/next chat, ⌘, Settings. Type `/` in the
  composer for slash commands.

## Settings

Settings are in tabs. Switches and segmented controls work the same on the Mac and on the phone.

- **General**: voice or typing mode, speak replies, the workspace folder, run setup again.
- **Audio**: the devices in use (CVA follows the Mac's default input and output), mic on at launch, pause
  to send, live transcription, smart end of turn, barge-in and echo cancellation (Auto / Voice processing /
  Echo gate), noise reduction, custom vocabulary, fix near-misses ("clot code" → Claude Code).
- **Recording**: keep your recordings, and for how long.
- **Permissions & Security**: full access, auto-approve helpers, helper limits, **screen control** (with the
  status of its two macOS permissions and buttons to open them), phone access, who can connect, the secure
  address and the pairing QR code.
- **Tools**: every built-in tool and MCP server Claude can use, their live status, on/off switches, and
  "asks first" or "allowed".
- **Advanced**: usage-window warm-up, auto-resume after usage limits, unload the voice models after N minutes
  (frees about 2 GB when idle), how many chats run at once.

## Barge-in on speakers

With earphones, Claude's voice never reaches the mic. On the Mac's speakers it does. CVA handles this in
layers:

1. Apple's voice-processing echo canceller, when macOS can start it for your mic and speaker pair.
2. Always: the TTS server tells CVA exactly what it plays and when it reaches the speaker. An echo gate
   learns how loud CVA's echo comes back in your room, per frequency band. It only counts a sound as you
   when it is clearly louder than that.
3. A quick transcript check: if what the mic heard is just what CVA was saying at that moment, it's ignored.

In offline tests with simulated laptop-speaker echo, the gate had no false interruptions in 96 runs and caught
every interruption by a normal speaking voice, about half a second after the first word.

## Phone (Tailscale)

Settings → Permissions & Security → **Phone access** serves the same UI to your phone's browser, with a phone
layout and a big mic button, and it can be installed as an app. A random token protects every request.

- **Who can connect**: **Tailscale only** (default: your own devices on your tailnet), **This Mac**, or
  **LAN** (your whole Wi-Fi network, with a warning).
- **Set up secure address (Tailscale)** runs `tailscale serve` and gives you an `https://….ts.net` address.
  Phone browsers only allow the microphone on HTTPS.
- **Pairing QR…** shows a QR code of the link and token: scan it once with the phone's camera.

Details, and how to use your own domain instead (advanced), are in [docs/phone-access.md](docs/phone-access.md).

## Screen control

Off by default. When you turn it on (Settings → Permissions & Security), Claude gets tools to take
screenshots and to click, scroll, type and press shortcuts. Every action shows in the chat. It asks you
before clicking a password field or anything that looks like a payment, and before typing into a password
field. macOS security prompts ignore synthetic clicks on purpose, so CVA alerts you to click those yourself.
It needs two macOS permissions for CVA: **Screen Recording** and **Accessibility**. The settings show their
status and open the right page in System Settings.

## Privacy

- Speech recognition, voice detection, noise reduction, echo handling and the voice all run locally (MLX on
  Apple silicon). Your audio never leaves the Mac. Only the text of what you say (and screenshots, if you
  turn on screen control and Claude takes one) goes to Claude through Claude Code, under your Claude
  account's terms.
- Your recordings, chats, settings and vocabulary stay in `~/Library/Application Support/CVA`. Recording
  your voice can be turned off or limited in Settings → Recording.
- The phone server is off by default, needs a token, and listens only on this Mac and your Tailscale address
  unless you choose LAN.
- Claude asks before using tools that change things, unless you turn on full access. Helpers need your
  approval unless you turn on auto-approve.

## Development

- Tests live in `tests/` (see [tests/README.md](tests/README.md)). Most run offline with fake Claude clients,
  muted audio, no mic and no screen access. A few "live" tests make small requests with Claude Haiku. The light
  ones (`tests/run_ci.py`) are what CI runs; the workflow is in [docs/ci](docs/ci).
- `docs/` has notes on phone access, vocabulary matching, Remote Control and the planned in-app updater.
  `docs/dev-history/` has the build plans and progress notes from each development round.
- See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and [CHANGELOG.md](CHANGELOG.md).

## Credits

- [Claude Code](https://docs.claude.com/en/docs/claude-code) and the
  [Claude Agent SDK](https://docs.claude.com/en/api/agent-sdk/overview) by Anthropic.
- [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) text-to-speech by hexgrad (Apache 2.0), run with
  [mlx-audio](https://github.com/Blaizzy/mlx-audio).
- [Parakeet TDT 0.6B](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) speech recognition by NVIDIA
  (CC-BY-4.0), run with [parakeet-mlx](https://github.com/senstella/parakeet-mlx) and
  [MLX](https://github.com/ml-explore/mlx).
- [Silero VAD](https://github.com/snakers4/silero-vad) voice activity detection (MIT).
- [RNNoise](https://github.com/xiph/rnnoise) noise suppression by Xiph (BSD), via the
  [pyrnnoise](https://github.com/pengzhendong/pyrnnoise) build (Apache 2.0).
- [Handy](https://github.com/cjpais/Handy) by CJ Pais (MIT): the fuzzy custom-word matching approach
  (see [docs/vocabulary.md](docs/vocabulary.md)).
- [pywebview](https://pywebview.flowrl.com), [python-build-standalone](https://github.com/astral-sh/python-build-standalone),
  [Tailscale](https://tailscale.com).

## License

MIT, see [LICENSE](LICENSE). The models and libraries above have their own licences.
