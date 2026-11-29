# Orchestrator workspace

This folder is where CVA's (Claude Code Voice Agent's) orchestrator (the Claude Code session you talk to) runs. The
app creates it as `~/Desktop/Orchestrator` from `workspace-template/` in the claude-voice-agent repo
(in the first-run setup wizard, or when `setup.sh` runs) and git-inits it. Files that already exist are
never overwritten. You can pick another folder in the wizard or in the app's settings.

What's here:

- `CLAUDE.md`: standing instructions for the orchestrator (keep spoken replies short, delegate long
  work to helper agents, report results). Edit it freely; add your own preferences at the bottom.
- `.claude/agents/`: helper agent definitions. Each is a Markdown file with YAML frontmatter
  (`name`, `description`, `tools`) followed by the agent's instructions. Examples: `researcher`,
  `coder`, `reviewer`.
- `.claude/skills/`: skills, one folder each with a `SKILL.md` (frontmatter `name` and
  `description`, then the steps). Claude loads a skill when its description matches the request.
  Examples: `status-report`, `delegate-task`.

Helper agents are spawned by the orchestrator through the app's `mcp__app__spawn_agent` tool. Every
spawn needs your approval, by popup or by voice.

The app's sidebar has an editor for these files. Changes apply to new chats or sessions.
