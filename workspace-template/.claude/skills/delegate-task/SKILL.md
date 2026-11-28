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
4. Call `mcp__app__spawn_agent` with that task and a one-line reason. The app asks the user to
   approve. Tell the user aloud in one sentence what you're delegating and why.
5. Carry on with the conversation. When the helper reports back, summarise the result aloud in a
   sentence or two.
