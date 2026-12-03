# Round 9 build plan (agreed with the user 2026-12-03)

Base: v1.5.0 (released and installed). Work on `main` with one commit per item, tracking progress in
`docs/dev-history/PROGRESS.md` under "Round 9". Keep token use low: targeted reads, no sub-agents.

## 9.1 Updater: "Errno 32 Broken pipe"
- On the user's other Mac, the in-app update 1.4.0 → 1.5.0 failed with "[Errno 32] Broken pipe". On this Mac it
  worked. We don't have the other Mac's log.
- Find every path in the update flow (`app/updater.py`, the engine's update section, the swap script) that
  can raise BrokenPipeError and fix it. Suspects:
  - print or log writes to a closed stdout/stderr, for example when the app was launched by install.sh or
    Terminal and that pipe has since closed;
  - a subprocess pipe (hdiutil, ditto, shasum, codesign) with a closed reader;
  - an HTTP download where the connection drops mid-read.
- Make the logging safe: redirect stdout/stderr to the log file or devnull at app start if they're not a
  TTY, and ignore BrokenPipe in log writes.
- Retry the download (2 retries, with resume if the server allows it).
- If the update still fails, show the step and the full error in the bar, and write a traceback to CVA.log.
- Add a test that simulates closed stdout plus an update.
- The other Mac's CVA.log (the user pasted it) has NO "update:" lines at all, so the failed update logged
  nothing. Log every update step (check, download, verify, unpack, swap) and any failure with a traceback.
- The same log has heavy spam on every new session, about 20 lines like "mcp: could not turn off claude.ai
  Notion: Server not found: claude.ai Notion" (Slack, Gmail, Google Drive, Figma, ...). Something still tries
  to toggle claude.ai connector servers off even though 8.2's ENABLE_CLAUDEAI_MCP_SERVERS=false means they're
  never loaded. Skip claude.ai servers in that code path (or stop doing it at all), and log at most one
  line.

## 9.2 Make the app lighter (currently 1.7 GB installed)
Measured in the 1.5.0 bundle: site-packages has torch 502 MB, claude_agent_sdk 367 MB (bundled Claude
Code: KEEP IT, the user decided), mlx 244 MB, llvmlite 124 MB, transformers 57 MB, scipy 52 MB, babel 35 MB,
sklearn 25 MB, spacy 20 MB, sympy 18 MB, and so on.
- Find out which packages are actually imported at runtime (STT parakeet-mlx, Kokoro MLX + misaki/espeak,
  Silero VAD, RNNoise, the app). Drop everything else from the bundle (build_release.sh and requirements):
  llvmlite/numba, sklearn, sympy, transformers, babel and the rest if they're unused.
- Remove torch: run Silero VAD via onnxruntime (the silero_vad package ships an ONNX model) or another
  lightweight path. Check whether Kokoro or misaki needs torch; if so, find the minimal way around it.
- Also strip tests, `__pycache__`, `.pyi` files, docs and unused dylibs where safe.
- Target: about 1 GB or less. Report the before and after per package.
- Verify everything still works: the release_check suite, plus an STT, TTS and VAD smoke test with test audio
  (no speakers).

## 9.3 Settings > About
A new **About** tab with:
- **About me** (show exactly this, first person):
  > I'm Daksh Garg, an engineer at Silence Laboratories who ships threshold cryptography (MPC wallets) into
  > real products like CoinDCX, MetaMask and ZenGo. Lately I build with AI agents: MCP servers, multi-agent
  > systems on Claude, and tools like CVA. Codeforces Master, IIT (BHU) Varanasi.
- Links: **dakshgarg.dev** (https://dakshgarg.dev) and the GitHub repo. Open them in the default browser.
- **Why CVA:** a short paragraph. CVA exists to talk to Claude Code hands-free. It's local-first: speech
  recognition and the voice run on the Mac, and only text goes to Claude. The user stays in control of every
  permission. It's open source (MIT). Base it on the README's ideology section; keep it short.
- **History:** 4–6 short lines from the CHANGELOG. It started as a voice loop for Claude Code, then became an
  orchestrator with helper agents, background chats, phone access, in-app updates, and so on. It was built
  round by round, mostly by Claude Code itself.
- The version, build number and license.

## 9.4 First-run setup that's friendly
Review install.sh, the README install steps and the app's first launch as a brand-new user would meet them,
then make them smooth.
- A **welcome flow** on first launch (and re-runnable from Settings > About > "Run setup again"):
  1. Welcome, with one line on what CVA is.
  2. Claude sign-in check: detect whether Claude Code is logged in. If not, a button runs the login.
  3. Permissions: Microphone, Accessibility and Screen Recording, each with a status dot, a "Grant" button
     that opens the right System Settings pane, and live re-checking.
  4. Models: download Parakeet, Kokoro and VAD with progress bars, sizes and a retry button.
  5. Test: a mic level meter with "say something" showing the live transcript, and a "play test voice"
     button.
  6. Choose voice or typing mode and the workspace folder. Done.
- Skipping is always possible. Clear errors in plain words.
- README: a short, clear "Install in 1 minute" section, with the Gatekeeper "Open Anyway" step explained
  with simple instructions.

## 9.5 Images in chat
- Paste (Cmd+V) or drag and drop images into the composer, plus an attach (📎) button for image files.
- Show thumbnails in the composer (removable) and in the sent message (click to enlarge).
- Send them to Claude as image content blocks with the text.
- Works in main chats; also in the phone web UI if easy.
- Downscale big images (for example a 2000 px max side) to keep tokens down. The 32 MB buffer from 8.6
  stays.
- Store them with the chat so they show again after a restart.

## 9.6 Finish
- Version 1.6.0: run the tests, update the CHANGELOG, build into `build/release-1.6.0/`.
- **Do not** push, tag, release or install. The orchestrator asks the user.
- Write "How to test round 9" in PROGRESS.md, then create `build/round9.done`.

## Rules
- Never quit, kill or modify the running /Applications/CVA.app. Only read ~/Library/Application Support/CVA.
- No sound through the speakers. No screen, mic or cursor control.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
