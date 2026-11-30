## What this changes

## Why

## How I tested it
- [ ] `tests/run_ci.py` (the light tests CI runs)
- [ ] The tests that cover this change (see `tests/README.md`); for UI changes `tests/ui_smoke_test.py` and `tests/phone_ui_test.py`
- [ ] Tested in the app (`.venv/bin/python app/main.py` with `VOICE_AGENT_DATA_DIR=/tmp/cva-dev`), if it changes behaviour

## Checklist
- [ ] Tests stay silent: muted TTS, no mic, hidden windows, temp data folders, no real screen actions
- [ ] New settings are in `DEFAULT_SETTINGS`, the Settings UI and `change_setting`
- [ ] New packages are pinned in `requirements.txt` (MIT/BSD/Apache preferred)
- [ ] Nothing personal (paths, names, tokens, transcripts) in code, tests or logs
- [ ] CHANGELOG.md updated if users will notice
