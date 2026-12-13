# Changelog

CVA is built in rounds; each round's plan and detailed notes are in [docs/dev-history](docs/dev-history).

## 1.8.0 (round 11)

- **The whole app on your phone.** The phone now gets the same window as the Mac, laid out for a phone:
  chats (new, switch, delete), every Settings tab, the sidebar (usage, Remote Control, Agents & Skills,
  helper agents, schedules), popups and permission prompts, typing mode, Stop, and photos from the camera or
  the photo library (or pasted). Everything you change on the phone changes on the Mac, including full access,
  screen control and the phone settings themselves (the page warns before you cut its own connection).
- **Hands-free voice chat on the phone:** tap the mic and talk to the phone; the Mac's speech recognition hears
  you with the same smart end of turn, and Claude answers out loud on the phone. The Mac's mic pauses while
  the phone is in voice chat and comes back when you stop, when the phone goes away (about 10 seconds) or when
  you press the mic on the Mac. The phone's microphone needs the secure `https://….ts.net` address (Settings >
  Phone > Set up secure address): iPhone browsers only allow the mic on HTTPS.
- **A steadier phone link:** one event stream that picks up exactly where it left off after a drop (or reloads
  the state after a long one), quick requests that are retried without ever running twice, spoken replies as
  small audio clips, compressed pages and data, and a phone that vanishes is noticed within seconds. CVA also
  picks the Tailscale address your phone can reach when two Tailscale clients run on the Mac (and warns
  about it), and an expired Claude login gives one clear message instead of a hang.
- The usage warm-up no longer fills the log when it fails: one line, longer waits between tries, and "Sign in
  to Claude again" in the Usage panel when the login expired.

## 1.7.0 (round 10)

- **Settings > Models:** choose your speech recognition model. See what's installed (size, total disk used),
  switch with **Use** (the old model is unloaded first, so only one is in memory), **Delete** the ones you don't
  need, download recommended ones (Parakeet v2 and v3, Whisper large-v3 turbo, Whisper small) with a progress
  bar and Cancel, or search Hugging Face for other models CVA can run. **Test models** compares speed and
  accuracy on your own recent recordings, on your Mac.
- **Whisper support** (mlx-whisper, about 5 MB more in the app) next to Parakeet, with 99 languages in the
  large models; Parakeet v3 adds 25 European languages.
- **Custom Words** replace the vocabulary pairs: type a name or term, press Add, and it shows as a chip.
  Words that sound close are corrected to it, and Whisper models also listen for it. Claude can add words when
  you correct it. (The old pairs are not carried over; vocabulary.json was moved to vocabulary.old.json.)
- **Remove filler words** (on by default): "um", "uh", "er", "ah" and "hmm" are taken out of what you say
  before it's sent. Smart end of turn still hears them.
- **Show CVA in the notch** (Macs with a notch): a small widget beside the notch with your plan usage and a
  waveform while CVA listens; hover it for the usage and reset time.
- **Settings > Feedback:** report a bug or send an idea as a pre-filled GitHub issue (or email), optionally
  with diagnostics you can review first.
- The helper agents' prompt and CVA's built-in agent types moved to the sidebar's Agents & Skills, where you
  can view, edit and reset them; Settings > Context now has just the main agent.
- Settings > About shows the real app icon and a new "About me" and "Why CVA".

## 1.6.0 (round 9)

- **Much lighter app:** about 0.85 GB installed instead of 1.7 GB. torch, librosa/numba/llvmlite, scipy,
  transformers and other unused packages are gone: voice detection (Silero) now runs in plain numpy with the
  same results, and the bundle drops type stubs, headers and non-English data it never used.
- **Images in chat:** paste (Cmd+V), drag and drop, or attach images with the paperclip button. They show as
  thumbnails before you send and in the chat (click to enlarge), go to Claude with your message, are
  downscaled to 2000 px to save tokens, and stay with the chat. Works from the phone too.
- **A friendlier first run:** six short steps, each skippable: welcome, Claude sign-in (updates by itself once
  you've signed in), permissions (microphone, Accessibility, Screen Recording, each with a Grant button and a
  live status), speech models (sizes, progress, Retry), a mic level meter with your words as you speak plus
  "Play test voice", and voice or typing mode with the workspace folder.
- **Settings > About:** who made CVA and why, links, a short history, the version, build and license, and Run
  setup again.
- **In-app updates are sturdier:** fixed "[Errno 32] Broken pipe" (an update could fail when CVA had been
  started from Terminal or a script that had since closed). Downloads retry and resume, every update step is
  logged in CVA.log, and a failure shows the step and the full error.
- Less log noise: no more "could not turn off claude.ai ..." lines for every new chat.
- The voice no longer stops on unusual words when CVA is installed in a deeply nested folder (espeak's data
  path was too long for it).
- The README has an "Install in 1 minute" section, including the "Open Anyway" steps for the DMG.

## 1.5.0 (round 8)

- **Settings > Context:** the text CVA adds to Claude Code's system prompt is now editable (one box for chats,
  one for helper agents), with an approximate token count, Save and Reset to default. The default is about a
  quarter of the old size; tool guidance moved into the tools' own descriptions. Changes apply to new chats
  and new helpers.
- **No claude.ai connectors in CVA:** chats and helpers no longer load claude.ai connectors (Gmail, Claude
  Docs...). Your own MCP servers (`claude mcp add`) still load.
- **Archive helpers:** Archive on finished helpers, "Archive all finished", and an Archived list where they
  can still be opened, unarchived or deleted.
