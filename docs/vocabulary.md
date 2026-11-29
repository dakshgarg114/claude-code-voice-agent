# Custom vocabulary: exact fixes plus near-miss correction

CVA fixes words that speech recognition keeps getting wrong in two passes, applied to every
transcript (final and live):

1. **Exact replacements** from `vocabulary.json` in the data folder (`"cloud code": "Claude Code"`),
   whole words, any case, separators between words may be spaces, `-`, `_`, `,` or `.`. Claude adds
   entries itself when you correct it (`mcp__app__add_vocabulary`).
2. **Near-miss correction** (Settings > Audio > *Fix near-misses*, on by default): words that sound
   close to a *known term* are replaced by it. Known terms are the right-hand sides of the
   vocabulary plus a few built-in names (Claude Code, Tailscale, CVA). So "clawed code", "claud code"
   and "Claude code" become *Claude Code*, "tale scale" becomes *Tailscale*, and "C V A" becomes *CVA*,
   without listing every possible mis-hearing.

## How near-miss matching works

The approach comes from the open-source dictation app
[Handy](https://github.com/cjpais/Handy) by CJ Pais (MIT licence), function `apply_custom_words` in
`src-tauri/src/audio_toolkit/text.rs`. Thank you, Handy.

- Every run of 1 to 3 words is reduced to a key: lowercase letters and digits only, joined together
  ("C V A" → `cva`, "clawed code" → `clawedcode`). This catches terms split into pieces.
- Each key is compared with each known term's key. The score is the Levenshtein edit distance divided
  by the longer length. If both keys have the same Soundex code (they sound alike), the score is
  multiplied by 0.3.
- Terms whose length differs by more than 25% (at least 2 letters) are skipped. The best score under
  the threshold wins (0.18, Handy's default), and the closest run wins over a longer one. Matches never
  cross punctuation. Punctuation and a possessive "'s" around the match are kept, and so is the
  original spacing.

## Safeguards against over-correcting

Ordinary speech mustn't be "corrected", so CVA adds a few rules of its own:

- **A single real word is never changed.** Words in the macOS dictionary (`/usr/share/dict/words`,
  ~236,000 words) are left alone when they stand on their own: "cloud", "clawed", "tail" and "scale"
  stay as they are. Words of fewer than 3 letters on their own are also left alone.
- **Runs made only of real words need a much closer match.** For these the threshold is 0.10 instead
  of 0.18, so the run must sound alike and differ by only a few letters: "clawed code" (score 0.09)
  passes, "Claude stops" doesn't.
- **Full Soundex codes.** Handy uses the usual 4-character Soundex. Because the keys join several
  words, 4 characters made "Claude stops" sound like "Claude Code" (both `C432`). CVA keeps the whole
  code (`C43213` vs `C4323`).
- **Code and paths are skipped.** Tokens with backticks, slashes, dots or other non-word characters
  (`.claude/agents/`, `` `tailscale serve` ``, URLs) are never touched.

Checked against 1,206 lines of this project's own prose (README, build plans, progress notes). The only
changes were the mis-hearing examples themselves ("cloud code", "C V A") and lowercase "tailscale"
capitalised. The tests are in `tests/round5_test.py vocabulary`: real mis-hearings from this project,
near-misses, and sentences that must stay unchanged.
