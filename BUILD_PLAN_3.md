# Build plan, round 3: production app + DMG

Goal: a self-contained **Voice Agent.app** packaged as **Voice Agent.dmg**, which the user can copy to
another Apple Silicon Mac, drag to Applications and run. No repo, no `.venv` and no Homebrew are needed on
that Mac. Speech models are **not** bundled: the first-run setup wizard (round 2, R6) downloads them.
The user agreed this by voice on 2026-11-29.

Repo: `/Users/daksh/Desktop/Research/claude-voice-agent` (pushed to the private GitHub repo
`dakshgarg114/claude-code-voice-agent`, remote `origin`).

## Ground rules (must follow)

- Work only inside this repo. Don't modify `~/Desktop/Research/voice-agent`, `~/Desktop/Research/MCP/TTS`,
  `~/.claude.json`, `~/.claude/settings*.json` or `~/claude-orchestrator`.
- **The user is talking to "Voice Agent Dev" right now, and it is your parent.** Never kill, quit or
  restart it. Never overwrite `dist/Voice Agent Dev.app` or touch
  `~/Library/Application Support/Voice Agent Dev`.
- The old non-Dev "Voice Agent" app isn't in use, and you may quit it if it's running. **Don't** delete or
  edit `~/Library/Application Support/Voice Agent` (the production app will reuse it later). For tests, use
  a throwaway data dir via an override (add an env var such as `VOICE_AGENT_DATA_DIR` if none exists).
- No audio through the speakers, and don't open the mic. Use `KOKORO_MUTE=1` / muted TTS and no-mic test
  modes, as in rounds 1 and 2. Live tests use `claude-haiku-5-5`.
- No `git push` (the orchestrator pushes after checking), no sudo, no Homebrew or system installs. You
  may download a standalone Python build (e.g. python-build-standalone via `uv`, which `setup.sh`
  already knows about) into `build/`.
- Commit after each item. Add a "Round 3" section to `PROGRESS.md` (status per item, what changed, how it
  was verified, one line per item so it can be read aloud). Keep all existing tests passing.
- Use at most 2 subagents at a time. Commit often so the work survives if you're stopped by a usage
  limit. Don't stop to ask questions. Make sensible decisions and note them in PROGRESS.md.

## Items

### P1. Production identity and paths
- Name **Voice Agent**, bundle id `local.voice-agent`, data dir `~/Library/Application Support/Voice Agent`,
  log `~/Library/Logs/Voice Agent.log`. Dev stays exactly as it is (`VOICE_AGENT_DEV=1` path).
- Everything the app needs must resolve relative to the bundle when frozen: the app code, the `tts/`
  server, `workspace-template/`, the UI assets and icons. Remove any hard-coded repo path or `.venv`
  assumption, especially how the kokoro-tts MCP server is launched (it must use the bundled Python) and
  the R2 "About this app" source path (when it's a release build, say so and show the bundle path, plus the
  GitHub repo as the source).
- First run on a Mac with no settings → the setup wizard. The workspace default stays `~/Desktop/Orchestrator`.

### P2. `build_release.sh` → self-contained `dist/Voice Agent.app`
- Bundle a relocatable Python 3.12 (python-build-standalone) under `Contents/Resources/python`, and install
  the pinned `requirements.txt` + spaCy `en_core_web_sm` 3.8.0 into it. Copy the app code, `tts/` and
  `workspace-template/` under `Contents/Resources/`. The `Contents/MacOS/Voice Agent` launcher runs the
  bundled Python and logs to the production log.
- Include the Claude Code CLI that `claude-agent-sdk` bundles. The other Mac signs in to Claude Code on
  first use. Find out what the SDK needs for that, and make the wizard or the README say how (e.g. a
  wizard step or note: "Sign in to Claude Code": run the bundled CLI's login, or detect an existing login).
- Strip the bloat: `__pycache__`, tests, pip caches and unused large packages, wherever that's safe. Report
  the final .app size.
- Info.plist: version 1.0.0, `NSMicrophoneUsageDescription`, LSMinimumSystemVersion 13.0,
  arm64 only (check for Apple Silicon at launch, with a clear message otherwise).
- Ad-hoc code sign (`codesign --force --deep --sign -`) and verify with `codesign --verify`.
- Must not touch `dist/Voice Agent Dev.app`.

### P3. Model download in the wizard works from the release app
- The wizard's model step must download Parakeet (`mlx-community/parakeet-tdt-0.6b-v2`) and Kokoro
  (`mlx-community/Kokoro-82M-bf16`) into the HF cache using the bundled Python, with progress, Retry and
  skip. It detects models that are already cached. Test the detection here (models are already cached).
  Test a download by pointing `HF_HOME` at a temp dir and downloading at least the small Kokoro model.
  Delete that temp dir afterwards.

### P4. `Voice Agent.dmg`
- `hdiutil` DMG (UDZO) containing `Voice Agent.app` plus an `Applications` symlink, so it can be
  drag-installed. Volume name "Voice Agent". Output `dist/Voice Agent.dmg`. Report the size.

### P5. Verify the release build on this Mac
- Launch the bundled app's Python headlessly or in a hidden webview, with a throwaway data dir,
  `HOME`-independent where possible, muted TTS and no mic. Check that the wizard appears on a fresh data
  dir, a text-only turn works with `claude-haiku-5-5`, the kokoro-tts MCP server starts from the bundle,
  and there are no import errors. Check that nothing references the repo path
  (`grep -r "Desktop/Research" "dist/Voice Agent.app"` must be empty, apart from docs).
- Mount the DMG, copy the app to a temp folder, launch-check it from there (so it's proven to be
  relocatable), then unmount.

### P6. Docs
- README: an "Install on another Mac" section covering download/AirDrop the DMG → drag to Applications
  → first launch with right-click → Open (or System Settings → Privacy & Security → Open Anyway, or
  `xattr -dr com.apple.quarantine "/Applications/Voice Agent.app"`) → wizard → Claude Code sign-in →
  mic permission. State the requirements (Apple Silicon, macOS 13+, internet on first run, a Claude account).
- `build_release.sh` usage, and how to bump the version.
- PROGRESS.md Round 3: a test list, "How to install (for you)", and a 2-3 sentence spoken summary.
- `dist/` stays git-ignored. Don't commit the .app or the .dmg.
