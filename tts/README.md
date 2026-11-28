# Kokoro TTS MCP

Local, streaming English text-to-speech for Claude Code on Apple Silicon, using Kokoro-82M (MLX). Audio starts playing as soon as the first sentence is generated (and about 0.5 s of audio is buffered); the rest is generated while it plays.

## Tools

| Tool | What it does |
|---|---|
| `speak(text, voice?, speed?, interrupt?, wait?)` | Speaks text aloud. Returns immediately; audio streams sentence by sentence. Markdown is cleaned up and code blocks are skipped. |
| `stop()` | Stops speaking and clears the queue. |
| `list_voices()` | Lists voice ids. |

Default voice is `af_heart`. US (`a*`) and British (`b*`) English voices are available.

## Add to Claude Code

```bash
claude mcp add kokoro-tts --scope user -- "$PWD/../.venv/bin/python" "$PWD/server.py"   # run from tts/
```

Optional env vars (add with `-e NAME=value` before `--`): `KOKORO_VOICE`, `KOKORO_SPEED`,
`KOKORO_MUTE=1` (accept calls, play nothing), `KOKORO_STATE_FILE` (exists while speaking),
`KOKORO_STOP_FILE` (create it to stop speech), `KOKORO_LATENCY` (output latency in seconds, default 0.15),
`KOKORO_PREBUFFER` (seconds buffered before playback starts or resumes, default 0.5).

## Test without Claude Code

```bash
.venv/bin/python test_client.py
```

## Render to a WAV file (no speakers)

```bash
HF_HUB_OFFLINE=1 .venv/bin/python server.py --render /tmp/out.wav "Some text to render."
```

## Audio quality and devices

- **Clean playback.** Text is split into whole sentences (first chunk up to 16 words, later chunks
  merge sentences up to 40 words; only longer sentences are split, at commas/semicolons). Each chunk
  gets a 4 ms raised-cosine fade at both ends and a soft limiter (nothing reaches full scale). A job
  starts playing only after 0.5 s of its audio is buffered (or it is fully generated); if generation
  ever falls behind, playback pauses at a chunk boundary and re-buffers instead of stuttering. The
  stream uses a 150 ms output latency (the old `latency="low"` was about 24 ms, which glitched
  whenever the generator thread held the GIL). The stream runs at Kokoro's 24 kHz; CoreAudio converts
  to the device rate. Stereo devices get the mono signal on both channels.
- **Follows the macOS default output.** `coreaudio.py` reads the current default output/input device
  straight from CoreAudio (ctypes, no extra dependencies). Before each utterance and every 0.5 s while
  the stream is open, the player compares it with the device the stream was opened on; if it changed
  (for example AirPods connected), it closes the stream, re-initialises PortAudio (which otherwise
  keeps a stale device list) and reopens on the new default. A mid-utterance switch just continues on
  the new device. `python coreaudio.py` prints the current defaults.
- **Measuring quality without speakers:** `tests/tts_quality.py` (repo root) renders long texts through
  the real chunking, Kokoro and the real Player callback driven by a simulated real-time device, and
  reports gaps, discontinuities, clipping and first-audio latency for the old and new code.

## Notes

- The model loads in the background when the session starts (a few seconds). A `speak` call made before then waits for it.
- Everything printed by the TTS libraries goes to stderr; stdout carries only MCP messages.
