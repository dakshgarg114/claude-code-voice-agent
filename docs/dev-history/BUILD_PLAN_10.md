# Round 10 build plan (agreed with the user 2026-12-03)

Base: v1.6.0 (released). Work on `main` with one commit per item, tracking progress in
`docs/dev-history/PROGRESS.md` under "Round 10". Keep token use low: targeted reads, no sub-agents.
UI reference: the user likes Handy's settings style (clean grouped cards, toggles, chips). Match CVA's own
look; don't copy Handy's assets.

## 10.1 About tab rewrite, plus the icon fix
- The About tab icon shows a "?" placeholder. Fix it so it shows CVA's real icon (load AppIcon.icns or a
  bundled PNG in both the dev and release builds).
- Replace the About text. No company names and no version-by-version history.
  - **About me:**
    > I'm Daksh Garg, an indie developer building native Mac tools, secure systems and AI agents, with a
    > focus on security, agent design and developer experience.
  - **Why CVA:**
    > To get developers back into flow. You talk, listen and read at the same time: speak your intent, hear
    > the answer, read the details on screen. More of your senses work on the problem at once, and your hands
    > stay free.
  - Keep the dakshgarg.dev and GitHub links, the version/build/license line, and "Run setup again". Remove
    the History section.

## 10.2 Context tab: main agent only; agents in the Agents sidebar
- Settings > Context shows ONLY the main agent's context box (Save, Reset, token count).
- The helper default prompt, and the built-in/default agent types CVA provides, appear in the right
  sidebar's Agents & Skills library as entries that can be viewed and edited, alongside the workspace agent
  types. Keep it simple and clean.

## 10.3 Models manager (speech to text)
- A new Settings tab, **Models**, with a clean card list:
  - The active model, marked.
  - Installed models with their disk size, a **Use** button and **Delete** (you can't delete the active model
    or the only one).
  - Curated recommended models: Parakeet TDT 0.6B v2 (current default), Parakeet TDT 0.6B v3 (multilingual),
    Whisper large-v3-turbo (MLX), and a small/distil Whisper. Each shows size, speed, languages and whether it
    supports custom words.
  - **Search:** a search box that queries Hugging Face for models CVA can actually RUN (the user decided:
    only runnable ones). That means repos compatible with the backends CVA ships, for example parakeet-mlx
    (mlx-community parakeet-*) and mlx-whisper (mlx-community whisper-*). Filter the results to those
    families/formats and show download size.
  - Download with a progress bar and cancel. Only one STT model in RAM at a time: switching unloads the old
    one, and the idle unload still applies. Show total disk used.
- Implement a pluggable STT backend interface (load / transcribe / unload, plus metadata), with adapters for
  Parakeet (existing) and Whisper (mlx-whisper; add it to requirements with `--no-deps` deps listed, and
  keep the app size impact small).
- Speech quality check: a "Test models" button runs the installed models over the user's saved recordings
  (~/Library/Application Support/CVA/recordings, read-only, local only; if none, the bundled test audio)
  and shows speed and agreement/accuracy. Use transcripts as reference only when available; otherwise
  just show the outputs side by side.

## 10.4 Custom Words (Handy style), replacing the vocabulary pairs
- Replace the "mis-heard → correct" vocabulary UI with **Custom Words**: a text box plus **Add**, with the
  words shown as chips with ✕.
- Words feed the existing fuzzy correction (5.10, Handy's apply_custom_words approach). Whisper models
  also get them as the initial prompt (biasing), with Handy's guard against reading the word list back on
  silence.
- **Drop the old pairs** (the user decided). Don't migrate them. Move the old vocabulary.json aside to
  vocabulary.old.json once.
- Update the app MCP tools: replace add_vocabulary/remove_vocabulary/list_vocabulary with
  add_custom_word/remove_custom_word/list_custom_words, and update the default context text that mentions
  vocabulary.

## 10.5 Remove filler words
- A toggle in Settings > Audio (on by default): strip fillers like "um", "uh", "er", "ah", "hmm" (whole
  words, keeping punctuation and capitalization tidy) from final transcripts before sending.
- Keep smart end of turn working: it still sees fillers when deciding whether the user has finished.
- Test it on the test audio (for example "So, um, what was I saying?" becomes "So, what was I saying?").

## 10.6 Notch widget
- A setting (General): "Show CVA in the notch". It's **enabled only on Macs with a notch** (detect it with
  NSScreen safeAreaInsets.top > 0 or auxiliaryTopLeftArea on the built-in display). On other Macs it's
  disabled, with a note that it needs a notch.
- When it's on, show a small borderless, non-activating, click-through window hugging the notch area:
  - Claude plan usage as a thin progress bar or ring, 0–100% of the 5-hour window (from the existing
    rate_limit_event usage).
  - The CVA icon with animated moving lines (a waveform) while CVA is listening in voice mode; static or
    dimmed otherwise.
  - Hovering it (if feasible) shows "Usage 42% · resets 7:30pm".
- Lightweight: no CPU burn when idle. Follow display changes, and hide it when the built-in display is off.

## 10.7 Feedback
- A new Settings tab, **Feedback**, with a text box, a type (Bug / Idea / Other), and an optional "Include
  diagnostics" (app version, macOS, Mac model, the last ~50 log lines with home paths redacted, shown for
  review before sending).
  - **Send via GitHub:** open the browser to a pre-filled new issue at
    github.com/dakshgarg114/claude-code-voice-agent/issues/new (title and body via URL params; keep the
    URL short and trim the log if needed).
  - **Send via email:** open the default mail app (`mailto:`) with the subject and body pre-filled. The
    address comes from a constant `FEEDBACK_EMAIL` in app_info.py. If the constant is empty, hide the email
    button. Leave it EMPTY; the orchestrator fills it in after the user confirms the address.
- Also add a feedback/bug issue template (.github/ISSUE_TEMPLATE is fine; no workflows).

## 10.8 Finish
- Version 1.7.0: run the tests, update the CHANGELOG, build into `build/release-1.7.0/`.
- **Do not** push, tag, release or install. The orchestrator checks the UI on screen and asks the user.
- Write "How to test round 10" in PROGRESS.md, then create `build/round10.done`.

## Rules
- Never quit, kill or modify the running /Applications/CVA.app. Only read ~/Library/Application Support/CVA.
- No sound through the speakers. No screen, mic or cursor control (the orchestrator does the visual checks).
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
