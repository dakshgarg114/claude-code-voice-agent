# Build plan, round 2: claude-voice-agent

Round 1 (BUILD_PLAN.md, all 22 items) is done. This round reworks the multi-agent UX, the right
sidebar, first-run setup and orchestrator self-awareness. The user agreed these items by voice on
2026-11-28.

Repo: `/Users/daksh/Desktop/Research/claude-voice-agent`. Key files: `app/engine.py`, `app/main.py`,
`app/orchestrator.py`, `app/app_tools.py`, `app/workspace.py`, `app/ui/index.html`, `app/ui/agents.js`,
`workspace-template/`, `setup.sh`, `build_app.sh`.

## Ground rules (must follow)

- Work only inside this repo. Never modify `~/Desktop/Research/voice-agent`, `~/Desktop/Research/MCP/TTS`,
  `~/.claude.json`, `~/.claude/settings*.json`, `~/Library/Application Support/Voice Agent` or
  `~/Library/Application Support/Voice Agent Dev`, and never edit the live workspace `~/claude-orchestrator`.
- **The user is talking to the built "Voice Agent Dev" app right now, and that app is your parent.**
  Never kill, restart or quit it, and never overwrite `dist/Voice Agent Dev.app` while it runs. If you
  need a built bundle to test, build it into a different output folder (e.g. `build/test-dist/`) or
  test from source with a throwaway data dir.
- No audio through the speakers, no opening the mic. Use the WAVs in `tests/`, `KOKORO_MUTE=1` /
  `--mute-tts`, and throwaway data dirs, as in round 1. Live tests use `claude-haiku-5-5`.
- No `git push`, no installing system software, no sudo, no new pip packages unless unavoidable (note
  why in PROGRESS.md).
- Commit after each finished item. Add a "Round 2" section to `PROGRESS.md` with each item's status
  (todo / in progress / done / blocked), what changed and how it was verified, written so a voice
  assistant can read a one-line status aloud.
- Keep the app working after every commit. Keep every existing test passing, and add tests for the new
  behaviour (extend `tests/ui_smoke_test.py` and `tests/orchestrator_test.py`).
- Use subagents to parallelise (at most 2 or 3 at a time). Don't stop to ask questions. Make sensible
  decisions and note them in PROGRESS.md.

## Items, in build order

### R1. Background result routing + quiet orchestrator (list items C, D)
- Helper results, failures and progress must **not** appear as visible messages in the user's main chat
  (today they arrive as `[agent X finished - tell the user...]` messages). Deliver them to the
  orchestrator session in the background: the orchestrator receives them as context, but nothing renders
  in the chat and nothing is spoken.
- New default behaviour: when a helper finishes or fails, the orchestrator stays silent. It reports only
  when the user asks ("status", "what did the clock agent say").
- Exception: `mcp__app__spawn_agent` gets an optional `notify_when_done` boolean (default false). The
  orchestrator sets it when the user says something like "tell me when it's done". Only then is the
  result delivered as a turn that the orchestrator answers out loud.
- Sub-agent failures go up to their parent agent, and from there to the orchestrator, silently.
- Update `workspace-template/CLAUDE.md` with these rules: don't announce finished helpers, report
  results and failures only when asked, and use `notify_when_done` when the user asks to be told.
  Update the delegate-task and status-report skills to match.
- The status-report skill and `mcp__app__list_agents` / `get_agent_result` must still give full answers
  on request.

### R2. Orchestrator knows its own app (list item I)
- At session start, inject an "About this app" block into the orchestrator's system prompt (not into the
  user's CLAUDE.md). It covers: app name and version, the **source code path** (this repo's absolute
  path, detected at runtime, with an override in the settings), how to build and run it (`setup.sh`,
  `build_app.sh`, `.venv/bin/python app/main.py`), the data dir, the log file, the settings and
  vocabulary file paths, the current workspace folder and the model names and locations.
- Helpers spawned by the app get a short version of the same block.

### R3. Agent tree with status colours (list item B)
- Replace the plain indentation in the Agents panel with a drawn tree: connector lines between parent
  and children, collapsible parents (with a child count shown when collapsed).
- Status colours, each with a text label too, not colour alone:
  - **green**, pulsing dot: running / working
  - **yellow**: done / idle
  - **red**: failed
  - **blue**: waiting for the user's approval
- It updates live as agents spawn and finish.

