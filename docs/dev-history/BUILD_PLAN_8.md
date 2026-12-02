# Round 8 build plan (agreed with the user 2026-12-02)

Base: v1.4.0 (installed in /Applications). Work on `main` in this repo, with one commit per item.
Record status and test notes in `docs/dev-history/PROGRESS.md` under "Round 8".
Keep token use low: read only what you need and don't use sub-agents.

## 8.1 Settings tab "Default context"
CVA appends a large block to every session's system prompt (voice rules, app facts, screen control,
vocabulary note, ...). It costs tokens on every turn.
- Add a new Settings tab, **Context**, with ONE editable text box holding the text CVA appends. Show an
  approximate token count (chars/4 is fine), **Save** and **Reset to default**. Store it in settings.json.
  An empty value means "use the default". Changes apply to new chats and new helpers, and say so in the UI.
- Trim the default hard, to about a third of today's size or less. Keep only what Claude can't know
  otherwise: it runs inside CVA as a voice assistant, the voice/typing reply rules (short, speak via the
  speak tool, written text only for things that can't be spoken), and a few lines of app facts (data dir,
  log, source repo, never quit/modify the running app).
- Dynamic parts (current mode, workspace path, screen control on/off) can stay as small templated lines
  appended after the user's text. Don't make them editable placeholders unless it's trivial.
- Do NOT describe tools, MCP servers or connectors in the prompt. Claude Code's own prompt and the tool
  schemas already cover them. Move any needed per-tool guidance into the tool descriptions (the app MCP
  tools).
- Helpers (agent_runner.py) get their own short default, editable in the same tab (a second box is OK
  only if helpers truly need different text; otherwise reuse a minimal subset automatically).

## 8.2 Remove claude.ai connectors from CVA sessions
- CVA sessions (main chats and helpers) must not load claude.ai connectors (for example "claude.ai Claude
  Docs", Gmail). Find the supported switch in the bundled Claude Code CLI (for example the env var
  `ENABLE_CLAUDEAI_MCP_SERVERS=false`, or an SDK/CLI option) and verify it works with the bundled CLI version.
- Keep CVA's own servers (app, kokoro-tts) and the user's own servers added with `claude mcp add`
  (user/project/local scope).
- In the Tools tab, connector servers either don't appear or are listed under a note "claude.ai connectors
  are off in CVA". No toggle is needed (the user said Claude Code already knows its connectors).

## 8.3 Archive agents, plus durable helpers
- Finished, failed and stopped helpers get **Archive**. Add "Archive all finished" in the Agents tab. Archived
  helpers move to an "Archived" filter/section where they can still be opened (result, chat, tree), and can
  be unarchived or deleted (delete asks for confirmation). Persist the state.
- Helpers get the old supervisor's features (see `docs/dev-history/supervise_builder.py`), so builders can
  run as visible helpers:
  - **Auto-resume after a usage limit:** when a helper hits "You've hit your 5-hour limit · resets <time>", it
    waits (status "waiting for limit reset, resumes ~HH:MM") and resumes the same session automatically
    about 3 minutes after the reset. Respect the existing auto_resume_after_limit setting.
  - **Long unattended runs:** no turn cap. If a helper's CLI process dies unexpectedly, retry with --resume
    (max 3 retries).

## 8.4 Usage reserve setting and popup
- Setting (Advanced tab): "Ask when agents reach X% of the 5-hour limit", default 80%, can be turned off.
- Usage comes from the SDK rate_limit_event (five_hour utilization and resetsAt), already read by the usage
  panel.
- When usage crosses X% while helpers or background chats are working, show a popup (and say it in voice
  mode): "Agents have used 80% of your 5-hour limit. Pause them until the reset to keep the rest for you?"
  with [Pause until reset] / [Keep going].
- Pause holds all helpers and background work for the CURRENT window only, then resumes them automatically
  after the reset (reuse 8.3's resume logic).
- If the popup is ignored, agents keep going. No silent auto-pause. Ask once per window.

## 8.5 Finish
- Run the existing tests. Build the app (`./build_release.sh` or `scripts/release.sh`, version 1.5.0) into
  `build/release-1.5.0/`.
- **Do not** push, tag, publish a release or install into /Applications. The orchestrator asks the user first.
- Write a short "How to test round 8" in PROGRESS.md, then create `build/round8.done`.

## Rules
- Never quit, kill or modify the running /Applications/CVA.app or its bundle. Don't touch
  ~/Library/Application Support/CVA except to read.
- No sound through the speakers, and no screen/mic/cursor control.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
