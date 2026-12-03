# Settings

Open Settings with ⌘, or the gear button, or say "open settings". Settings are in tabs, and the switches work the
same on the Mac and in the phone layout (a few, the mode, helper limits and tool permissions, can only be changed on
the Mac). You can change most of them by voice too: "turn on barge-in", "set pause to send to 1.5 seconds".

## General
- **Mode:** **Voice** (talk and hear the replies) or **Typing** (type and read; no mic, no speech).
- **Speak replies:** read Claude's answers aloud.
- **Show CVA in the notch** (off by default; only on Macs with a notch, otherwise greyed out with a note): a
  small black widget hugging the notch: the CVA icon with moving waveform lines while CVA listens in voice
  mode (dimmed otherwise), and a thin ring with your Claude plan usage of the 5-hour window. Hover it for
  "Usage 42% · resets 7:30pm". Clicks pass through it; it hides when the built-in display is off.
- **Workspace folder:** the folder the orchestrator works in (default `~/Desktop/Orchestrator`).
- **Updates:** this version, the latest release and the last check; **Check for updates**, **Update…**, and
  **Check for updates automatically** (at launch and once a day; on by default). See [update-button.md](update-button.md).
- **Setup:** run the setup again (Claude sign-in, permissions, speech models, mic and voice test, mode and
  workspace folder). Also in **About**.

## Audio
- **Devices:** the mic and speaker in use. CVA follows the Mac's default input and output (change them in
  System Settings > Sound or the menu bar) and switches when they change.
- **Mic on at launch.**
- **Pause to send:** how much silence ends your turn (0.5 to 2.5 s, default 1.0 s).
- **Live transcription:** show your words while you speak.
- **Smart end of turn:** at a pause that sounds unfinished ("and…", "um"), wait about 3 s before sending.
- **Barge-in** and **Echo cancellation** (Auto / Voice processing / Echo gate): see [barge-in.md](barge-in.md).
- **Noise reduction:** remove background noise (fans, typing, street) before speech detection and
  transcription. Needs macOS 15+.
- **Remove filler words** (on by default): "um", "uh", "er", "ah" and "hmm" are taken out of what you said
  before it's sent ("So, um, what was I saying?" → "So, what was I saying?"). Smart end of turn still hears
  them (a trailing "um" still means you're not done).
- **Custom words:** names and terms the speech recognizer should get right: a text box and **Add**, the words
  as chips with ✕. **Fix near-misses** corrects words that sound close to them ("clawed code" → Claude Code);
  Whisper models also get them as a prompt. See [vocabulary.md](vocabulary.md).

## Models
Speech recognition models. **On this Mac:** the installed models with their disk size and the total used; the
active one is marked; **Use** switches to another (the old one is unloaded first, so only one is in memory; the
idle unload in Advanced still applies) and **Delete** removes one (not the active one or the only one).
**Recommended:** Parakeet TDT 0.6B v2 (the default, English), Parakeet TDT 0.6B v3 (25 European languages),
Whisper large-v3 turbo (99 languages) and Whisper small (English), each with size, speed, languages and how it
uses Custom Words (Whisper models also get them as a prompt). **Search Hugging Face** lists only models CVA can
run: mlx-community Parakeet and Whisper repos with the right files, with their download size. Downloads show
progress and can be cancelled. **Test models** runs every installed model on your recent recordings (read on
this Mac only; or the built-in test clips if there are none) and shows speed, agreement with what was sent for
each recording, and the outputs side by side. Models live in the Hugging Face cache (`~/.cache/huggingface/hub`).

## Recording
- **Keep my recordings:** save each thing you say as audio next to its transcript (a play button on your
  message), and for how long (forever, or delete after N days).

## Permissions & Security
- **Full access:** Claude and its helpers may use every tool without asking. Off (the default): tools outside
  the allowed list ask with a popup.
- **Auto-approve helper agents:** helpers start without the approval popup (they still show in the agent tree).
- **Helper agents at once** (default 6) and **Helper tree depth** (default 3).
- **Screen control:** let Claude see the screen and click, scroll and type. Shows the status of the two macOS
  permissions it needs (Screen Recording, Accessibility) with buttons to open them.
- **Phone access:** serve the app to your phone's browser; **Who can connect** (Tailscale only, This Mac, LAN),
  **Set up secure address (Tailscale)**, the phone link and **Pairing QR…**. See [phone-access.md](phone-access.md).

## Tools
Every built-in tool and MCP server Claude can use, with its live status, an on/off switch, and **asks first** or
**allowed**. claude.ai connectors (Gmail, Claude Docs...) are off in CVA; your own `claude mcp add` servers load.

## Context
The text CVA adds to the main agent's system prompt, with an approximate token count, **Save** and **Reset to
default** (empty = the default). It's sent with every turn, so shorter saves tokens. CVA adds a few lines after
it (mode, workspace, app paths, screen control). Changes apply to new chats. The helper agents' prompt is in the
sidebar's **Agents & Skills** (pinned "Helper agent" entry), next to CVA's built-in agent types (coder,
researcher, reviewer: marked "built in", with **Reset to default**, and **Add to workspace** if one was removed).

## Advanced
- **Warm up usage window:** a tiny hidden "hi" (cheapest model) at launch and just after each reset, so the
  5-hour window starts early.
- **Auto-resume after usage limit:** carry on by itself about 3 minutes after the reset (off: the chat asks
  "Resume?").
- **Ask when agents reach:** when helpers or background chats are working and the 5-hour limit reaches this
  much (default 80%; Off), CVA asks once per window whether to pause them until the reset. Paused work
  resumes by itself after the reset; if you don't answer, they keep going.
- **Unload voice models after:** free the speech models' memory (about 2 GB) after N idle minutes (default 5;
  0 = never). They load again in a second or two when you talk.
- **Running chats at once:** how many chats keep a live Claude Code session (default 3); idle ones give theirs
  up first.

## Feedback
Write a bug report or an idea: pick **Bug**, **Idea** or **Other**, type it, and optionally tick **Include
diagnostics** (app version and build, macOS version, Mac model, the last 50 lines of the log with your home
folder paths removed; **Review** shows exactly what's added). **Send via GitHub** opens a pre-filled new issue
in your browser (long logs are trimmed to keep the link short); nothing is sent until you submit it there.
**Send via email** (shown only when the app has a feedback address) opens your mail app with the subject and
body filled in.

## About
Who made CVA and why, links to [dakshgarg.dev](https://dakshgarg.dev) and the GitHub repo (they open in your
browser), why CVA exists, the version, build number and license, and **Run setup again**.

Settings are saved in `~/Library/Application Support/CVA/settings.json`.
