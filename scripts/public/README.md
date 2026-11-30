# CVA: Claude Code Voice Agent

Talk to [Claude Code](https://docs.claude.com/en/docs/claude-code) on your Mac, hands-free, and hear
it answer. CVA is a native macOS app. You speak, local speech recognition turns your words into text,
Claude Code does the work in your project folder with its usual tools, and a local voice speaks the
reply. Everything except Claude itself runs on your Mac: speech recognition, voice detection, noise
reduction and text-to-speech.

- **Voice or typing.** Talk with live transcription, or type with written replies (markdown).
- **Several chats at once.** Each chat keeps its own Claude Code session and keeps working in the
  background. The sidebar shows which ones are working, unread replies, and popups waiting for you.
- **Helper agents.** Claude can start helpers (their own Claude Code sessions) that work in parallel,
  start helpers of their own, and keep running when the app quits. There's a live agent tree.
- **Popups you answer by voice.** Permission requests and multiple-choice questions ("yes", "option two").
- **Barge-in.** Talk over Claude to stop it. It uses macOS voice processing for echo cancellation.
- **Reminders and scheduled tasks**, a **phone web app** (works over Tailscale), the **model picker**
  and Claude Code's slash commands (`/compact`, `/clear`, `/context`, `/usage`, custom commands and skills).
- **Readable activity.** Tool calls appear as "Terminal: run the tests", "Read file app.py", and so
  on, grouped and expandable.

## Architecture

```
        ┌──────────────────────────── CVA.app (one process, native launcher + embedded Python) ───────────┐
 mic ──►│ RNNoise ─► Silero VAD ─► Parakeet (MLX) ─► vocabulary fixes ─┐                                    │
        │  (noise)    (turns)      (speech to text)  (exact + fuzzy)   │                                    │
        │                                                              ▼                                    │
        │  pywebview UI (chat, agents, settings) ◄──── Engine: one ChatSession per chat ──► Claude Code CLI │──► Claude
        │        ▲                                      │  in-process MCP tools: app control,  (one per running chat)
        │        │ phone web app (FastAPI, token)       │  kokoro-tts (forwarded), helpers hub │
        └────────┼──────────────────────────────────────┼──────────────────────────────────────────────────┘
                 │                                      ├─► one Kokoro TTS server (MLX) ─► speakers / phone
              phone                                     └─► detached helper runners (agent_runner.py) ─► Claude Code
```

- `app/main.py`: the window and the API the page calls. `app/engine.py`: chats and sessions, the
  mic, speech recognition, popups and usage limits. `app/orchestrator.py`: helper agents.
  `app/app_tools.py`: the tools Claude uses to control the app. `app/ui/`: the web UI.
- `voice_agent.py`: the listening pipeline (VAD, end of turn, barge-in) and a terminal-only voice
  mode. `tts/server.py`: the Kokoro voice (an MCP server). `native/launcher.c`: the app's executable.
- `workspace-template/`: the default orchestrator workspace (`CLAUDE.md`, `.claude/agents`,
  `.claude/skills`).

## Requirements

- A Mac with Apple silicon (M1 or newer) and macOS 13 or newer. macOS 15+ is recommended (noise
  reduction's library needs it; on older macOS it turns itself off).
- [Claude Code](https://docs.claude.com/en/docs/claude-code), logged in (a Claude subscription or an
  API key). CVA uses the Claude Code CLI that ships with the Claude Agent SDK.
- About 3 GB of disk for the models (Parakeet 0.6B, Kokoro 82M, Silero VAD). They download once.
- To build from source: Python 3.12 (e.g. via [uv](https://github.com/astral-sh/uv)) and the Xcode
  command line tools (`clang`).

## Setup (from source)

```bash
git clone https://github.com/{{GH_USER}}/claude-code-voice-agent.git
cd claude-code-voice-agent
./setup.sh            # .venv, packages, models, default workspace (~/Desktop/Orchestrator)
./build_app.sh        # builds dist/CVA Dev.app (a native launcher that runs this folder's code)
open "dist/CVA Dev.app"
```

You can also run it straight from the terminal: `.venv/bin/python app/main.py`. On first launch, a
setup wizard picks the workspace folder, downloads the models, checks the microphone, runs a short
voice test and sets the defaults. macOS asks for the microphone for "CVA Dev".

**A self-contained app** (bundled Python, no setup on the target Mac):

```bash
./build_release.sh --version 1.0.0        # dist/CVA.app and dist/CVA.dmg
scripts/release.sh --install /Applications --open     # build, then quit-and-replace the installed app
scripts/release.sh --remote me@other-mac.local         # copy and install on another Mac over SSH
```

## Usage

- Click the mic, or let it start at launch, then talk. A pause of about a second sends what you said.
  Smart end of turn waits longer after "and…" or "um". Esc or Stop interrupts Claude.
- Ask for anything Claude Code can do: "what's in this folder?", "fix the failing test", "start a
  helper to research note-taking apps and tell me when it's done".
- Control the app by voice: "new chat", "switch to the trip chat", "what's happening in my other
  chats?", "switch to Sonnet", "compact this chat", "turn on barge-in", "remind me in 10 minutes to
  stretch".
- Shortcuts: ⌘N new chat, ⌘1–9 open a chat, ⌘[ / ⌘] previous/next chat, ⌘, Settings. Type `/` in
  the composer for slash commands.

## Settings

Settings are in tabs:

- **General**: voice or typing mode, speak replies, the workspace folder, run setup again.
- **Audio**: shows the devices in use (CVA follows the Mac's default input and output); mic on at
  launch, pause to send, live transcription, smart end of turn, barge-in and echo cancellation, noise
  reduction, custom vocabulary, fix near-misses.
- **Recording**: keep your recordings (and for how long).
- **Permissions & Security**: full access, auto-approve helpers, helper limits, phone access.
- **Tools**: every built-in tool and MCP server Claude can use, with on/off switches and "asks first"
  or "allowed".
- **Advanced**: usage-window warm-up, auto-resume after usage limits, unload voice models after N
  minutes (frees about 2 GB when idle), how many chats run at once.

## Phone (and Tailscale)

Settings > Phone access serves the same UI to a phone browser, with a phone layout, a big mic button
and installable as a PWA. A random token protects it. By default it listens only on this Mac, so
use [Tailscale](https://tailscale.com) to reach it from your phone without opening it to your network:

```bash
tailscale serve --bg --https=443 http://127.0.0.1:8765
# then on the phone: https://<mac-name>.<tailnet>.ts.net/?token=<token from Settings>
```

The phone's mic streams to the Mac's speech recognition, and the replies play on the phone.

## Privacy

- Speech recognition, voice detection, noise reduction and the voice all run locally (MLX on Apple
  silicon). Your audio never leaves the Mac. Only the text of what you say goes to Claude through
  Claude Code, under your Claude account's terms.
- Your recordings, chats, settings and vocabulary stay in `~/Library/Application Support/CVA`.
  Recording your voice can be turned off or limited in Settings > Recording.
- The phone server is off by default, needs a token, and listens on localhost unless you allow LAN.
- Claude asks before using tools that change things unless you turn on full access. Helpers need
  your approval unless you turn on auto-approve.

## Development

- Tests live in `tests/` (see [tests/README.md](tests/README.md)). Most run offline with fake Claude
  clients, muted audio and no mic. A few "live" ones make small requests with Claude Haiku.
- `docs/` has notes on the vocabulary matching, Remote Control and the planned in-app updater.
- See [CONTRIBUTING.md](CONTRIBUTING.md).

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
- [pywebview](https://pywebview.flowrl.com), [python-build-standalone](https://github.com/astral-sh/python-build-standalone).

## License

MIT, see [LICENSE](LICENSE). The models and libraries above have their own licences.
