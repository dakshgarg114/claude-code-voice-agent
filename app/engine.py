"""Background engine for the Mac app: Claude Code session, microphone, speech-to-text, chat storage.

All work runs on one asyncio loop in a background thread. The UI talks to it through the public
methods (safe to call from any thread) and receives events through `emit(dict)`.
"""

import asyncio
import json
import os
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy as np

import voice_agent as va

DATA_DIR = Path.home() / "Library" / "Application Support" / "Voice Agent"
CHATS_DIR = DATA_DIR / "chats"
SETTINGS_FILE = DATA_DIR / "settings.json"

DEFAULT_SETTINGS = {
    "cwd": str(Path.home()),
    "mute": False,          # don't play speech (Claude still "speaks", text shows in the chat)
    "silence": 1.0,         # seconds of silence that end a spoken turn
    "allow": [],            # extra tools beyond the safe read-only set, e.g. ["Edit", "Write", "Bash"]
    "model": None,
    "auto_listen": True,    # turn the mic on when the app opens
}


def _now() -> float:
    return time.time()


class Engine:
    def __init__(self, emit):
        self.emit = emit
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CHATS_DIR.mkdir(parents=True, exist_ok=True)
        self.settings = {**DEFAULT_SETTINGS, **self._read_json(SETTINGS_FILE, {})}

        tmp = tempfile.gettempdir()
        self.state_file = os.path.join(tmp, f"voice-agent-app-speaking-{os.getpid()}")
        self.stop_file = os.path.join(tmp, f"voice-agent-app-stop-{os.getpid()}")

        self.loop = asyncio.new_event_loop()
        self.turns: asyncio.Queue | None = None
        self.client = None
        self.client_key = None      # (chat, cwd, mute, allow, model) the client was built with
        self.busy = False
        self.listening = False
        self.models_ready = False
        self.stt = None
        self.listener = None
        self.chat = self._new_chat_record()
        self._state = None
        self.transcribing = False
        self.client_lock = None

    # ------------------------------------------------------------ public API (any thread)

    def start(self):
        threading.Thread(target=self._run_loop, daemon=True, name="engine").start()

    def snapshot(self) -> dict:
        return {
            "settings": self.settings,
            "chats": self.list_chats(),
            "chat": self.chat,
            "models_ready": self.models_ready,
            "listening": self.listening,
            "busy": self.busy,
        }

    def send_text(self, text: str, via: str = "text"):
        text = (text or "").strip()
        if text:
            self.loop.call_soon_threadsafe(self.turns.put_nowait, (text, via))

    def set_listening(self, on: bool) -> bool:
        if not self.models_ready:
            return False
        if on:
            self.listener.start()
        else:
            self.listener.stop()
        self.listening = on
        self._push_state()
        return self.listening

    def stop(self):
        """Stop speech now and interrupt Claude's current turn."""
        Path(self.stop_file).touch()
        if self.busy and self.client:
            asyncio.run_coroutine_threadsafe(self._interrupt(), self.loop)

    def new_chat(self):
        self._call(self._switch_chat(self._new_chat_record()))
        return self.chat

    def open_chat(self, chat_id: str):
        rec = self._read_json(CHATS_DIR / f"{chat_id}.json", None)
        if rec:
            self._call(self._switch_chat(rec))
        return self.chat

    def delete_chat(self, chat_id: str):
        path = CHATS_DIR / f"{chat_id}.json"
        if path.exists():
            path.unlink()
        if self.chat["id"] == chat_id:
            self.new_chat()
        return self.list_chats()

    def update_settings(self, changes: dict) -> dict:
        changes = {k: v for k, v in changes.items() if k in DEFAULT_SETTINGS}
        new_cwd = changes.get("cwd")
        self.settings.update(changes)
        self._write_json(SETTINGS_FILE, self.settings)
        if "silence" in changes and self.listener:
            self.listener.silence_frames = int(float(changes["silence"]) / va.FRAME_S)
        if new_cwd and new_cwd != self.chat["cwd"]:
            # Claude Code stores sessions per project folder, so a new folder means a new chat.
            self.new_chat()
        elif not self.busy:
            # rebuild with the new settings, same conversation (if busy, the next turn does it)
            self._call(self._ensure_client())
        return self.settings

    def list_chats(self) -> list[dict]:
        out = []
        for p in CHATS_DIR.glob("*.json"):
            rec = self._read_json(p, None)
            if rec and rec.get("messages"):
                out.append({"id": rec["id"], "title": rec["title"], "updated": rec["updated"],
                            "cwd": rec["cwd"]})
        return sorted(out, key=lambda r: r["updated"], reverse=True)

    def shutdown(self):
        try:
            if self.listener:
                self.listener.stop()
            Path(self.stop_file).touch()
            fut = asyncio.run_coroutine_threadsafe(self._close_client(), self.loop)
            fut.result(timeout=5)
        except Exception:
            pass
        for f in (self.state_file, self.stop_file):
            try:
                os.remove(f)
            except OSError:
                pass

    # ------------------------------------------------------------ loop

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.turns = asyncio.Queue()
        self.client_lock = asyncio.Lock()
        self.loop.create_task(self._turn_worker())
        self.loop.create_task(self._watch_state())
        self.loop.run_in_executor(None, self._load_models)
        self.loop.create_task(self._ensure_client())   # warm up Claude + TTS so the first reply is fast
        self.loop.run_forever()

    def _call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _load_models(self):
        try:
            self._status("loading", "Loading speech recognition…")
            self.stt = va.Transcriber()
            self.listener = va.Listener(
                self._on_utterance,
                float(self.settings["silence"]),
                lambda: os.path.exists(self.state_file),
                on_speech_start=lambda: None,   # state is polled from listener.hearing
            )
            self.models_ready = True
            self.emit({"type": "models_ready"})
            if self.settings.get("auto_listen"):
                self.set_listening(True)
            self._push_state(force=True)
        except Exception as e:
            traceback.print_exc()
            self.emit({"type": "error", "text": f"Speech recognition failed to load: {e}"})

    def _on_utterance(self, audio: np.ndarray):
        self.transcribing = True
        self._push_state()
        try:
            text = self.stt.transcribe(audio)
        finally:
            self.transcribing = False
        if text:
            self.send_text(text, via="voice")
        else:
            self._push_state(force=True)

    async def _watch_state(self):
        """Push speaking / listening state and the mic level to the UI ~12 times a second."""
        while True:
            self._push_state()
            if self.listening and self.listener:
                self.emit({"type": "level", "value": round(self.listener.level, 3)})
            await asyncio.sleep(0.08)

    def _push_state(self, force=False):
        if os.path.exists(self.state_file):
            state = "speaking"
        elif self.busy:
            state = "thinking"
        elif not self.models_ready:
            state = "loading"
        elif self.transcribing:
            state = "transcribing"
        elif self.listening and self.listener and self.listener.hearing:
            state = "hearing"
        elif self.listening:
            state = "listening"
        else:
            state = "idle"
        if force or state != self._state:
            self._status(state)

    def _status(self, state: str, detail: str = ""):
        if state in ("hearing", "transcribing", "loading") and not detail:
            detail = {"hearing": "Hearing you…", "transcribing": "Transcribing…",
                      "loading": "Loading…"}[state]
        self._state = state
        self.emit({"type": "status", "state": state, "detail": detail,
                   "listening": self.listening, "busy": self.busy})

    # ------------------------------------------------------------ Claude

    def _client_key(self):
        s = self.settings
        return (self.chat["id"], self.chat["cwd"], bool(s["mute"]), tuple(s["allow"]), s["model"])

    async def _ensure_client(self):
        async with self.client_lock:
            return await self._ensure_client_locked()

    async def _ensure_client_locked(self):
        key = self._client_key()
        if self.client and self.client_key == key:
            return self.client
        await self._close_client()
        from claude_agent_sdk import ClaudeSDKClient

        args = SimpleNamespace(cwd=self.chat["cwd"], model=self.settings["model"],
                               allow=list(self.settings["allow"]), tts_dir=str(va.DEFAULT_TTS_DIR),
                               mute_tts=bool(self.settings["mute"]))
        opts = va.build_options(args, self.state_file, stop_file=self.stop_file,
                                resume=self.chat.get("session_id"))
        opts.can_use_tool = self._wrap_permissions(opts.can_use_tool)
        client = ClaudeSDKClient(options=opts)
        try:
            await client.connect()
        except Exception as e:
            traceback.print_exc()
            self.emit({"type": "error", "text": f"Could not start Claude Code: {e}"})
            raise
        self.client, self.client_key = client, key
        return client

    def _wrap_permissions(self, inner):
        async def can_use_tool(name, tool_input, ctx):
            result = await inner(name, tool_input, ctx)
            if type(result).__name__ == "PermissionResultDeny":
                self._add_message({"role": "assistant", "kind": "refused", "text": name})
            return result
        return can_use_tool

    async def _close_client(self):
        if self.client:
            client, self.client = self.client, None
            try:
                await client.disconnect()
            except Exception:
                pass

    async def _interrupt(self):
        try:
            await self.client.interrupt()
        except Exception:
            pass

    async def _switch_chat(self, rec: dict):
        Path(self.stop_file).touch()
        if self.busy and self.client:
            await self._interrupt()
            for _ in range(50):              # let the interrupted turn finish (up to 5 s)
                if not self.busy:
                    break
                await asyncio.sleep(0.1)
        await self._close_client()
        self.chat = rec
        self.emit({"type": "chat", "chat": self.chat, "chats": self.list_chats()})
        try:
            await self._ensure_client()
        except Exception:
            pass

    async def _turn_worker(self):
        while True:
            text, via = await self.turns.get()
            while not self.turns.empty():          # merge anything said while Claude was busy
                more, _ = self.turns.get_nowait()
                text += " " + more
            await self._run_turn(text, via)

    async def _run_turn(self, text: str, via: str):
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

        if not self.chat["messages"]:
            self.chat["title"] = text[:60] + ("…" if len(text) > 60 else "")
        self._add_message({"role": "user", "text": text, "via": via})
        self.busy = True
        self._push_state(force=True)
        t0 = time.perf_counter()
        first_speak = None
        try:
            client = await self._ensure_client()
            await client.query(text)
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, ToolUseBlock):
                            if block.name == "mcp__kokoro-tts__speak":
                                first_speak = first_speak or time.perf_counter() - t0
                                self._add_message({"role": "assistant", "kind": "speech",
                                                   "text": block.input.get("text", "")})
                            elif not block.name.startswith("mcp__kokoro-tts__"):
                                self._add_message({"role": "assistant", "kind": "tool",
                                                   "text": _tool_label(block.name, block.input)})
                        elif isinstance(block, TextBlock) and block.text.strip():
                            self._add_message({"role": "assistant", "kind": "text",
                                               "text": block.text.strip()})
                elif isinstance(msg, ResultMessage):
                    if msg.session_id:
                        self.chat["session_id"] = msg.session_id
                    if msg.is_error and msg.subtype != "success":
                        self._add_message({"role": "assistant", "kind": "error",
                                           "text": f"Claude stopped: {msg.subtype}"})
        except Exception as e:
            traceback.print_exc()
            self._add_message({"role": "assistant", "kind": "error", "text": str(e)})
            await self._close_client()
        finally:
            self.busy = False
            self._save_chat()
            self.emit({"type": "turn_done", "took": round(time.perf_counter() - t0, 1),
                       "spoke_after": round(first_speak, 1) if first_speak else None,
                       "chats": self.list_chats()})
            self._push_state(force=True)

    # ------------------------------------------------------------ chats

    def _new_chat_record(self) -> dict:
        return {"id": uuid.uuid4().hex[:12], "title": "New chat", "cwd": self.settings["cwd"],
                "session_id": None, "created": _now(), "updated": _now(), "messages": []}

    def _add_message(self, m: dict):
        m = {**m, "t": _now()}
        self.chat["messages"].append(m)
        self.chat["updated"] = m["t"]
        self.emit({"type": "message", "chat_id": self.chat["id"], "message": m})
        self._save_chat()

    def _save_chat(self):
        if self.chat["messages"]:
            self._write_json(CHATS_DIR / f"{self.chat['id']}.json", self.chat)

    @staticmethod
    def _read_json(path: Path, default):
        try:
            return json.loads(Path(path).read_text())
        except (OSError, ValueError):
            return default

    @staticmethod
    def _write_json(path: Path, data):
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(path)


def _tool_label(name: str, inp: dict) -> str:
    def short(p):
        return Path(str(p)).name or str(p)

    if name == "Read":
        return f"Read {short(inp.get('file_path', ''))}"
    if name in ("Glob", "Grep"):
        return f"Searched for {inp.get('pattern', '')}"
    if name == "Bash":
        return f"Ran {str(inp.get('command', ''))[:60]}"
    if name in ("Edit", "Write"):
        return f"{'Edited' if name == 'Edit' else 'Wrote'} {short(inp.get('file_path', ''))}"
    if name == "WebSearch":
        return f"Searched the web for {inp.get('query', '')}"
    if name == "WebFetch":
        return f"Opened {inp.get('url', '')}"
    if name == "TodoWrite":
        return "Updated the task list"
    return name
