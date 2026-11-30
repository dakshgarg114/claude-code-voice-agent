# Tests

All tests are silent: muted TTS, no microphone, hidden windows, throwaway data folders. Run them from
the repo root with the venv's Python, e.g. `.venv/bin/python tests/round5_test.py`.

## Offline (no Claude usage)

| Test | What it covers |
|---|---|
| `test_units.py` | vocabulary, smart end of turn, recordings, duplicate filter, yes/no and option parsing |
| `round4_test.py`, `round5_test.py` | settings, limits, warm-up, schedules, PWA, rename; memory, idle unload, noise reduction, nested agents, tool labels, tool catalogue, fuzzy vocabulary (groups can be run by name) |
| `chats_test.py` | chats running in the background, model picker, slash commands, Tools tab (scripted fake Claude client) |
| `detached_test.py` | helper agents in detached runner processes (scripted `fake_claude.py`) |
| `offline_test.py`, `listener_test.py`, `noise_test.py` | the listening pipeline on the WAVs below |
| `memory_soak.py`, `engine_soak.py`, `unload_test.py` | memory over time, model unload/reload |
| `ui_smoke_test.py` (+ `--wizard`), `phone_ui_test.py` | the UI in a hidden webview (desktop and phone layouts) |
| `phone_test.py`, `aec_test.py`, `library_test.py`, `wizard_test.py`, `workspace_change_test.py`, `release_paths_test.py`, `device_follow_test.py` | phone server, echo cancellation, agents & skills library, wizard, workspace changes, release paths, device following |
| `release_check.py` | checks a release build (`--dist DIR`, `--no-dmg`, `--offline`) |

## Live (small Claude Haiku requests)

`engine_test.py`, `popup_test.py`, `mode_test.py`, `app_info_test.py`, `app_control_test.py`,
`orchestrator_test.py`, `restart_live_test.py`, `warmup_live_test.py`, `schedules_live_test.py`,
`shared_tts_live_test.py`, `chats_live_test.py`, `nested_live_test.py`, `model_live_test.py`,
`grep_live_test.py`, `voice_input_test.py`, `replay_test.py`.

## Audio fixtures

`two_part_question.wav` and `short_pause.wav` are synthetic: Kokoro-rendered sentences ("Hey Claude,
what files are in this folder?" / "And can you give me a short summary of the README?", and "Can you
check the weather for tomorrow … and tell me if I need an umbrella?"), laid out with the pauses the
tests expect. Regenerate them with `tts/server.py --render`.
