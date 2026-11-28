# Kokoro TTS MCP

Local, streaming English text-to-speech for Claude Code on Apple Silicon, using Kokoro-82M (MLX). Audio starts playing as soon as the first short chunk is generated; the rest is generated while it plays.

## Tools

| Tool | What it does |
|---|---|
| `speak(text, voice?, speed?, interrupt?, wait?)` | Speaks text aloud. Returns immediately; audio streams sentence by sentence. Markdown is cleaned up and code blocks are skipped. |
| `stop()` | Stops speaking and clears the queue. |
| `list_voices()` | Lists voice ids. |

Default voice is `af_heart`. US (`a*`) and British (`b*`) English voices are available.

## Add to Claude Code

```bash
claude mcp add kokoro-tts --scope user -- /Users/daksh/Desktop/Research/MCP/TTS/.venv/bin/python /Users/daksh/Desktop/Research/MCP/TTS/server.py
```

Optional env vars (add with `-e NAME=value` before `--`): `KOKORO_VOICE`, `KOKORO_SPEED`.

## Test without Claude Code

```bash
.venv/bin/python test_client.py
```

## Notes

- The model loads in the background when the session starts (a few seconds). A `speak` call made before then waits for it.
- Everything printed by the TTS libraries goes to stderr; stdout carries only MCP messages.
