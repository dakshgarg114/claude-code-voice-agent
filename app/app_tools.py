"""Tools the app gives Claude, as an in-process SDK MCP server named "app" (tools appear to Claude
as mcp__app__<name>). Each tool calls back into the Engine."""

from claude_agent_sdk import create_sdk_mcp_server, tool


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


def build_app_server(engine):
    tools = []

    def add(t):
        tools.append(t)
        return t

    # ---------------------------------------------------------------- vocabulary (item 17)
    @add
    @tool("add_vocabulary", "Add a speech-recognition correction: whenever the transcript contains "
          "`wrong` (whole words, any case) it is replaced with `right`. Use when the user corrects a "
          "mis-heard word, or a mis-hearing is obvious from context.", {"wrong": str, "right": str})
    async def add_vocabulary(args):
        try:
            engine.vocab.add(args["wrong"], args["right"])
        except ValueError as e:
            return _err(str(e))
        return _ok(f"Added: '{args['wrong']}' -> '{args['right']}'.")

    @add
    @tool("list_vocabulary", "List the speech-recognition corrections (mis-hearing -> correct word).", {})
    async def list_vocabulary(_args):
        entries = engine.vocab.entries()
        return _ok("\n".join(f"{k} -> {v}" for k, v in entries.items()) or "(empty)")

    @add
    @tool("remove_vocabulary", "Remove a speech-recognition correction by its mis-heard phrase.",
          {"wrong": str})
    async def remove_vocabulary(args):
        return _ok("Removed." if engine.vocab.remove(args["wrong"]) else "No such entry.")

    for extra in getattr(engine, "extra_app_tools", lambda: [])():
        tools.append(extra)

    return create_sdk_mcp_server("app", tools=tools), {f"mcp__app__{t.name}" for t in tools}
