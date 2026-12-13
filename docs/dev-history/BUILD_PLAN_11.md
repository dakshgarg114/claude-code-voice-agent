# Round 11 build plan (draft, agreed items so far — 2026-12-12)

## 11.1 Phone connectivity fixes
Being done first by the `phone-test` helper (see PROGRESS.md "Phone connectivity"). Symptoms on iPhone
Safari and Chrome, over LAN and Tailscale: lag, hangs, page not loading, repeated disconnects, starting right
after the first message.

## 11.1a Full CVA on the phone (user decided 2026-12-13)
- The phone gets everything the Mac window can do: all settings tabs, Agents & Skills, schedules, chats,
  image upload (camera/library), hands-free voice chat with spoken replies on the phone, prompts/approvals.
- Approach: serve the same UI the Mac uses, responsive for phones, over the new SSE + POST transport (no
  second UI to maintain). Keep the reliability fixes (event ids/replay, heartbeat, compression, clips).
- The phone may change every setting, including full access, screen control, phone network and phone off
  (no Mac confirm).
- While the phone is in voice chat, the Mac's mic pauses automatically; it resumes when the phone stops.
- Release 1.8.0 after end-to-end testing passes.

## 11.1b Quieter usage-warmup failures
Usage warmup (engine.py warmup/_warmup_query) logs a full traceback each time it fails (e.g. expired login).
Log one timestamped line instead, back off, and show "Sign in to Claude again" in the UI if it's an auth error.

## 11.2 Claude connectors in CVA
- CVA shows the connectors **already connected in the user's Claude account** (claude.ai connectors) plus
  Claude Code MCP servers. It never adds or authorises connectors itself; the user connects new ones in
  Claude, and CVA only sees the existing ones.
- Settings gets a **Connectors** section listing each one with an on/off toggle (and a refresh).
- Toggles apply to **new chats**: a new chat starts with only the enabled connectors. Running chats are
  untouched.
- This replaces the round-8 blanket `ENABLE_CLAUDEAI_MCP_SERVERS=false`. Default for newly seen
  connectors: decide with the user before building. Keep the "could not turn off claude.ai" log spam out.
- Don't describe connectors in CVA's context prompt (Claude Code already knows its tools).
