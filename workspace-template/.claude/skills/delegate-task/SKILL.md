---
name: delegate-task
description: Turn a spoken request into a well-scoped task for a helper agent and spawn it with mcp__app__spawn_agent. Use when a request is long, multi-step, or would block the conversation for more than a minute or two.
---

# Delegate a task

1. Restate the goal in one sentence. If something essential is missing (which repo? which file?
   what counts as done?), ask the user one short question first.
2. Choose the agent type that fits from `.claude/agents/` (researcher, coder, reviewer), or a
   general helper if none fits.
3. Write the task for the helper: the goal, the folder to work in, constraints (don't push, don't
   delete), what to return, and when to stop.
4. Call `mcp__app__spawn_agent` with that task, a one-line reason and, if one fits, `agent_type`.
   If the user asked to be told when it's done ("tell me when it's done", "let me know"), also set
   `notify_when_done: true`. The app asks the user to approve. Tell the user aloud in one sentence
   what you're delegating and why.
5. Carry on with the conversation. The helper's result reaches you silently in the background: don't
   announce it. Report it only when the user asks, or right away (out loud, a sentence or two) if you
   set `notify_when_done`.
6. If the user asks later to be told when it's done, call `mcp__app__notify_when_done` with the
   helper's name; don't start a second helper.
