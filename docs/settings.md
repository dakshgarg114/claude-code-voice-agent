# Settings

Open Settings with ⌘, or the gear button, or say "open settings". Settings are in tabs, and the switches work the
same on the Mac and in the phone layout (a few, the mode, helper limits and tool permissions, can only be changed on
the Mac). You can change most of them by voice too: "turn on barge-in", "set pause to send to 1.5 seconds".

## General
- **Mode:** **Voice** (talk and hear the replies) or **Typing** (type and read; no mic, no speech).
- **Speak replies:** read Claude's answers aloud.
- **Workspace folder:** the folder the orchestrator works in (default `~/Desktop/Orchestrator`).
- **Updates:** this version, the latest release and the last check; **Check for updates**, **Update…**, and
  **Check for updates automatically** (at launch and once a day; on by default). See [update-button.md](update-button.md).
- **Setup:** run the setup wizard again (workspace, speech models, microphone, voice test, defaults).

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
- **Vocabulary:** names and terms the speech recognizer should get right. **Fix near-misses** also corrects
  words that sound close ("clawed code" → Claude Code). See [vocabulary.md](vocabulary.md).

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
**allowed**.

## Advanced
- **Warm up usage window:** a tiny hidden "hi" (cheapest model) at launch and just after each reset, so the
  5-hour window starts early.
- **Auto-resume after usage limit:** carry on by itself just after the reset (off: the chat asks "Resume?").
- **Unload voice models after:** free the speech models' memory (about 2 GB) after N idle minutes (default 5;
  0 = never). They load again in a second or two when you talk.
- **Running chats at once:** how many chats keep a live Claude Code session (default 3); idle ones give theirs
  up first.

Settings are saved in `~/Library/Application Support/CVA/settings.json`.
