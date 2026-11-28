# Progress

Status line (one sentence, kept current): Item 8 done (continuous stream reader); working on full access and popups.

| Item | Status | Notes |
|---|---|---|
| 8. Read the stream continuously | done | One long-lived reader task over `receive_messages()` (`Conversation` in voice_agent.py, `Engine._read` in app/engine.py). Turns end on ResultMessage; messages that arrive between turns start an "unsolicited" turn and show/speak at once. Verified: background `sleep 5; echo engine-ok` task -> its result was spoken after the turn ended, before any new user message (`tests/engine_test.py ... --linger 20`, and `voice_agent.py --say ... --linger 25`). |

## Decisions / notes
- Dev app is separated from the live app now: data dir `~/Library/Application Support/Voice Agent Dev` (override with `VOICE_AGENT_DATA_DIR`), app name "Voice Agent Dev", temp files `voice-agent-dev-*`.
- Default TTS dir is `tts/` in this repo; the TTS server runs with the repo's `.venv` python unless `tts/.venv` exists.
- `.venv` created early (Python 3.12 + `requirements.txt`, the union of the two existing venvs, no version conflicts) so everything could be tested from the start; `setup.sh` (item 12) wraps this.
- `tests/engine_test.py` drives the real Engine headlessly (temp data dir, muted TTS, no mic, haiku model).
