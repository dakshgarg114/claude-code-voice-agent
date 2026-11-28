# Remote Control for an Agent SDK session (item 21)

Checked against the SDK in this repo's `.venv`: `claude_agent_sdk` 0.2.189, bundled CLI
`_bundled/claude` 2.1.332 (built 2026-11-24).

## Verdict: possible

A session started through the Agent SDK (stream-json mode) can turn Remote Control on and off at
runtime with a **control request**. Use this:

```json
{"type": "control_request", "request_id": "...",
 "request": {"subtype": "remote_control", "enabled": true, "name": "Voice Agent"}}
```

`enabled: false` turns it off again. The success response is:

```json
{"session_url": "...", "connect_url": "...", "environment_id": "...",
 "bridge_epoch": 0, "bridge_session_id": "..."}
```

`session_url` is the claude.ai/code link for this session (show it, or render a QR code for the phone).

The Python SDK has no public method for this yet. Send it through the client's internal
control-request helper:

```python
resp = await client._query._send_control_request(
    {"subtype": "remote_control", "enabled": True, "name": "Voice Agent"}, timeout=60)
url = resp.get("session_url")
...
await client._query._send_control_request({"subtype": "remote_control", "enabled": False})
```

`_query` is private, so wrap the call in `try/except`. On an older CLI, or when Remote Control is
unavailable, the request fails with an error message. Show that message as the button's tooltip.

Optional fields the CLI accepts: `reattach_session_id` (reattach an earlier claude.ai session),
`keep_session_on_exit`, `work_secret`. The last one is internal, for hosts that run their own bridge
environment. We don't need any of them.

To decide whether the button should be enabled at all, read `await client.get_server_info()` (the
initialize response). It carries `remote_control_available` (false when Remote Control can never work
here, e.g. disabled by policy or no first-party provider) and `remote_control_auto_enable` (the user's
"Enable Remote Control for all sessions" choice, which hosts are expected to mirror). Both fields are
marked `@internal`, so treat a missing field as "available" / "false".

## What does NOT work

- **`ClaudeAgentOptions(extra_args={"remote-control": None})`, i.e. `--remote-control` / `--rc`.**
  The SDK passes `extra_args` straight through as CLI flags (`subprocess_cli.py`, the
  `for flag, value in self._options.extra_args.items()` loop), and the CLI accepts the flag. But in the
  CLI's main action (`qo=o.remoteControl??o.rc`) the value is only used on the interactive path. It goes
  to the onboarding/REPL setup (`remoteControlOption`, `getBridgeDisabledDiagnosis`, "--rc flag
  ignored."). The `-p`/stream-json path never reads it. `--help` also says "Start an **interactive**
  session with Remote Control enabled".
- **Sending `/remote-control` as a prompt.** The slash command is `type:"local-jsx"` (an Ink UI
  command), and those don't run in headless mode.
- **`remoteControlAtStartup: true` in settings.** This only auto-connects interactive sessions. For SDK
  hosts the CLI just reports the value as `remote_control_auto_enable` so the host can send the
  control request itself. Also, a project or local settings file can't turn it on (the CLI ignores
  `true` there), and we must not edit `~/.claude/settings.json`.
- **`claude remote-control` (server mode).** This works, but it starts new sessions of its own. It
  doesn't share the voice agent's session.

## Evidence (bundled CLI 2.1.332)

- The TypeScript SDK's Query class, embedded in the binary, has `enableRemoteControl(e,s,r)`, which
  sends `this.request({subtype:"remote_control",enabled:e,...s!==void 0&&{name:s},
  reattach_session_id:..., keep_session_on_exit:..., work_secret:...})` and reads
  `response.bridge_session_id`. This is the API VS Code and Claude Desktop use. The docs confirm both
  can turn on Remote Control with `/remote-control`, and both are Agent SDK hosts.
- The headless control handler: `else if(Y.request.subtype==="remote_control"){ ... if(ve.enabled&&
  n.isRemoteTransport()) error "Remote Control cannot be enabled from inside a remote session" ...
  initReplBridge / HEADLESS_BRIDGE_... ... Cn(Y,Dy(Bn,gt)) }`. It answers with
  `Dy(j,te)={session_url, connect_url, environment_id, bridge_epoch, bridge_session_id}`. With
  `enabled:false` it tears the bridge down and answers with an empty success.
- The schema docs in the binary also mention "claude -p's Remote Control bridge lane", meaning a
  print-mode session with a Remote Control bridge.
- Initialize response fields `remote_control_available`, `remote_control_auto_enable` and
  `remote_control_auto_on_by_default`, documented as "so IDE hosts can mirror TUI behavior".
- Docs: https://code.claude.com/docs/en/remote-control. Remote Control can be started from the CLI,
  the Desktop app or the VS Code extension. Requirements: a claude.ai login on a Pro, Max, Ultra,
  Team or Enterprise plan. **API keys are not supported.** On Team and Enterprise an Owner must enable
  it. It's unavailable with `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` or
  `CLAUDE_CODE_DISABLE_FEATURE_FLAGS` set. The docs add that forking from the browser is declined for
  sessions "hosted by the VS Code extension or another app built on the Agent SDK", which confirms that
  SDK-hosted sessions can be Remote Control sessions.

## Caveats for the app

- **The protocol is internal.** It isn't in the Python SDK's public API, and a CLI update could change
  it. Feature-detect: if the request errors, disable the button and use the error text as the tooltip.
- **Only the session that sends the request is reachable.** In the multi-agent tree, Remote Control
  covers the orchestrator only, unless each child session sends its own request.
- **The phone can act as the user.** Remote Control lets the phone send prompts, answer permission
  prompts and change the model and permission mode. Make it opt-in (the sidebar button) and show
  clearly when it's on.
- **Not live-tested.** No Remote Control session was started during this research, per the build
  rules.