### R4. Full-screen agent chat view + direct messages (list item A)
- Clicking an agent opens a full-screen overlay over the app window. Esc or an X closes it.
- The header shows the agent's name, its status (same colours as R3), its parent and its elapsed time.
- The body is a chat transcript:
  - **top:** the task, as the first message (from "orchestrator", or from the parent agent's name)
  - **middle:** live activity as a stream of messages: assistant text, tool calls condensed to one line
    each and expandable (e.g. "Ran: ls -A", "Read README.md"), and sub-agent spawns. It updates in real
    time.
  - **bottom:** the final result, marked clearly as the result.
- The task and result are no longer crammed into the agent card itself. The card shows only the name,
  status and a one-line activity.
- An input box at the bottom (and the mic too, while the overlay is open, if that's simple to do) sends a
  message **directly to that agent**. It's delivered tagged as coming from the user, e.g.
  `[Message from the user directly, not from the orchestrator] ...`, and it renders as a user bubble
  styled differently from the orchestrator's task. The orchestrator can see these exchanges in
  `get_agent_result` / status, but they aren't pushed into the main chat.
- It works for finished agents too: sending a message resumes their session, if the SDK supports that.

### R5. Replace the Files panel with "Agents & Skills" (list item G)
- Remove the Files tab. Add one **Agents & Skills** panel with two tabs:
  - **Agents:** each agent type in the workspace `.claude/agents/`, with its name, description and tools.
  - **Skills:** each skill in `.claude/skills/`, with its name and description.
- **New agent / New skill:** a short form (name, description, instructions, and tools for agents) that
  writes a valid file into the workspace.
- Click an item to view or edit it, plus duplicate, disable/enable (e.g. moving it to a `disabled/`
  subfolder) and delete (with confirmation, to the macOS Trash).
- A **Start agent** button on an agent type asks for a task and spawns a helper of that type.
- Add matching voice/app tools (e.g. `create_agent_type`, `create_skill`), so that saying "create a skill
  that..." works.

### R6. Desktop workspace + first-run setup wizard (list items E, F)
- Change the default workspace from `~/claude-orchestrator` to `~/Desktop/Orchestrator` (in `setup.sh`,
  `app/workspace.py`, the README and the template). Existing installs keep their current
  `workspace_folder` setting. Don't move anyone's folder automatically.
- First-run wizard, shown when the settings have no `setup_completed` flag. Steps, with Back / Next and a
  progress indicator:
  1. Welcome
  2. Choose the workspace folder (default `~/Desktop/Orchestrator`, folder picker). Create `CLAUDE.md`,
     `.claude/agents/` and `.claude/skills/` from the template. Never overwrite an existing folder's files.
  3. Download models (Parakeet STT, Kokoro TTS): show each model's size, a progress bar, Retry, and "skip
     for now". Detect models that are already in the HF cache and mark them done.
  4. Permissions: the microphone (and anything else macOS needs), with a button that opens the right
     System Settings pane.
  5. Voice test: speak a sentence and see the transcript, hear a short reply. "Using headphones?" turns on
     barge-in if yes.
  6. Default settings, prefilled: speak replies on, mic on at launch, barge-in off, full access off,
     recordings off, smart end of turn off.
  7. Done: opens the main chat.
- A "Run setup again" button in the settings.
- Testing: drive the wizard in the hidden-webview smoke test with a throwaway data dir. Do not open the
  mic or play audio. Stub the voice test step in tests.
- For the user's existing dev install, add `setup_completed: true` to the migration only if a workspace is
  already configured. Do it in code, at load time, and don't edit their settings file now.

### R7. Changing the workspace folder (list item H)
- When `workspace_folder` changes (in the settings, the wizard or by voice), and the new folder lacks a
  `CLAUDE.md` or `.claude/`, offer: **Copy the current setup**, **Move it**, **Start fresh from the
  template**, or **Cancel**. Copy and move carry `CLAUDE.md`, `.claude/agents`, `.claude/skills`, and the
  Claude Code project memory dir (`~/.claude/projects/<path-slug>/memory/`) across.
- Warn clearly that the orchestrator session restarts in the new folder.

### R8. Voice mode / typing mode switch (added by the user mid-build)
- A clear toggle in the main window (and a voice command plus app tool, e.g. "switch to typing mode")
  that switches between:
  - **Voice mode** (today's behaviour): mic listening, spoken replies, with short written lines only
    for things that can't be spoken.
  - **Typing mode**: mic off, no speech (the speak tool isn't used or is muted), and the user types in
    the input box. Claude answers with normal full written replies (markdown is fine), because the
    voice-mode prompt rules don't apply. Tell the session about the mode switch, e.g. by injecting a
    short system note when it changes, so it changes its reply style at once.
- The mode persists in the settings. Switching back to voice mode turns the mic back on (if mic-on is
  enabled) and restores the voice prompt rules.
- Tests: the toggle renders, the mode is saved, and in typing mode the mic isn't started and no speak
  calls play.

## Finish
- Update the README (new default workspace, wizard, Agents & Skills panel, notification rule).
- In PROGRESS.md Round 2: a test list, a "How to test (for you)" guide, and a 2-3 sentence spoken summary.
- Leave `dist/Voice Agent Dev.app` alone. Tell the user to quit the app and run `./build_app.sh` themselves
  to try the new build.
