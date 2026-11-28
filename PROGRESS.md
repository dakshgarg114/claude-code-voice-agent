# Progress

Status line (one sentence, kept current): Items 8, 1 and 14 done (stream reader, full access, popups); working on duplicate output.

| Item | Status | Notes |
|---|---|---|
| 8. Read the stream continuously | done | One long-lived reader task over `receive_messages()` (`Conversation` in voice_agent.py, `Engine._read` in app/engine.py). Turns end on ResultMessage; messages that arrive between turns start an "unsolicited" turn and show/speak at once. Verified: background `sleep 5; echo engine-ok` task -> its result was spoken after the turn ended, before any new user message (`tests/engine_test.py ... --linger 20`, and `voice_agent.py --say ... --linger 25`). |
| 1. Full access | done | Setting "Full access" (Settings dialog, `full_access`). The app routes every tool decision through one `can_use_tool` callback (`allowed_tools=[]`): full access allows everything, for the main agent and for any subagent it starts (their calls reach the same callback). This is the equivalent of bypassPermissions but keeps AskUserQuestion answerable (bypass would skip the callback). Per-tool toggles stay and are used when full access is off. CLI: `--full-access` = `permission_mode=bypassPermissions`. Verified: tests/popup_test.py, Write with full access -> no popup, file written. |
| 14. Popups | done | Tools outside the allow list open a permission card above the composer (tool + command/path, Allow/Deny); AskUserQuestion opens a question card with the options (click, type a free answer, or Skip). Voice: while a card is open, the next utterance answers it (`app/intents.py`: "yes"/"no"/"go ahead", "option two", "the second one", or the option's label); unclear speech is passed to Claude as the user's words. Typing a new message dismisses open cards; unanswered cards deny after `prompt_timeout` (300 s). Verified: tests/popup_test.py (Write popup allowed by click -> file written; question answered by voice "option two" -> Claude said "You prefer blue"). Items 1 and 14 share one commit because they are the same callback. |

## Decisions / notes
- Dev app is separated from the live app now: data dir `~/Library/Application Support/Voice Agent Dev` (override with `VOICE_AGENT_DATA_DIR`), app name "Voice Agent Dev", temp files `voice-agent-dev-*`.
- Default TTS dir is `tts/` in this repo; the TTS server runs with the repo's `.venv` python unless `tts/.venv` exists.
- `.venv` created early (Python 3.12 + `requirements.txt`, the union of the two existing venvs, no version conflicts) so everything could be tested from the start; `setup.sh` (item 12) wraps this.
- `tests/engine_test.py` drives the real Engine headlessly (temp data dir, muted TTS, no mic, haiku model).
