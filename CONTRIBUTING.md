# Contributing to CVA

Thanks for helping! A few notes so changes stay easy to review.

## Getting set up

```bash
./setup.sh                      # .venv, packages, models
.venv/bin/python app/main.py    # run from source (or ./build_app.sh for "CVA Dev.app")
```

Use a throwaway data folder while developing, so your own chats and settings aren't touched:
`VOICE_AGENT_DATA_DIR=/tmp/cva-dev .venv/bin/python app/main.py`.

## Before you open a pull request

- Run `.venv/bin/python tests/run_ci.py` (what CI runs: the light tests, with heavy packages blocked) and
  the offline tests that cover what you changed (see `tests/README.md`). At least:
  `tests/test_units.py`, `tests/round4_test.py`, `tests/round5_test.py`, `tests/chats_test.py`,
  `tests/detached_test.py`, `tests/round6_test.py`, and for UI changes `tests/ui_smoke_test.py` and
  `tests/phone_ui_test.py`. Audio changes: `tests/echo_test.py` and `tests/listener_test.py`.
- Live tests (`*_live_test.py`) cost a little Claude usage and use `claude-haiku-5-5`. Run the ones
  that touch your change.
- Tests must stay silent: muted TTS (`VOICE_AGENT_TEST_MUTE=1`), no mic, hidden windows, temp data
  folders, and no real screen actions (screen control is tested with a fake screen).
- Keep the phone layout working (every control at least 44 px, nothing off screen). The phone UI
  test checks this.
- New settings go in `DEFAULT_SETTINGS` (`app/engine.py`), the right Settings tab
  (`app/ui/index.html`) and `change_setting` (`app/app_tools.py`), so they can be changed by voice.
- New packages: pin them in `requirements.txt`. Prefer small, MIT/BSD/Apache-licensed ones that work
  on Apple silicon.

## Style

- Python 3.12, standard library first. Short docstrings that say *why*.
- User-facing text is plain English and readable aloud: short sentences, no jargon.
- Don't log or send anything personal (paths, transcripts) anywhere but the local log file.

## Reporting bugs

Open an issue with what you said or did, what happened, and the relevant part of
`~/Library/Logs/CVA.log` (or `CVA Dev.log`). Remove anything private first.
