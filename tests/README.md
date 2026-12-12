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
| `phone_link_test.py` | phone connectivity: logging, Tailscale address choice, half-open phones, event replay / snapshot on reconnect, POST retries, gzip, the expired-login message, the phone page's mobile basics (groups can be run by name) |
| `phone_soak.py` (+ `phone_stub_server.py`) | the phone protocol in its own process on port 8775 (real Engine/Api/PhoneServer, fake Claude, synthetic speech): load, first message, 5 phones, 60 reconnects, half-open phones, big reply + voice message, SIGSTOP/SIGCONT, throttled link, expired login, `long` (10 min); `--hosts` takes the LAN/Tailscale addresses |
| `phone_webkit_test.py` | app/ui/phone.html in Playwright WebKit (iPhone 15), silent, through a throttling/resetting proxy: mobile checks, link reset, 40 s network loss, Mac app restart; `--shots build/phone-test` saves screenshots. Needs a scratch venv with Playwright (see its docstring) |
| `phone_test.py`, `aec_test.py`, `library_test.py`, `wizard_test.py`, `workspace_change_test.py`, `release_paths_test.py`, `device_follow_test.py` | phone server, echo cancellation, agents & skills library, wizard, workspace changes, release paths, device following |
| `round6_test.py` | vocabulary sound-alikes, Tailscale/HTTPS/QR (fake `tailscale`), settings migrations, smart end of turn on the turn WAVs, MCP status polling, screen control with a fake screen (groups can be run by name) |
| `echo_test.py` (`--quick`) | barge-in vs CVA's own voice on speakers: synthetic speaker echo (colouring, distortion, reverb, timing errors) with and without a user voice, real Silero VAD and (full run) Parakeet |
| `tts_crash_test.py` | 7.2: the in-process kokoro-tts server under concurrent speak/stop/interrupts/chat switches, TTS process death, the bridge guard (fake stdio TTS server `fake_tts_server.py`) |
| `scroll_checks.py` | 7.1 auto-scroll checks, run by `ui_smoke_test.py` and `phone_ui_test.py` |
| `release_check.py` | checks a release build (`--dist DIR`, `--no-dmg`, `--offline`) |
| `update_test.py` | 7.3: in-app updates against a local fake release server (small signed test bundles in build/r7-update, temp install folders) |
| `install_test.py` | 7b: the one-line installer `install.sh` against a local fake GitHub (temp HOME and install folders, never /Applications; shellcheck when available) |
| `release_verify.py` | 7.4: a published release, end to end with the updater against the real GitHub API (download + checks into build/, no install) |
| `run_ci.py` | the light tests GitHub Actions runs (no models, mic, GUI or Claude); `--list` shows which tests are local-only and why |

## Live (small Claude Haiku requests)

`engine_test.py`, `popup_test.py`, `mode_test.py`, `app_info_test.py`, `app_control_test.py`,
`orchestrator_test.py`, `restart_live_test.py`, `warmup_live_test.py`, `schedules_live_test.py`,
`shared_tts_live_test.py`, `chats_live_test.py`, `nested_live_test.py`, `model_live_test.py`,
`grep_live_test.py`, `voice_input_test.py`, `replay_test.py`, `screen_live_test.py` (a fake screen: nothing is
captured or clicked on the real Mac).

## Audio fixtures

`two_part_question.wav` and `short_pause.wav` are synthetic: Kokoro-rendered sentences ("Hey Claude,
what files are in this folder?" / "And can you give me a short summary of the README?", and "Can you
check the weather for tomorrow … and tell me if I need an umbrella?"), laid out with the pauses the
tests expect. Regenerate them with `tts/server.py --render`.

`audio/` holds more synthetic Kokoro audio made by `make_echo_fixtures.py`: CVA's own speech and short user
interruptions (some in other voices) for `echo_test.py`, and `turn_*.wav` sentences with a 1.8 s pause in the
middle for the smart end-of-turn check.
