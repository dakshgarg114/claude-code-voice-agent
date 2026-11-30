# Security policy

## Reporting a vulnerability

Please **don't open a public issue** for security problems. Use GitHub's private
[security advisory form](https://github.com/dakshgarg114/claude-code-voice-agent/security/advisories/new)
for this repository. Include what you found, how to reproduce it, and which version (the app's About section,
or `CVA.app/Contents/Resources/VERSION`). You should get a reply within a week.

## What matters most here

CVA runs Claude Code on your Mac with your tools and files, so these areas are the most sensitive:

- **The phone server** (`app/web_server.py`): token checks, which API methods and settings the phone may use,
  what it listens on (Tailscale only / This Mac / LAN).
- **Permissions**: tool permission popups, full access, auto-approved helpers, and which settings need a popup
  to change by voice.
- **Screen control** (`app/screen.py`, `app/app_tools.py`): the password/payment checks and the macOS security
  prompt handling.
- Anything that could send your audio, transcripts, screenshots or files somewhere other than Claude Code and the
  local log.

## Supported versions

Only the latest release gets fixes.
