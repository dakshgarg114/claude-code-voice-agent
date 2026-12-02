"""A scripted stand-in for ClaudeSDKClient, used by the detached agent runner in tests (spec "fake").

What it does depends on words in each query:
  SLEEP:<s>      wait s seconds before answering (so a test can quit the "app" mid-turn)
  LIMIT          answer like a usage-limit stop (RateLimitEvent rejected + synthetic error + error result)
  PERM:<Tool>    ask the permission callback for <Tool> and report the answer
  HUB:<tool>     call a hub tool (e.g. HUB:list_agents) through the runner and report the answer
  SUB            start an internal sub-agent (Task tool_use, inner messages, its result)
  BGSUB          start a background sub-agent that finishes later (task_started / task_notification)
  CRASH          (8.3) the CLI "dies" mid-turn: receive_messages raises; CRASHALWAYS does it on resumes too
  anything else  answer "done: <text>"
Resumed sessions (options.resume) answer "resumed <session>: <text>".
"""

import asyncio
import re
import time
import uuid

from claude_agent_sdk import (AssistantMessage, RateLimitEvent, ResultMessage, SystemMessage, TextBlock,
                              ToolResultBlock, ToolUseBlock, UserMessage)
from claude_agent_sdk.types import RateLimitInfo


class FakeClient:
    def __init__(self, options, runner=None):
        self.options = options
        self.runner = runner
        self.q: asyncio.Queue = asyncio.Queue()
        self.session = options.resume or ("fake-" + uuid.uuid4().hex[:8])
        self.resumed = bool(options.resume)
        self.task = None

    async def connect(self):
        return None

    async def disconnect(self):
        if self.task:
            self.task.cancel()

    async def interrupt(self):
        if self.task:
            self.task.cancel()
            self.task = None
            await self.q.put(self._result("interrupted", error=True, subtype="error_during_execution"))

    async def query(self, text):
        self.task = asyncio.get_running_loop().create_task(self._answer(str(text)))

    def _result(self, text, error=False, subtype="success"):
        return ResultMessage(subtype=subtype, duration_ms=10, duration_api_ms=5, is_error=error, num_turns=1,
                             session_id=self.session, total_cost_usd=0.001, usage={}, result=text)

    def _say(self, text, parent=None, error=None, model="fake"):
        return AssistantMessage(content=[TextBlock(text=text)], model=model, parent_tool_use_id=parent, error=error)

    async def _answer(self, text):
        put = self.q.put
        m = re.search(r"SLEEP:(\d+(?:\.\d+)?)", text)
        await put(self._say(f"working on it ({text[:40]})"))
        if m:
            await asyncio.sleep(float(m.group(1)))
        if "LIMIT" in text:
            info = RateLimitInfo(status="rejected", resets_at=int(time.time()) + 3, rate_limit_type="five_hour")
            await put(RateLimitEvent(rate_limit_info=info, uuid="u1", session_id=self.session))
            await put(self._say("You've hit your 5-hour limit · resets 7:30pm (Europe/London)", error="rate_limit",
                                model="<synthetic>"))
            await put(self._result("You've hit your 5-hour limit · resets 7:30pm (Europe/London)", error=True))
            return
        m = re.search(r"PERM:(\w+)", text)
        if m:
            r = await self.options.can_use_tool(m.group(1), {"command": "echo hi"}, None)
            ok = type(r).__name__ == "PermissionResultAllow"
            await put(self._result(f"permission {m.group(1)}: {'allowed' if ok else 'denied: ' + getattr(r, 'message', '')}"))
            return
        m = re.search(r"HUB:(\w+)", text)
        if m and self.runner:
            tools = {t.name: t.handler for t in self.runner.hub_tools()}
            r = await tools[m.group(1)]({"id": "a1"} if m.group(1) == "get_agent_result" else {})
            await put(self._result("hub: " + r["content"][0]["text"][:300]))
            return
        if "BGSUB" in text:
            tid = "toolu_bg" + uuid.uuid4().hex[:6]
            await put(AssistantMessage(content=[ToolUseBlock(id=tid, name="Agent", input={
                "description": "background digger", "subagent_type": "general-purpose", "prompt": "dig",
                "run_in_background": True})], model="fake"))
            await put(SystemMessage(subtype="task_started", data={"task_id": "t1", "tool_use_id": tid,
                                                                  "description": "background digger"}))
            await put(UserMessage(content=[ToolResultBlock(tool_use_id=tid, content="Async agent launched; running in the background")]))
            await put(self._result("started a background digger"))
            await asyncio.sleep(1.0)
            await put(self._say("digging…", parent=tid))
            await put(SystemMessage(subtype="task_notification", data={"task_id": "t1", "tool_use_id": tid,
                                                                       "status": "completed", "summary": "found gold"}))
            await put(self._say("The digger found gold."))
            await put(self._result("final: the digger found gold"))
            return
        if "SUB" in text:
            tid = "toolu_" + uuid.uuid4().hex[:6]
            await put(AssistantMessage(content=[ToolUseBlock(id=tid, name="Task", input={
                "description": "count files", "subagent_type": "Explore", "prompt": "count the files"})], model="fake"))
            await put(self._say("Counting the files now.", parent=tid))
            await put(AssistantMessage(content=[ToolUseBlock(id="toolu_in1", name="Glob", input={"pattern": "*"})],
                                       model="fake", parent_tool_use_id=tid))
            await put(UserMessage(content=[ToolResultBlock(tool_use_id=tid, content="There are 7 files.")]))
            await put(self._result("the sub-agent counted 7 files"))
            return
        if "CRASHALWAYS" in text and not self.resumed:
            self.session = "fake-crashalways-" + uuid.uuid4().hex[:6]
        if ("CRASH" in text and not self.resumed) or "crashalways" in self.session:
            await put(SystemMessage(subtype="init", data={"session_id": self.session}))
            await asyncio.sleep(0.2)
            await put(RuntimeError("Command failed with exit code 1 (fake CLI crash)"))
            return
        prefix = f"resumed {self.session}: " if self.resumed else "done: "
        await put(self._result(prefix + text[:200]))

    async def receive_messages(self):
        while True:
            m = await self.q.get()
            if isinstance(m, Exception):
                raise m
            yield m
