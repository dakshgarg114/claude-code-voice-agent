---
name: status-report
description: Give the user a short spoken status of everything in progress (helper agents, their current step, anything waiting for the user). Use when the user asks "what's going on", "status", "how's it going" or "what are you working on".
---

# Status report

Helper results and failures arrive silently in the background, so this skill is how the user hears
about them. Give a full answer.

1. Call `mcp__app__list_agents` for every helper and its state (running, done, failed, waiting for
   approval, stopped). For finished or failed ones the user hasn't heard about, call
   `mcp__app__get_agent_result` to get the result or the error.
2. Say it aloud in at most three sentences: what needs the user first, then what finished or failed
   (with the key result in a few words), then how many are still running.
3. If nothing is running and nothing new finished, say so in one sentence.
4. If the user then says "tell me when it's done" about a running helper, call
   `mcp__app__notify_when_done` with its name, so its result is spoken as soon as it finishes.
5. Offer details ("Want the details on the coder's changes?") rather than reading them out. Put file
   paths or long results in writing, not speech.