- **Durable helpers:** after a usage limit, helpers show "waiting for limit reset, resumes ~HH:MM" and carry on
  about 3 minutes after the reset (with "Resume automatically after a usage limit" on). A helper whose Claude
  Code process dies is resumed in the same session, up to 3 times.
- **Big tool results** (for example reading an image) no longer stop a session ("JSON message exceeded maximum
  buffer size"): the limit is 32 MB, and a chat or helper whose Claude Code process still stops is resumed.
- **Usage reserve:** Settings > Advanced > "Ask when agents reach" (default 80% of the 5-hour limit). When
  helpers or background chats reach it, CVA asks once per window whether to pause them until the reset; they
  resume by themselves after it. Ignore the popup and they keep going.

## Unreleased (round 7b, no new app version)

- **One-line Terminal installer** (`install.sh`): `curl -fsSL https://raw.githubusercontent.com/dakshgarg114/claude-code-voice-agent/main/install.sh | bash`.
  It checks the Mac, downloads the latest release's `CVA.app.zip`, verifies the SHA-256, bundle id and code
  signature, quits and backs up a running CVA, installs without the Gatekeeper "Not Opened" step and opens it.
  Also `--version`, `--dir`, `--no-open`, `--force`, `--uninstall` and `--uninstall --purge`.
- **A new README** for first-time visitors, plus `docs/settings.md` and `docs/barge-in.md`.

## 1.4.0 (round 7)

- **In-app updates.** CVA checks this repo's GitHub releases at launch and once a day (Settings > General >
  Check for updates automatically, or the Check for updates button). A bar shows when a new version is out:
  What's new, Update, Later, and Skip this version. Update downloads the release, checks its SHA-256, its
  bundle id and its code signature, then quits, swaps the app (the old one is backed up, the last 3 kept) and
  opens again. Chats, settings and running helpers are kept. Also by voice: "check for updates", "update
  CVA" (asks first). **Coming from 1.3.0:** install 1.4.0 by hand once; later versions update from inside the app.
- **The chat no longer jumps to the bottom while you read.** New messages, your live transcription and
  Claude's replies only scroll the view when you're already at the bottom. Otherwise your place is kept and
  a "↓ New messages" button (with a count) takes you down. This works the same in helper views, background
  chats (their saved position now really is kept) and on the phone.
- **Fixed the voice dying mid-session** ("SDK MCP server 'kokoro-tts' stopped: Attempted to exit a cancel
  scope…"). The voice connection was opened inside a tool call and broke that call's cancel scope. If the
  voice server or its process fails anyway, it is restarted, the speech is retried once, and a short note
  says so.
- `scripts/release.sh --dmg` also writes the release assets `CVA.app.zip` and `SHA256SUMS.txt`. App backups
  made when installing are pruned correctly (the newest backup was the one deleted).

## 1.3.0 (round 6)

- **Barge-in on the Mac's speakers no longer triggers on CVA's own voice.** The TTS server now tells the app
  exactly what it plays and when; a per-band echo gate learns your room's echo and a quick transcript check
  compares what the mic heard with what CVA was saying. Apple voice processing is retried when devices change
  and logs which devices failed. (Before, the gate learned the room's silence during the TTS pre-buffer.)
- **Screen control** (optional, off by default): screenshots, click, scroll, type, shortcuts, windows and app
  focus for the orchestrator, with Retina and multi-display coordinates, asks before passwords and payments,
  alerts for macOS security prompts, permission status and System Settings buttons, "check my screen".
- **Phone access: Tailscale only** is the new default (the old LAN switch moved there once), **This Mac** and a
  clearly warned **LAN** option, **Set up secure address (Tailscale)** for HTTPS, and a **pairing QR code**.
- **Smart end of turn** is on by default (turned on once for existing installs) and better at mid-sentence
  pauses ("Can you check the weather for?", "Remind me too.", "the file called…").
- **Fix near-misses** catches "clot code" and other sound-alikes of known terms (a vowel-aware sound key).
- **Settings** opens on your last tab (it was blank), and dropdowns are now segmented toggles (🎙 Voice / ⌨
  Typing) or styled menus, on the Mac and the phone.
- Settings → Tools keeps asking MCP servers for their status while they are still connecting.
- Open source: MIT licence, README, contribution guide, security policy, CI, synthetic test audio.

## 1.2.0 (round 5)

- Fixed a memory leak (about 2 GB a minute while talking) in MLX's buffer cache; one shared voice server.
- Voice models unload when idle and reload on demand; RNNoise noise reduction.
- Chats keep working in the background, with status dots, unread counts and toasts.
- Nested helper agents, model picker and slash commands, readable tool activity, settings in tabs with a
  Tools tab (Grep works again), smarter vocabulary (fuzzy matching), a release script, a native launcher so
  macOS permissions name CVA.

## 1.1.0 (round 4)

- Helpers keep running when the app quits; auto-approve; usage-limit pauses with resume; usage warm-up.
- Full agent tree, reminders and scheduled tasks, a proper phone layout (PWA).
- Echo cancellation for barge-in on speakers (Apple voice processing); the app is now called CVA.

## 1.0.x (round 3)

- A self-contained `CVA.app` and DMG (bundled Python), first-run downloads, update tooling.

## 0.x (rounds 1 and 2)

- The desktop app: voice and typing modes, live transcription, smart end of turn, barge-in, popups answered
  by voice, helper agents and the orchestrator workspace, custom vocabulary, recordings and replay, phone web
  app, setup wizard, Agents & Skills library, app control by voice.
