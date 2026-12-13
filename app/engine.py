"""Background engine for the Mac app: Claude Code session, microphone, speech-to-text, chat storage.

All work runs on one asyncio loop in a background thread. The UI talks to it through the public
methods (safe to call from any thread) and receives events through `emit(dict)`.
"""

import asyncio
import contextvars
import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy as np

import voice_agent as va
import aec
import echo_guard
import fuzzy
import fillers
import intents
import labels
import tools_catalog
import recordings
import turn_end
import vocab
import app_info
import prompts
from app_tools import build_app_server
from orchestrator import AgentHub
from workspace import DEFAULT_WORKSPACE, LEGACY_WORKSPACE
import schedules
import setup_wizard
import usage
import workspace
from voice import AppVoice, build_tts_server
import mcp_guard
import updater

import paths

DATA_DIR = paths.DATA_DIR   # "CVA Dev" (dev) or "CVA" (release, 4.10); VOICE_AGENT_DATA_DIR overrides
CHATS_DIR = DATA_DIR / "chats"
SETTINGS_FILE = DATA_DIR / "settings.json"
REC_DIR = DATA_DIR / "recordings"          # item 16: <chat_id>/<time>-<id>.flac
IMAGES_DIR = CHATS_DIR / "images"          # 9.5: <chat_id>/<id>.<ext>, images sent in that chat
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
MAX_IMAGES = 8                             # per message
MAX_IMAGE_BYTES = 5 * 1024 * 1024          # the API's limit per image (the UI downscales to 2000 px first)
VOCAB_FILE = DATA_DIR / "vocabulary.json"  # item 17's pairs: retired in 10.4 (moved to vocabulary.old.json)
CUSTOM_WORDS_FILE = DATA_DIR / "custom_words.json"   # 10.4: Custom Words
RUNNING_FILE = DATA_DIR / "running_chats.json"   # 5.4: chats that were working when the app quit
AGENTS_DIR = DATA_DIR / "agents"           # 4.3: one folder per helper agent (state, transcript, runner)

DEFAULT_SETTINGS = {
    # the folder the orchestrator runs in (item 13, R6): ~/Desktop/Orchestrator, or the round-1
    # ~/claude-orchestrator if only that exists. A saved "cwd" always wins (folders are never moved).
    "cwd": str(next((p for p in (DEFAULT_WORKSPACE, LEGACY_WORKSPACE) if p.is_dir()), Path.home())),
    "setup_completed": False,    # R6: the first-run wizard ran (app/setup_wizard.py, ui/wizard.js)
    "mute": False,          # don't play speech (Claude still "speaks", text shows in the chat)
    "silence": 1.0,         # seconds of silence that end a spoken turn
    "allow": [],            # extra tools beyond the safe read-only set, e.g. ["Edit", "Write", "Bash"]
    "model": None,
    "auto_listen": True,    # turn the mic on when the app opens
    "full_access": False,   # run the agent with every permission (no popups except questions)
    "prompt_timeout": 300,  # seconds a permission popup waits before it counts as "no"
    "record_voice": True,   # keep each spoken utterance as audio next to its transcript
    "keep_recordings_days": 0,   # 0 = keep forever, N = delete recordings older than N days
    "live_transcript": True,     # show your words while you speak
    "barge_in": False,           # talking over Claude stops it (off = half duplex)
    "aec_mode": "auto",          # 4.9: barge-in echo handling: auto / vpio (voice processing) / gate
    "smart_turn": True,          # wait ~3 s at a pause that sounds unfinished ("and", "um"...); 6.6: on by default
    "phone_enabled": False,      # item 15: serve the app to a phone browser (app/web_server.py)
    "phone_lan": False,          # kept in step with phone_network == "lan" (older settings / voice tool)
    "phone_network": "tailscale",  # 6.5: local (127.0.0.1) / tailscale (+ the Mac's 100.x address) / lan (0.0.0.0)
    "phone_https_url": None,     # 6.5: https://<mac>.<tailnet>.ts.net/ after "Set up secure address"
    "phone_port": 8765,
    "phone_token": None,         # auth token for the phone server (generated on first start)
    "max_agent_depth": 3,        # items 9/11: how deep the helper-agent tree may grow
    "max_agents": 6,             # items 9/11: helper agents active at once
    "source_dir": None,          # R2: the app's source code folder (None = detected at runtime)
    "mode": "voice",             # R8: "voice" (mic + spoken replies) or "typing" (no mic, written replies)
    "auto_approve_helpers": False,   # 4.1: spawn_agent skips the approval popup (still logged)
    "auto_resume_after_limit": False,  # 4.4: resume paused agents just after a usage-limit reset (off = ask)
    "usage_warmup": False,       # 4.5: a tiny hidden "hi" starts the 5-hour window at launch / after each reset
    "disabled_tools": [],        # 5.9: built-in tools turned off in Settings > Tools
    "disabled_mcp": [],          # 5.9: MCP servers turned off in Settings > Tools
    "max_running_chats": 3,      # 5.4: chats that keep a live Claude Code process at once
    "notch_widget": False,       # 10.6: show CVA in the notch (Macs with a notch; app/notch.py)
    "remove_fillers": True,      # 10.5: strip "um", "uh", "er", "ah", "hmm" from final transcripts (app/fillers.py)
    "vocab_fuzzy": True,         # 5.10: also correct near-misses of known terms (Handy-style fuzzy matching)
    "noise_reduction": True,     # 5.3: RNNoise on the mic before VAD/STT (app/denoise.py)
    "stt_model": "mlx-community/parakeet-tdt-0.6b-v2",   # 10.3: the speech recognition model (Settings > Models)
    "unload_models_min": 5,      # 5.2: free the STT/VAD/TTS models after this many idle minutes (0 = never)
    "screen_control": False,     # 6.8: the orchestrator may see and use the screen (app/screen.py)
    "migrations": [],            # 6.5/6.6: one-time settings migrations already applied
    "update_auto": True,         # 7.3: check GitHub for a new release at launch and once a day
    "update_skip": None,         # 7.3: "Skip this version": no banner for this version
    "context_prompt": "",        # 8.1: Settings > Context text for chats ("" = prompts.DEFAULT_CONTEXT)
    "helper_prompt": "",         # 8.1: the same for helper agents ("" = prompts.DEFAULT_HELPER)
    "usage_reserve": 80,         # 8.4: ask to pause agents at this % of the 5-hour limit (0 = off)
}

MAX_CHAT_RETRIES = 3     # 8.6
# Claude Code's login expired or is missing: restarting it can't help, and the raw error is long
AUTH_RE = re.compile(r"failed to authenticat|authentication_error|claude auth login|not logged in|please run /login"
                     r"|invalid api key|oauth token (?:has )?expired|login (?:has )?expired|login reached its time limit",
                     re.I)
AUTH_HELP = ("Claude Code isn't signed in on this Mac (the login expired). On the Mac, open Terminal and run "
             "`claude auth login`, then send your message again.")


def is_auth_error(text) -> bool:
    return bool(text) and bool(AUTH_RE.search(str(text)))


async def _disconnect_quietly(client):
    try:
        await asyncio.wait_for(client.disconnect(), 5)
    except BaseException:
        pass


def is_connector(server: dict) -> bool:
    """8.2: a claude.ai connector (scope "claudeai", or a "claude.ai ..." name)."""
    scope = str(server.get("scope") or "").lower().replace(".", "")
    return scope == "claudeai" or str(server.get("name") or "").lower().startswith("claude.ai")


DEV_UPDATE_NOTE = ("This is CVA Dev, which runs from the source folder: update it from source "
                   "(git pull, then ./setup.sh and ./build_app.sh). In-app updates are for the CVA release app.")

# 6.5/6.6: one-time changes to existing installs (each runs once, recorded in settings["migrations"])
MIGRATIONS = {
    # remote access was LAN (0.0.0.0, the whole Wi-Fi) or nothing; Tailscale-only is the new default
    "6.5-phone-network": lambda st: {"phone_network": "tailscale", "phone_lan": False},
    # people were cut off mid-sentence: smart end of turn on, once (it was off by default before)
    "6.6-smart-turn-on": lambda st: {"smart_turn": True},
}


def apply_migrations(saved: dict | None) -> dict:
    """Changes to write for the migrations this install hasn't had yet ({} for a new install: it gets
    the new defaults anyway, and every migration is marked done)."""
    if not isinstance(saved, dict):
        return {}
    done = list(saved.get("migrations") or [])
    changes = {}
    for name, fn in MIGRATIONS.items():
        if name not in done:
            changes.update(fn(saved))
            done.append(name)
    if changes or done != list(saved.get("migrations") or []):
        changes["migrations"] = done
    return changes

MODE_NOTES = {
    "typing": "[App note: the user switched to typing mode. From now on don't speak (the speak tool is "
              "off); reply in writing, markdown is fine.]",
    "voice": "[App note: the user switched back to voice mode. From now on answer out loud with the "
             "speak tool again, short and conversational, as the voice-mode rules say.]",
}


def _now() -> float:
    return time.time()


# 5.4: every chat keeps its own live Claude Code session. The per-chat state lives in a ChatSession;
# the Engine's attributes listed in SESSION_ATTRS are properties that resolve to the session of the
# current asyncio context (each session's turn worker, reader and SDK client run in a context where
# _CUR is that session, so the SDK's tool callbacks inherit it), else to the chat on screen.
_CUR: contextvars.ContextVar = contextvars.ContextVar("cva_chat_session", default=None)
SESSION_ATTRS = ("chat", "client", "client_key", "reader", "busy", "turn_mode", "turn_idle", "turn_t0",
                 "first_speak", "turn_start_idx", "interrupted", "after_turn", "_last_total_cost",
                 "_limit_turn", "last_query", "pending_note", "orch_paused", "prompts", "turns",
                 "client_lock", "remote")


class ChatSession:
    def __init__(self, chat: dict):
        self.chat = chat
        self.client = self.client_key = self.reader = None
        self.busy = False
        self.turn_mode = "user"
        self.turn_idle = asyncio.Event()
        self.turn_idle.set()
        self.turn_t0 = 0.0
        self.first_speak = None
        self.turn_start_idx = 0
        self.interrupted = False
        self.after_turn: list = []
        self._last_total_cost = 0.0
        self._limit_turn = None
        self.last_query = ("", "user")
        self.pending_note = None
        self.orch_paused = None
        self.prompts: dict = {}
        self.turns = asyncio.Queue()
        self.client_lock = asyncio.Lock()
        self.remote = {"enabled": False, "url": None, "error": None, "available": None}
        self.ctx = contextvars.copy_context()
        self.ctx.run(_CUR.set, self)
        self.worker = None           # its turn-worker task
        self.unread = 0              # new visible replies since the chat was last on screen
        self.activity = ""           # the one-line status under the chat's title
        self.failed = False          # the last turn ended with an error
        self.last_active = time.time()
        self.waiting_slot = False    # 5.4: waiting for a free "running chats" slot
        self.held: list = []         # helper updates waiting for the current turn to end
        self.crash_retries = 0       # 8.6: Claude Code stopped mid-turn: resumed this often in a row

    @property
    def id(self) -> str:
        return self.chat.get("id")

    def info(self) -> dict:
        return {"busy": bool(self.busy or self.waiting_slot), "unread": self.unread, "activity": self.activity,
                "prompts": len(self.prompts), "running": self.client is not None, "failed": self.failed,
                "waiting": self.waiting_slot}


class Engine:
    def __init__(self, emit):
        self.emit = emit
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CHATS_DIR.mkdir(parents=True, exist_ok=True)
        saved = self._read_json(SETTINGS_FILE, None)
        migrated = apply_migrations(saved)
        if migrated:   # 6.5/6.6: in memory (the file is never written at load); saved with the next change
            print(f"settings migrated: {', '.join(k for k in migrated if k != 'migrations')}", file=sys.stderr, flush=True)
        self.settings = {**DEFAULT_SETTINGS, **(saved if isinstance(saved, dict) else {}), **migrated}
        if not isinstance(saved, dict):
            self.settings["migrations"] = list(MIGRATIONS)     # a new install starts with the new defaults
        self.active = ChatSession(self._new_chat_record())   # 5.4: the chat on screen
        self.sessions: list[ChatSession] = [self.active]     # every chat with a live session
        if setup_wizard.setup_done_by_migration(saved):   # R6: pre-wizard install with a workspace
            self.settings["setup_completed"] = True          # in memory only; the file isn't written
        self.utterance_hook = None  # R6: wizard voice test takes the next transcript (not sent to Claude)
        if vocab.retire_vocabulary(VOCAB_FILE, CUSTOM_WORDS_FILE):
            print("custom words: the old vocabulary.json was moved to vocabulary.old.json (10.4)", flush=True)
        self.stt = None
        self.vocab = vocab.CustomWords(CUSTOM_WORDS_FILE, fuzzy=bool(self.settings.get("vocab_fuzzy", True)),
                                       on_change=self._apply_custom_words)
        self.vocab.load()
        self.ui_playing = False     # the UI is playing a recording (mic ignores it, like speech)
        self.utt_gen = 0            # utterance counter, so stale live transcripts are dropped
        self.final_gen = 0
        self._partial_audio = None
        self._partial_wake = threading.Event()

        tmp = tempfile.gettempdir()
        self.state_file = os.path.join(tmp, f"voice-agent-dev-speaking-{os.getpid()}")
        self.stop_file = os.path.join(tmp, f"voice-agent-dev-stop-{os.getpid()}")
        # 5.1: one shared TTS server (replay and Claude's speak tool), so one set of state/stop files
        self.voice_state_file = self.state_file
        self.voice_stop_file = self.stop_file
        # item 15: holds "host:port" of the phone audio sink while a phone is listening (TTS reads it)
        self.sink_file = os.path.join(tmp, f"voice-agent-dev-sink-{os.getpid()}")
        # 6.3: the TTS server sends a copy of what the speakers play here (echo-aware barge-in)
        self.ref_file = os.path.join(tmp, f"voice-agent-dev-ref-{os.getpid()}")
        self.echo_ref = echo_guard.EchoReference()
        self.ref_receiver = echo_guard.RefReceiver(self.echo_ref)
        try:
            aec.write_sink_file(self.ref_file, f"127.0.0.1:{self.ref_receiver.start()}")
        except OSError as e:
            print(f"echo reference unavailable: {e}", file=sys.stderr, flush=True)
        self.voice = AppVoice(self.state_file, self.stop_file, sink_file=self.sink_file,
                              mute=os.environ.get("VOICE_AGENT_TEST_MUTE") == "1", ref_file=self.ref_file)
        self.voice.on_text = self.echo_ref.add_text
        self.voice.on_restart = lambda reason: self.voice_notice("restarted", reason)   # 7.2
        self._voice_notice_at = {}

        self.loop = asyncio.new_event_loop()
        self.listening = False
        self.phone_mic = False               # 11.1a: hands-free voice chat from the phone (set_phone_mic)
        self._mac_mic_resume = False         # ... and whether the Mac mic was on (it comes back afterwards)
        self._phone_mic_lock = threading.RLock()
        self.models_ready = False
        self.stt = None
        self.listener = None
        self.aec_sink_port = None            # 4.9: the voice-processing engine's TTS sink (see aec.py)
        self._state = None
        self.transcribing = False
        self.turn_t0 = 0.0
        self.first_speak = None
        self.turn_start_idx = 0
        self.interrupted = False
        # R1: "user" (normal), "notify" (a helper result the user asked to hear about: answered out
        # loud, trigger hidden) or "background" (helper results/messages: hidden and silent)
        self.turn_mode = "user"
        self.after_turn: list = []          # actions deferred until the current reply finishes
        self.remote = {"enabled": False, "url": None, "error": None, "available": None}
        self._last_total_cost = 0.0
        self.prompts: dict[str, dict] = {}   # open popups: id -> {"data": ..., "future": ...}
        self.agents_dir = AGENTS_DIR
        self.hub = AgentHub(self)
        self.usage_window = usage.UsageWindow(DATA_DIR / "usage_window.json")   # 4.4/4.5
        # 7.3: updates from GitHub releases (app/updater.py)
        upd_cache = DATA_DIR / "update-cache" if paths.DATA_DIR_OVERRIDDEN else paths.CACHE_DIR / "updates"   # tests stay in their temp dir
        self.updater = updater.Updater(paths.APP_VERSION, DATA_DIR / "update_state.json", upd_cache,
                                       release=paths.RELEASE, bundle_path=paths.BUNDLE_PATH)
        self.update_job = {"phase": "idle", "progress": 0.0, "error": None, "version": None}
        self.quit_hook = None        # main.py: quit the app the normal way (chats saved, helpers keep running)
        self.schedules = schedules.Schedules(DATA_DIR / "schedules.json")       # 4.7
        self.orch_paused = None              # 4.4: {"reset", "text", "query", "mode"} after a limit stop
        self._limit_turn = None              # limit info seen in the current orchestrator turn
        self.last_query = ("", "user")       # the last message sent to the orchestrator, and its mode            # items 9/11: helper agents (own SDK sessions)
        self.direct_agent = None             # R4: while an agent view is open, speech goes to that agent
        self.pending_note = None             # R8: told to Claude with the next message (mode switches)
        self.phone = None                    # 4.1: web_server.PhoneServer (main.py), restarted on phone_* changes
        self._model_lock = threading.Lock()  # 5.2: idle unload / reload of the voice models
        self._stt_reload = None
        self._stt_test = None        # 10.3: Settings > Models > Test models
        self.model_stats = {"unloads": 0, "reloads": 0, "stt_reload_s": None}
        self.cli_info: dict = {"commands": [], "models": []}
        self.mcp_status: list = []           # 5.9: MCP servers of the chat on screen (get_mcp_status)   # 5.6: from Claude Code (get_server_info)

    def extra_app_tools(self):
        """Extra in-process tools for the orchestrator (mcp__app__spawn_agent etc.)."""
        return self.hub.root_tools()

    # ------------------------------------------------------------ 5.4: one live session per chat

    def _cur(self) -> ChatSession:
        cur = _CUR.get()
        if cur is not None:
            return cur
        act = self.__dict__.get("active")
        if act is None:              # an Engine made without __init__ (tests): give it a session
            act = ChatSession({"id": None, "messages": []})
            self.__dict__["active"] = act
            self.__dict__.setdefault("sessions", [act])
        return act

    def is_active(self) -> bool:
        """Is the code running for the chat on screen? (Background chats never speak or take the mic.)"""
        return self._cur() is self.active

    def session_of(self, chat_id) -> ChatSession | None:
        for x in self.sessions:
            if x.chat.get("id") == chat_id:
                return x
        return None

    async def _in(self, sess: ChatSession, coro):
        """Run coro in `sess`'s context (its SDK client, callbacks and tasks then belong to that chat)."""
        if _CUR.get() is sess:
            return await coro
        return await asyncio.get_running_loop().create_task(coro, context=sess.ctx)

    def _start_session(self, sess: ChatSession):
        """Start the session's turn worker (on the loop thread)."""
        if sess.worker is None or sess.worker.done():
            sess.worker = self.loop.create_task(self._turn_worker(), context=sess.ctx)

    def _get_session(self, chat_id) -> ChatSession | None:
        """The live session of a chat, creating it from the saved chat if needed (loop thread)."""
        sess = self.session_of(chat_id)
        if sess is None:
            rec = self._read_json(CHATS_DIR / f"{chat_id}.json", None)
            if not rec:
                return None
            sess = ChatSession(rec)
            self.sessions.append(sess)
        self._start_session(sess)
        return sess

    def chat_activity(self, sess: ChatSession | None = None):
        sess = sess or self._cur()
        self.emit({"type": "chat_activity", "chat_id": sess.id, **sess.info()})

    def _max_running(self) -> int:
        try:
            return max(int(self.settings.get("max_running_chats") or 0), 1)
        except (TypeError, ValueError):
            return 3

    async def _wait_for_slot(self, sess: ChatSession):
        """5.4: at most max_running_chats chats keep a Claude Code process. Idle background chats give
        theirs up first (their session resumes later); if every slot is busy, wait for one."""
        noted = False
        while True:
            live = [x for x in self.sessions if x.client is not None and x is not sess]
            if len(live) < self._max_running():
                break
            idle = sorted((x for x in live if not x.busy and not x.prompts and x is not self.active
                           and x.turns.empty()), key=lambda x: x.last_active)
            if idle:
                await self._in(idle[0], self._close_client())
                print(f"chats: closed idle session of '{idle[0].chat.get('title')}' (limit {self._max_running()})",
                      flush=True)
                continue
            if not noted:
                noted, sess.waiting_slot = True, True
                self.note(f"Waiting: {len(live)} other chats are working (limit {self._max_running()}, "
                          f"Settings > Running chats at once).")
                self.chat_activity(sess)
            await asyncio.sleep(1.0)
        if sess.waiting_slot:
            sess.waiting_slot = False
            self.chat_activity(sess)

    def _drop_session(self, sess: ChatSession):
        if sess in self.sessions and sess is not self.active:
            self.sessions.remove(sess)
        if sess.worker:
            sess.worker.cancel()
            sess.worker = None

    def chats_overview(self) -> list[dict]:
        """5.4: what every live chat is doing (for "what's happening in my other chats?")."""
        out = []
        for x in self.sessions:
            if not x.chat.get("messages"):
                continue
            last = next((m.get("text", "") for m in reversed(x.chat["messages"])
                         if m.get("role") in ("assistant", "app") and not m.get("hidden")
                         and m.get("kind") in ("speech", "text", "note", "error", "limit", None)), "")
            out.append({"id": x.id, "title": x.chat.get("title"), "active": x is self.active, **x.info(),
                        "last_reply": last[:200]})
        return out

    def stop_chat(self, chat_id: str) -> bool:
        """5.4: the Stop button of one chat: interrupts its current turn (its helpers keep running)."""
        sess = self.session_of(chat_id)
        if not sess:
            return False

        async def go():
            await self._in(sess, self._stop_turn())
        self._call(go())
        return True

    async def _stop_turn(self):
        if self.is_active():
            self.stop_speech()
        while not self.turns.empty():
            self.turns.get_nowait()
        for pid in list(self.prompts):
            self._resolve_prompt(pid, None)
        if self.busy and self.client:
            await self._interrupt()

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
            "phone_mic": self.phone_mic,
            "busy": self._shown_busy(),
            "prompts": [p["data"] for p in self.prompts.values()],
            "usage": self.chat.get("usage") or {},
            "remote": self.remote,
            "agents": self.hub.tree(),
            "usage_window": self.usage_window.public(),
            "schedules": self.schedules.public(),
            "orch_paused": self.orch_paused,
            "models": self.models_info(),
            "cli_info": self.cli_info,
            "tools": self.tools_overview(),
            "chat_model": {"model": self.chat_model(), "label": self.model_label(self.chat_model()),
                           "resolved": self.chat.get("last_model")},
            "update": self.update_status(),
        }

    def send_text(self, text: str, via: str = "text", audio: str | None = None, images: list | None = None):
        """9.5: `images` (typed messages): [{"data": base64 or a data: URL, "media_type": "image/png"}, ...],
        already downscaled by the UI. They are saved with the chat and sent as image blocks."""
        text = (text or "").strip()
        stored = self.store_images(self.chat["id"], images) if images else []
        if text or stored:
            if via in ("text", "voice", "agent"):
                self.wake_voice()          # 5.2: reload Kokoro while Claude thinks
            item = (text, via, audio, stored) if stored else (text, via, audio)
            self.loop.call_soon_threadsafe(self.turns.put_nowait, item)

    # ------------------------------------------------------------ 9.5: images in chat

    @staticmethod
    def store_images(chat_id: str, images: list) -> list:
        """Decode, check and save images under chats/images/<chat_id>/. Returns
        [{"file": "<chat_id>/<id>.<ext>", "media_type": ..., "w": ..., "h": ...}]; bad ones are skipped
        (logged)."""
        import base64
        import binascii

        out = []
        for img in list(images or [])[:MAX_IMAGES]:
            try:
                data = str(img.get("data") or "")
                mt = str(img.get("media_type") or "")
                if data.startswith("data:"):
                    head, _, data = data.partition(",")
                    mt = mt or head[5:].split(";")[0]
                if mt not in IMAGE_TYPES:
                    raise ValueError(f"unsupported image type {mt!r}")
                raw = base64.b64decode(data, validate=True)
                if not raw or len(raw) > MAX_IMAGE_BYTES:
                    raise ValueError(f"image is {len(raw)} bytes (max {MAX_IMAGE_BYTES})")
                real = _sniff_image(raw)        # the API refuses a media type that doesn't match the bytes
                if real is None:
                    raise ValueError("not a PNG, JPEG, GIF or WebP image")
                mt = real
                folder = IMAGES_DIR / str(chat_id)
                folder.mkdir(parents=True, exist_ok=True)
                name = f"{uuid.uuid4().hex[:12]}.{IMAGE_TYPES[mt]}"
                (folder / name).write_bytes(raw)
                rec = {"file": f"{chat_id}/{name}", "media_type": mt}
                for k in ("w", "h"):
                    if isinstance(img.get(k), (int, float)):
                        rec[k] = int(img[k])
                out.append(rec)
            except (ValueError, TypeError, AttributeError, binascii.Error, OSError) as e:
                print(f"image skipped: {e}", file=sys.stderr, flush=True)
        return out

    @staticmethod
    def image_path(rel: str) -> Path | None:
        """chats/images/<chat_id>/<file>, refusing anything that escapes the images folder."""
        try:
            p = (IMAGES_DIR / str(rel)).resolve()
            p.relative_to(IMAGES_DIR.resolve())
        except (ValueError, OSError):
            return None
        return p if p.is_file() else None

    def image_data_url(self, rel: str) -> str | None:
        """A stored chat image as a data: URL the page can show."""
        import base64

        p = self.image_path(rel)
        if p is None:
            return None
        mt = next((k for k, v in IMAGE_TYPES.items() if v == p.suffix.lstrip(".")), "image/png")
        return f"data:{mt};base64," + base64.b64encode(p.read_bytes()).decode()

    def _image_blocks(self, images: list) -> list:
        import base64

        blocks = []
        for im in images or []:
            p = self.image_path(im.get("file", ""))
            if p is not None:
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": im["media_type"],
                                                           "data": base64.b64encode(p.read_bytes()).decode()}})
        return blocks

    def send_background(self, text: str, notify: bool = False, chat_id: str | None = None):
        """R1: deliver a helper result / failure / message to the orchestrator without showing it in
        the chat. notify=False: a silent background turn (nothing rendered, speech refused).
        notify=True (the user asked to be told): the orchestrator answers out loud; the trigger
        message itself stays hidden. 5.4: chat_id routes it to that chat's session (it keeps running
        in the background; it only speaks if it is the chat on screen)."""
        via = "agent" if notify else "background"
        if not chat_id or (self.session_of(chat_id) is self._cur()):
            self.send_text(text, via=via)
            return
        text = (text or "").strip()

        def deliver():
            sess = self._get_session(chat_id)
            if sess is None:            # the chat was deleted: fall back to the chat on screen
                sess = self.active
            sess.turns.put_nowait((text, via, None))
        if text:
            self.loop.call_soon_threadsafe(deliver)

    def _shown_busy(self) -> bool:
        return self.busy and self.turn_mode != "background"

    def recording_data_url(self, rel: str) -> str | None:
        """A user's recorded utterance as a data: URL the page can play."""
        import base64

        try:
            path = recordings.path_for(REC_DIR, rel)
            data = path.read_bytes()
        except (ValueError, OSError):
            return None
        mime = "audio/flac" if path.suffix == ".flac" else "audio/wav"
        return f"data:{mime};base64," + base64.b64encode(data).decode()

    def set_ui_playing(self, on: bool):
        self.ui_playing = bool(on)
        self.echo_ref.untracked = self.ui_playing    # 6.3: a recording isn't in the echo reference

    def set_listening(self, on: bool, take_over: bool = False) -> bool:
        """The Mac mic. 11.1a: while the phone is in voice chat the Mac mic stays paused: a request to turn
        it on/off is remembered for when the phone stops (take_over=True: the Mac window's own mic button
        ends the phone's voice chat instead)."""
        if not self.models_ready:
            return False
        with self._phone_mic_lock:
            if self.phone_mic:
                if not (on and take_over):
                    self._mac_mic_resume = bool(on)
                    return False
                self.set_phone_mic(False, why="the Mac's mic button", resume=False)
        if on:
            self.listener.start()
        else:
            self.listener.stop()
        self.listening = on
        self._push_state()
        return self.listening

    def set_phone_mic(self, on: bool, why: str = "", resume: bool = True) -> bool:
        """11.1a: hands-free voice chat on the phone. On: the Mac mic pauses (remembered), and the phone's
        mic audio (phone_audio) goes through the same VAD / smart end of turn / speech recognition as the
        Mac mic. Off (the phone stopped, vanished, or the server stopped): the Mac mic comes back if it
        was on. Returns the new state."""
        with self._phone_mic_lock:
            on = bool(on)
            if on == self.phone_mic:
                return self.phone_mic
            if on:
                if not self.models_ready or self.listener is None:
                    return False
                self._mac_mic_resume = self.listening
                if self.listening:
                    self.listener.stop()
                    self.listening = False
                self.phone_mic = True
                self.listener.stop()        # drop any half-heard Mac turn (reset before the phone's audio)
                print(f"phone voice chat on{': ' + why if why else ''}; Mac mic "
                      f"{'paused' if self._mac_mic_resume else 'was off'}", file=sys.stderr, flush=True)
            else:
                self.phone_mic = False
                if self.listener is not None:
                    self.listener.stop()    # drop a half-heard phone turn
                back = resume and self._mac_mic_resume and not self.typing()
                self._mac_mic_resume = False
                print(f"phone voice chat off{': ' + why if why else ''}"
                      f"{'; Mac mic back on' if back else ''}", file=sys.stderr, flush=True)
                if back:
                    self.set_listening(True)
        self.emit({"type": "phone_mic", "on": self.phone_mic, "why": why})
        self._push_state(force=True)
        return self.phone_mic

    def phone_audio(self, audio: np.ndarray) -> bool:
        """11.1a: a chunk of the phone's mic (16 kHz mono float32) during its voice chat. False = the
        phone isn't in voice chat (any more): the page turns its mic off."""
        if not self.phone_mic:
            return False
        self.feed_remote_audio(audio)
        return True

    def feed_remote_audio(self, audio: np.ndarray):
        """Item 15: 16 kHz mono float32 from the phone's mic. Goes through the same VAD/STT path as
        the Mac mic, without opening the Mac mic (Listener._run processes queued frames as long as
        no reset is pending; it only checks .stream right after a reset)."""
        if not self.models_ready or self.listener is None:
            return
        lst = self.listener
        if lst.stream is not None:
            # the user is talking through the phone: close the Mac mic so the two streams never mix
            if self.phone_mic:
                lst.stop()
            else:
                self.set_listening(False)
        if lst._thread is None:
            lst._thread = threading.Thread(target=lst._run, daemon=True, name="vad")
            lst._thread.start()
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        if len(audio):
            lst.level = min(1.0, float(np.sqrt(np.mean(audio ** 2))) * 8)
            lst.frames.put(audio)

    def answer_prompt(self, prompt_id: str, answer):
        """Answer a popup from the UI. Permission: True/False. Question: {question_text: label}."""
        self.loop.call_soon_threadsafe(self._resolve_prompt, prompt_id, answer)

    def speaking(self) -> bool:
        return self.ui_playing or os.path.exists(self.state_file) or os.path.exists(self.voice_state_file)

    def stop_speech(self):
        if self.voice.running or os.path.exists(self.state_file):
            Path(self.stop_file).touch()

    def tts_muted(self) -> bool:
        """Claude's speak tool answers without sound (Speak replies off, or typing mode)."""
        return bool(self.settings.get("mute")) or self.typing()

    def replay(self, index: int):
        """Item 3: speak a message again, regenerated from its text (audio is never stored)."""
        try:
            m = self.chat["messages"][int(index)]
        except (IndexError, ValueError, TypeError):
            return False
        if m.get("role") != "assistant" or not m.get("text"):
            return False
        self._call(self._replay(m["text"]))
        return True

    async def _replay(self, text: str):
        try:
            self.stop_speech()
            await asyncio.sleep(0.05)
            await self.voice.speak(text, interrupt=True)
        except Exception as e:
            traceback.print_exc()
            self.emit({"type": "error", "text": f"Replay failed: {e}"})

    def stop(self):
        """Stop speech now and interrupt Claude's current turn."""
        self.stop_speech()
        if self.busy and self.client:
            asyncio.run_coroutine_threadsafe(self._interrupt(), self.loop)

    def new_chat(self):
        return self._switch_wait(self._new_chat_record())

    def open_chat(self, chat_id: str):
        live = self.session_of(chat_id)
        rec = live.chat if live else self._read_json(CHATS_DIR / f"{chat_id}.json", None)
        if rec:
            return self._switch_wait(rec)
        return self.chat

    async def _as_ui(self, coro):
        """Run coro outside any chat's context (e.g. a switch asked for by a tool in one chat)."""
        _CUR.set(None)                # this task's own context copy only
        return await coro

    def _switch_wait(self, rec: dict) -> dict:
        fut = self._call(self._as_ui(self._switch_chat(rec)))
        if self.loop.is_running() and threading.current_thread() is not getattr(self, "loop_thread", None):
            try:
                fut.result(timeout=10)
            except Exception:
                traceback.print_exc()
        return self.active.chat

    def chat_order(self) -> list[str]:
        return [c["id"] for c in self.list_chats()]

    def delete_chat(self, chat_id: str):
        path = CHATS_DIR / f"{chat_id}.json"
        if path.exists():
            path.unlink()
        import shutil

        rec = REC_DIR / chat_id
        if rec.is_dir() and rec.parent == REC_DIR:
            shutil.rmtree(rec, ignore_errors=True)
        imgs = IMAGES_DIR / chat_id          # 9.5
        if imgs.is_dir() and imgs.parent == IMAGES_DIR:
            shutil.rmtree(imgs, ignore_errors=True)
        sess = self.session_of(chat_id)
        if sess is self.active:
            self.new_chat()
        if sess is not None:           # 5.4: its live session and its helpers stop too
            async def close():
                await self._in(sess, self._stop_turn())
                await self._in(sess, self._close_client())
                await self.hub.stop_chat(chat_id)
                self._drop_session(sess)
            self._call(close())
        return self.list_chats()

    def update_settings(self, changes: dict) -> dict:
        changes = {k: v for k, v in changes.items() if k in DEFAULT_SETTINGS}
        if "phone_network" in changes:                 # 6.5: keep the old LAN flag in step
            if changes["phone_network"] not in ("local", "tailscale", "lan"):
                changes.pop("phone_network")
            else:
                changes["phone_lan"] = changes["phone_network"] == "lan"
        elif "phone_lan" in changes:
            cur = self.settings.get("phone_network", "tailscale")
            changes["phone_network"] = "lan" if changes["phone_lan"] else ("tailscale" if cur == "lan" else cur)
        new_cwd = changes.get("cwd")
        self.settings.update(changes)
        self._write_json(SETTINGS_FILE, self.settings)
        if "vocab_fuzzy" in changes:
            self.vocab.fuzzy = bool(changes["vocab_fuzzy"])
        if "notch_widget" in changes and getattr(self, "notch", None) is not None:
            self.notch.set_enabled(bool(changes["notch_widget"]))     # 10.6
        if "keep_recordings_days" in changes:
            threading.Thread(target=self._cleanup_recordings, daemon=True).start()
        if self.listener:
            if "barge_in" in changes:
                self.listener.barge_in = bool(changes["barge_in"])
            if "barge_in" in changes or "aec_mode" in changes:
                self.listener.set_aec_mode(self._aec_mode())   # 4.9: reopens the mic only if needed
            if "noise_reduction" in changes:
                self.listener.denoise = self._noise_reduction()
            if "smart_turn" in changes:
                self.listener.needed_silence = self._needed_silence if changes["smart_turn"] else None
        if "silence" in changes and self.listener:
            self.listener.silence_frames = int(float(changes["silence"]) / va.FRAME_S)
        if self.phone is not None and any(k.startswith("phone_") for k in changes):
            try:                       # 4.1: also when changed by voice (change_setting)
                self.phone.apply_settings()
            except Exception:
                traceback.print_exc()
        if new_cwd and new_cwd != self.chat["cwd"]:
            # Claude Code stores sessions per project folder, so a new folder means a new chat.
            self.new_chat()
        elif not self.busy:
            # rebuild with the new settings, same conversation (if busy, the next turn does it)
            self._call(self._ensure_client())
        return self.settings

    # ------------------------------------------------------------ R7: changing the workspace folder

    def workspace_choice(self, path) -> dict:
        """What changing the workspace to `path` involves: does the new folder lack CLAUDE.md or
        .claude/ (then the user picks copy / move / fresh / cancel), and is there a setup to carry?"""
        new = Path(str(path or "")).expanduser()
        old = Path(self.settings.get("cwd") or Path.home()).expanduser()
        try:
            same = new.resolve() == old.resolve()
        except OSError:
            same = False
        return {"path": str(new), "from": str(old), "same": same, "exists": new.exists(),
                "needs_choice": not same and workspace.needs_setup(new),
                "old_has_setup": workspace.has_setup(old), "busy": self.busy,
                "agents": sum(a.status in ("waiting_approval", "running", "idle") for a in self.hub.agents.values())}

    def change_workspace(self, path, mode: str | None = None) -> dict:
        """Switch the orchestrator to another folder. If the folder has no CLAUDE.md or .claude/ and no
        mode is given, returns needs_choice (the caller asks the user). Modes: copy / move / fresh /
        cancel. The orchestrator session restarts in the new folder (a new chat; helpers stop)."""
        if not str(path or "").strip() or not Path(str(path)).expanduser().is_absolute():
            return {"ok": False, "error": "Use a full folder path."}
        info = self.workspace_choice(path)
        if info["same"]:
            return {"ok": True, "unchanged": True, **info}
        if mode == "cancel":
            return {"ok": False, "cancelled": True, **info}
        res = {}
        if info["needs_choice"]:
            if mode not in workspace.CHOICES:
                return {"ok": False, **info}
            if mode in ("copy", "move") and not info["old_has_setup"]:
                mode = "fresh"           # nothing to carry over: start from the template instead
            try:
                res = workspace.change_workspace(info["from"], info["path"], mode)
            except Exception as e:
                return {"ok": False, "error": str(e), **info}
        elif not Path(info["path"]).is_dir():
            return {"ok": False, "error": "That folder doesn't exist.", **info}
        self.update_settings({"cwd": info["path"]})     # a new chat in the new folder
        self.emit({"type": "settings", "settings": self.settings})
        return {"ok": True, **info, **res, "needs_choice": False, "settings": self.settings}

    def list_chats(self) -> list[dict]:
        out = []
        for p in CHATS_DIR.glob("*.json"):
            rec = self._read_json(p, None)
            if rec and rec.get("messages"):
                live = self.session_of(rec["id"])
                if live is not None:              # 5.4: the live copy is newer than the file
                    rec = live.chat
                out.append({"id": rec["id"], "title": rec["title"], "updated": rec["updated"],
                            "cwd": rec["cwd"], **(live.info() if live else {})})
        return sorted(out, key=lambda r: r["updated"], reverse=True)

    def shutdown(self):
        try:
            if self.listener:
                self.listener.stop()
            self.stop_speech()
            try:     # 4.3: helpers keep running on their own; the next launch reattaches to them
                asyncio.run_coroutine_threadsafe(self.hub.detach_all(), self.loop).result(timeout=5)
            except Exception:
                pass
            self._save_running()            # 5.4: chats that were working resume at the next launch

            async def close_all():
                await asyncio.gather(*(self._in(x, self._close_client()) for x in list(self.sessions)),
                                     return_exceptions=True)
            asyncio.run_coroutine_threadsafe(close_all(), self.loop).result(timeout=8)
            asyncio.run_coroutine_threadsafe(self.voice.close(), self.loop).result(timeout=3)
        except Exception:
            pass
        for f in (self.state_file, self.stop_file, self.voice_state_file, self.voice_stop_file, self.sink_file,
                  getattr(self, "ref_file", None)):
            try:
                os.remove(f)
            except OSError:
                pass

    # ------------------------------------------------------------ 5.4: running chats survive a restart

    def _save_running(self):
        """Write the chats that are mid-turn (or have queued messages) so the next launch resumes them."""
        rows = []
        for x in self.sessions:
            if not x.chat.get("messages") or not (x.busy or not x.turns.empty() or x.held or x.waiting_slot):
                continue
            query, mode = x.last_query
            queued = [i for i in list(x.turns._queue) + list(x.held) if i and i[0]]
            if x.busy and mode == "background" and not queued:
                continue                    # a silent helper update: nothing the user waits for
            texts = ([query] if x.busy and query else []) + [i[0] for i in queued]
            if any(i[1] not in BACKGROUND_VIAS for i in queued):
                mode = "user"
            elif queued and any(i[1] == "agent" for i in queued):
                mode = "notify"
            x.chat["updated"] = _now()
            self._write_json(CHATS_DIR / f"{x.id}.json", x.chat)
            rows.append({"chat_id": x.id, "query": "\n\n".join(texts), "mode": mode, "active": x is self.active})
        self._write_json(RUNNING_FILE, {"saved": _now(), "chats": rows})

    async def _resume_running_chats(self):
        data = self._read_json(RUNNING_FILE, None)
        if not data:
            return
        try:
            RUNNING_FILE.unlink()
        except OSError:
            pass
        for row in (data.get("chats") or [])[:max(self._max_running(), 1) * 3]:
            sess = self._get_session(row.get("chat_id"))
            if sess is None:
                continue
            text = ("[App note: the app was restarted while you were working on this. Carry on where you "
                    f"left off] {row.get('query') or ''}").strip()
            await self._in(sess, self._resume_one(text, row.get("mode") or "user"))
        self.emit({"type": "chats", "chats": self.list_chats()})

    async def _resume_one(self, text: str, mode: str):
        self.note("Resumed after the app restarted.")
        self.turns.put_nowait((text, "background" if mode == "background" else "agent", None))

    # ------------------------------------------------------------ loop

    def _run_loop(self):
        self.loop_thread = threading.current_thread()
        asyncio.set_event_loop(self.loop)
        self.turns = asyncio.Queue()
        self.client_lock = asyncio.Lock()
        self.turn_idle = asyncio.Event()
        self.turn_idle.set()
        self._start_session(self.active)
        self.loop.create_task(self._watch_state())
        self.loop.run_in_executor(None, self._load_models)
        self.loop.run_in_executor(None, self._cleanup_recordings)
        self.loop.create_task(self._ensure_client(), context=self.active.ctx)   # warm up Claude + TTS
        self.loop.create_task(self._resume_running_chats())   # 5.4: chats that were working at the last quit
        self.loop.create_task(self._restore_agents())  # 4.3: reattach to helpers that kept running
        self.loop.create_task(self._usage_watch())     # 4.4: resume (or ask) after a usage-limit reset
        self.loop.create_task(self._idle_unload_watch())  # 5.2: free the voice models when idle
        self.loop.create_task(self._update_watch())    # 7.3: new releases on GitHub
        self.loop.run_forever()

    async def _restore_agents(self):
        try:
            await self.hub.restore()
        except Exception:
            traceback.print_exc()

    def _call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _cleanup_recordings(self):
        try:
            n = recordings.cleanup(REC_DIR, int(self.settings.get("keep_recordings_days") or 0))
            if n:
                print(f"deleted {n} old recording(s)", flush=True)
        except Exception:
            traceback.print_exc()

    def _load_models(self):
        try:
            self._status("loading", "Loading speech recognition…")
            self.stt = self._make_stt(self.stt_repo())
            self.listener = va.Listener(
                self._on_utterance,
                float(self.settings["silence"]),
                self.speaking,
                on_speech_start=self._on_speech_start,
                on_partial=self._on_partial,
                needed_silence=self._needed_silence if self.settings.get("smart_turn") else None,
                barge_in=bool(self.settings.get("barge_in")),
                on_barge_in=self._on_barge_in,
                aec_mode=self._aec_mode(),
                on_aec_sink=self._on_aec_sink,
                denoise=self._noise_reduction(),
                echo_ref=self.echo_ref,
                confirm_barge=self._confirm_barge,
            )
            threading.Thread(target=self._partial_worker, daemon=True, name="partials").start()
            self.models_ready = True
            self.emit({"type": "models_ready"})
            if self.settings.get("auto_listen") and self.settings.get("setup_completed") and not self.typing():
                self.set_listening(True)   # R6: never while the setup wizard hasn't been completed
            self._push_state(force=True)
        except Exception as e:
            traceback.print_exc()
            self.emit({"type": "error", "text": f"Speech recognition failed to load: {e}"})

    def reload_models(self, tts: bool = False):
        """R6: after the setup wizard downloaded a model. Loads speech recognition if it isn't loaded;
        tts=True also restarts the TTS servers (app voice, and Claude's when idle) to pick up Kokoro."""
        if not self.models_ready and not getattr(self, "_reloading", False):
            self._reloading = True

            def run():
                try:
                    self._load_models()
                finally:
                    self._reloading = False
            self.loop.run_in_executor(None, run)
        if tts:
            async def restart():
                await self.voice.close()
                if not self.busy and self.client:
                    async with self.client_lock:
                        await self._close_client()
                    await self._ensure_client()
            self._call(restart())

    # ------------------------------------------------------------ live transcription, turn end, barge-in

    def _on_speech_start(self):
        self.utt_gen += 1
        if self.stt is not None and not self.stt.loaded:
            self._reload_stt_async()      # 5.2: the audio keeps buffering meanwhile (nothing is lost)
        self.wake_voice()

    # ------------------------------------------------------------ 10.3: speech recognition models

    def stt_repo(self) -> str:
        import stt_models
        repo = str(self.settings.get("stt_model") or stt_models.DEFAULT_REPO)
        return repo if stt_models.family_of(repo) else stt_models.DEFAULT_REPO

    def _make_stt(self, repo: str, load: bool = True):
        try:
            stt = va.Transcriber(repo=repo, load=load)
        except TypeError:          # test fakes take no arguments
            return va.Transcriber()
        self._apply_custom_words(stt)
        return stt

    def _apply_custom_words(self, stt=None):
        """10.4: Whisper models get the custom words as their prompt (Parakeet ignores it)."""
        stt = stt or getattr(self, "stt", None)
        fn = getattr(stt, "set_custom_words", None)
        v = getattr(self, "vocab", None)
        if fn and v is not None:
            fn(v._words if hasattr(v, "_words") else [])

    # 10.4: Custom Words (Settings > Audio, the phone, and Claude's app tools)
    def custom_words(self) -> list[str]:
        return self.vocab.words()

    def add_custom_word(self, word) -> dict:
        try:
            added = self.vocab.add(word)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "added": added, "words": self.vocab.words()}

    def remove_custom_word(self, word) -> dict:
        removed = self.vocab.remove(word)
        return {"ok": True, "removed": removed, "words": self.vocab.words()}

    def _models_downloads(self):
        if getattr(self, "_stt_dl", None) is None:
            import stt_models
            self._stt_dl = stt_models.Downloads(on_change=lambda: self.emit({"type": "stt_models"}))
        return self._stt_dl

    def stt_models_overview(self) -> dict:
        import stt_models
        active = self.stt_repo()
        inst = stt_models.installed()
        have = {m["repo"] for m in inst}
        for m in inst:
            m["active"] = m["repo"] == active
        st = self.stt
        return {"active": active, "loaded": bool(st and st.loaded), "installed": inst,
                "recommended": [{**m, "installed": m["repo"] in have, "active": m["repo"] == active}
                                for m in stt_models.CATALOG],
                "downloads": self._models_downloads().states(), "disk": sum(m["size"] for m in inst),
                "switching": bool(getattr(self, "_stt_switching", False)),
                "test": getattr(self, "_stt_test", None)}

    def use_stt_model(self, repo: str) -> dict:
        """Switch speech recognition to an installed model: the old one is unloaded first (one in RAM)."""
        import stt_models
        repo = str(repo or "")
        if not stt_models.family_of(repo):
            return {"ok": False, "error": "CVA can't run that model."}
        if repo not in {m["repo"] for m in stt_models.installed()}:
            return {"ok": False, "error": "Download it first."}
        if getattr(self, "_stt_switching", False):
            return {"ok": False, "error": "Already switching models."}
        self.settings["stt_model"] = repo
        self._write_json(SETTINGS_FILE, self.settings)
        if self.stt is None or getattr(self.stt, "repo", repo) == repo:
            return {"ok": True, "repo": repo}
        self._stt_switching = True

        def run():
            old = self.stt
            try:
                if old is not None and old.loaded:
                    old.unload()
                new = self._make_stt(repo, load=False)
                self.stt = new
                new.load()
                print(f"models: speech recognition is now {repo}", flush=True)
            except Exception as e:
                traceback.print_exc()
                self.emit({"type": "error", "text": f"Couldn't load {repo}: {e}"})
            finally:
                self._stt_switching = False
                self.emit({"type": "stt_models"})
                self._push_state(force=True)
        threading.Thread(target=run, daemon=True, name="stt-switch").start()
        return {"ok": True, "repo": repo, "switching": True}

    def delete_stt_model(self, repo: str) -> dict:
        import stt_models
        try:
            return {"ok": True, **stt_models.delete(str(repo), self.stt_repo())}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def search_stt_models(self, query: str) -> dict:
        import stt_models
        try:
            have = {m["repo"] for m in stt_models.installed()}
            res = stt_models.search(str(query or ""))
            for m in res:
                m["installed"] = m["repo"] in have
            return {"ok": True, "results": res}
        except Exception as e:
            return {"ok": False, "error": setup_wizard.friendly_error(e) if "urlopen" in str(e) or "timed out" in str(e)
                    else f"Search failed: {e}"}

    def download_stt_model(self, repo: str) -> dict:
        try:
            return {"ok": True, **self._models_downloads().start(str(repo))}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def cancel_stt_download(self, repo: str) -> dict:
        return {"ok": self._models_downloads().cancel(str(repo))}

    def test_stt_models(self) -> dict:
        """Run every installed model over the user's recent recordings (or the test audio) in the background.
        The active model is unloaded meanwhile (it reloads on the next utterance), so one is in RAM at a time."""
        import stt_models
        if (self._stt_test or {}).get("running"):
            return {"ok": False, "error": "A test is already running."}
        repos = [m["repo"] for m in stt_models.installed()]
        if not repos:
            return {"ok": False, "error": "No speech models are installed."}
        self._stt_test = {"running": True, "status": "Reading recordings…", "result": None}
        self.emit({"type": "stt_models"})

        def progress(msg):
            self._stt_test["status"] = msg
            self.emit({"type": "stt_models"})

        def make(repo):
            return va.Transcriber(repo=repo)

        def run():
            try:
                fallback = Path(__file__).resolve().parent / "test_audio"   # a few bundled FLAC clips
                ss = stt_models.samples(REC_DIR, DATA_DIR / "chats", fallback)
                if not ss["items"]:
                    self._stt_test = {"running": False, "status": "No recordings or test audio to test with.", "result": None}
                    return
                st = self.stt
                if st is not None and st.loaded and not self.transcribing:
                    st.unload()
                def post(t):
                    t = self.vocab.apply(t)
                    return fillers.strip_fillers(t) if self.settings.get("remove_fillers", True) else t
                res = stt_models.run_test(repos, ss, make, progress, post=post)
                self._stt_test = {"running": False, "status": "Done.", "result": res}
            except Exception as e:
                traceback.print_exc()
                self._stt_test = {"running": False, "status": f"The test failed: {e}", "result": None}
            finally:
                self.emit({"type": "stt_models"})
        threading.Thread(target=run, daemon=True, name="stt-test").start()
        return {"ok": True}

    # ------------------------------------------------------------ 5.2: unload the voice models when idle

    def _unload_after_s(self) -> float:
        try:
            return max(float(self.settings.get("unload_models_min") or 0), 0.0) * 60
        except (TypeError, ValueError):
            return 0.0

    def stt_ready(self, wait: bool = True, timeout: float = 120) -> bool:
        """Is speech recognition loaded? wait=True reloads it now (blocking) if it was unloaded."""
        st = self.stt
        if st is None:
            return False
        if st.loaded:
            return True
        if not wait:
            self._reload_stt_async()
            return False
        done = self._reload_stt_async()
        done.wait(timeout)
        return st.loaded

    def _reload_stt_async(self) -> threading.Event:
        with self._model_lock:
            if self._stt_reload is None:
                ev = threading.Event()
                self._stt_reload = ev

                def run():
                    t = time.perf_counter()
                    try:
                        self.stt.load()
                        secs = time.perf_counter() - t
                        self.model_stats["stt_reload_s"] = round(secs, 2)
                        self.model_stats["reloads"] += 1
                        print(f"models: speech recognition reloaded in {secs:.2f}s", flush=True)
                    except Exception:
                        traceback.print_exc()
                    finally:
                        with self._model_lock:
                            self._stt_reload = None
                        ev.set()
                        self._push_state(force=True)
                threading.Thread(target=run, daemon=True, name="stt-reload").start()
            return self._stt_reload

    def wake_voice(self):
        """Start the shared TTS server again (after an idle unload) unless speech is off."""
        if self.tts_muted() or self.voice.running:
            return
        try:
            self._call(self._warm_voice())
        except Exception:
            pass

    def models_info(self) -> dict:
        st = self.stt
        return {"stt_loaded": bool(st and st.loaded), "tts_running": self.voice.running,
                "vad_loaded": bool(self.listener and self.listener.vad is not None),
                "unload_after_min": self.settings.get("unload_models_min"), **self.model_stats}

    def unload_idle_models(self, force: bool = False) -> list[str]:
        """Free whatever has been idle longer than the setting (force: everything idle right now)."""
        after = self._unload_after_s()
        if not force and after <= 0:
            return []
        now = time.monotonic()
        out = []
        lst = self.listener
        busy_audio = bool(lst and lst.hearing) or self.transcribing
        st = self.stt
        if st is not None and st.loaded and not busy_audio and self._stt_reload is None and \
                (force or now - st.last_used >= after):
            st.unload()
            out.append("speech recognition")
        if lst is not None and lst.vad is not None and lst.stream is None and not busy_audio and \
                (force or now - lst.last_frame >= after):
            if lst.unload_vad():
                out.append("voice detection")
        if self.voice.running and not self.speaking() and (force or now - self.voice.last_used >= after):
            try:
                self._call(self.voice.close()).result(timeout=5)
                out.append("text to speech")
            except Exception:
                traceback.print_exc()
        if out:
            import gc
            gc.collect()
            va.clear_mlx_cache()
            self.model_stats["unloads"] += 1
            print(f"models: unloaded {', '.join(out)} (idle)", flush=True)
        return out

    # ------------------------------------------------------------ 7.3: updates from GitHub releases

    def _update_target(self):
        """The bundle an update replaces: this CVA.app (CVA_UPDATE_TARGET in tests). None in CVA Dev."""
        if os.environ.get("CVA_UPDATE_TARGET"):
            return Path(os.environ["CVA_UPDATE_TARGET"])
        return paths.BUNDLE_PATH if self.updater.release else None

    def update_status(self) -> dict:
        st = self.updater.status(self.settings.get("update_skip"))
        st.update(auto=bool(self.settings.get("update_auto", True)), job=dict(self.update_job),
                  can_install=self._update_target() is not None,
                  dev_note=None if self._update_target() is not None else DEV_UPDATE_NOTE)
        return st

    def _emit_update(self):
        self.emit({"type": "update", "update": self.update_status()})

    def update_check(self) -> dict:
        """Check GitHub now (blocking, a few seconds at most): the Settings button and the voice tool."""
        self.updater.check()
        self._emit_update()
        return self.update_status()

    def update_skip(self, version: str | None) -> dict:
        self.update_settings({"update_skip": version or None})
        self._emit_update()
        return self.update_status()

    def update_start(self) -> dict:
        """Download, verify and install the latest release, then quit (the helper reopens CVA)."""
        if self._update_target() is None:
            return {"ok": False, "error": DEV_UPDATE_NOTE}
        st = self.updater.status()
        if not st["available"]:
            return {"ok": False, "error": f"CVA {self.updater.current} is up to date." if st["latest"]
                    else "No release was found; check for updates first."}
        if self.update_job.get("phase") in ("downloading", "verifying", "unpacking", "checking", "installing"):
            return {"ok": True, "already": True}
        self.update_job = {"phase": "downloading", "progress": 0.0, "error": None, "version": st["latest"]}
        self._emit_update()
        threading.Thread(target=self._update_worker, name="cva-update", daemon=True).start()
        return {"ok": True}

    def _update_worker(self):
        """9.1: every step is logged; a failure shows the step and the full error in the bar and writes a
        traceback to CVA.log. Logging never raises (a closed stderr once failed an update with Errno 32)."""
        log = self.updater.log

        def progress(phase, frac, done, total):
            if phase != self.update_job.get("phase"):
                log(f"step: {phase}")
            self.update_job.update(phase=phase, step=phase, progress=round(float(frac), 3), done=done, total=total)
            self._emit_update()
        version = self.update_job.get("version")
        log(f"start: {self.updater.current} -> {version}")
        self.update_job["step"] = "downloading"
        try:
            archive = self.updater.download(progress)
            app = self.updater.stage(archive, progress)
            self.update_job.update(phase="installing", step="installing", progress=1.0)
            self._emit_update()
            self.updater.install(app, self._update_target(), os.getpid(),
                                 open_after=os.environ.get("CVA_UPDATE_NO_OPEN") != "1",
                                 backups=os.environ.get("CVA_UPDATE_BACKUPS"), log=os.environ.get("CVA_UPDATE_LOG"))
            log(f"installing {version}, quitting")
        except Exception as e:
            step = self.update_job.get("step") or self.update_job.get("phase") or "?"
            log(f"failed while {step}: {type(e).__name__}: {e}\n{traceback.format_exc()}".rstrip())
            msg = str(e) if isinstance(e, updater.UpdateError) else f"{type(e).__name__}: {e}"
            self.update_job.update(phase="error", step=step, error=msg)
            self._emit_update()
            return
        if self.quit_hook:
            time.sleep(0.5)      # let the UI show "Restarting…"
            self.quit_hook()

    async def _update_watch(self):
        """At launch (after a short delay) and then once a day, when "Check for updates automatically" is on.
        Release app only (CVA Dev checks only when asked); tests opt in with CVA_UPDATE_API."""
        if not (self.updater.release or os.environ.get("CVA_UPDATE_API")):
            return
        if os.environ.get("VOICE_AGENT_TEST_MUTE") == "1" and not os.environ.get("CVA_UPDATE_API"):
            return
        every = float(os.environ.get("CVA_UPDATE_EVERY_S") or updater.CHECK_EVERY)
        await asyncio.sleep(float(os.environ.get("CVA_UPDATE_FIRST_S") or 20))
        first = True
        while True:
            if self.settings.get("update_auto", True) and (first or self.updater.due(every)):
                try:
                    await asyncio.get_running_loop().run_in_executor(None, self.update_check)
                except Exception:
                    traceback.print_exc()
                first = False
            await asyncio.sleep(min(1800.0, max(1.0, every / 4)))

    async def _idle_unload_watch(self):
        every = float(os.environ.get("CVA_IDLE_CHECK_S") or 15)
        while True:
            await asyncio.sleep(every)
            if self._unload_after_s() > 0 and self.models_ready:
                try:
                    await asyncio.get_running_loop().run_in_executor(None, self.unload_idle_models)
                except Exception:
                    traceback.print_exc()

    def _on_partial(self, audio: np.ndarray):
        """Item 5: called by the VAD thread with the utterance so far; transcribed on another thread
        (only the newest audio is kept, so it never falls behind)."""
        if self.settings.get("live_transcript", True):
            self._partial_audio = (self.utt_gen, audio)
            self._partial_wake.set()

    def _partial_worker(self):
        while True:
            self._partial_wake.wait()
            self._partial_wake.clear()
            item, self._partial_audio = self._partial_audio, None
            if not item or item[0] <= self.final_gen:
                continue
            gen, audio = item
            if not self.stt_ready(wait=False):
                continue                  # 5.2: reloading; the final transcript waits for it
            try:
                text = self.vocab.apply(self.stt.transcribe(audio))
            except Exception:
                continue
            if text and gen > self.final_gen:
                self.emit({"type": "partial", "gen": gen, "text": text})

    def _needed_silence(self, audio: np.ndarray) -> float:
        """Item 20: at a pause, transcribe what was said; if it sounds unfinished, wait longer."""
        if not self.stt_ready(wait=True):
            return 0.0
        text = self.vocab.apply(self.stt.transcribe(audio))
        if text:
            self.emit({"type": "partial", "gen": self.utt_gen, "text": text})
        policy = turn_end.TurnEndPolicy(float(self.settings["silence"]), smart=True)
        return policy.needed_silence(text)

    def _noise_reduction(self) -> bool:
        """5.3: noise reduction on (setting) and the RNNoise library available."""
        if not self.settings.get("noise_reduction", True):
            return False
        import denoise
        if not denoise.available():
            print(f"noise reduction unavailable: {denoise.error()}", file=sys.stderr, flush=True)
            return False
        return True

    def _aec_mode(self) -> str:
        """4.9: the resolved echo handling for the Listener ("off" while barge-in is off)."""
        mode = aec.resolve_mode(self.settings.get("aec_mode", "auto"), bool(self.settings.get("barge_in")))
        print(f"barge-in echo cancellation: {mode}", file=sys.stderr, flush=True)
        return mode

    def _on_aec_sink(self, port):
        """4.9: the voice-processing engine's playback sink opened (port) or closed (None). Point the
        TTS at it unless a phone is listening (aec.sink_target decides; PhoneServer shares it)."""
        self.aec_sink_port = port
        if self.phone is not None:
            self.phone._update_sink_file()
        else:
            aec.write_sink_file(self.sink_file, aec.sink_target(None, port))

    def _confirm_barge(self, audio, t0: float, t1: float, delay: float) -> bool:
        """6.3: quick transcript of a barge-in candidate, compared with what CVA was playing at that
        moment. Echo (no real words, or the words CVA was saying) -> False. Speech recognition not
        loaded -> trust the echo gate."""
        stt = self.stt
        if stt is None or not stt.loaded:
            return True
        user, heard, _spoken = echo_guard.confirm_with_reference(stt.transcribe, audio, t0, t1, self.echo_ref, delay)
        print(f"barge-in check: {len(heard.split())} word(s) heard -> {'the user' if user else 'echo, ignored'}",
              file=sys.stderr, flush=True)
        return user

    def _on_barge_in(self):
        """Item 7: the user talked over Claude: stop speaking at once and interrupt the turn."""
        self.stop_speech()
        if self.busy and self.client:
            self._call(self._interrupt())
        self.emit({"type": "barge_in"})

    def _on_utterance(self, audio: np.ndarray):
        self.final_gen = self.utt_gen
        self.transcribing = True
        self._push_state()
        try:
            self.stt_ready(wait=True)      # 5.2: the first utterance after an unload waits for the reload
            text = self.vocab.apply(self.stt.transcribe(audio, release=True))   # item 17: fix known mis-hearings
            if self.settings.get("remove_fillers", True):
                text = fillers.strip_fillers(text)      # 10.5 (smart end of turn saw the raw text)
        finally:
            self.transcribing = False
        hook = self.utterance_hook
        if hook is not None:        # R6: the setup wizard's voice test
            hook(text)
            self._push_state(force=True)
            return text
        rel = None
        if text and self.settings.get("record_voice", True):
            try:
                rel = recordings.save_utterance(REC_DIR / self.chat["id"], audio, root=REC_DIR)
            except Exception:
                traceback.print_exc()
        target = self.direct_agent
        if text and target and not self.prompts and target in self.hub.agents:
            # R4: the agent view is open: the user is talking to that agent, not the orchestrator
            threading.Thread(target=self.hub.message_from_user, args=(target, text), daemon=True).start()
            self._push_state(force=True)
        elif text:
            self.send_text(text, via="voice", audio=rel)
        else:
            self._push_state(force=True)
        return text

    def voice_clip(self, audio: np.ndarray) -> str:
        """A voice message recorded on the phone (16 kHz mono float32): transcribed here and sent like
        speech (custom words, filler removal, recordings). Returns the text ("" = nothing heard)."""
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        if not self.models_ready or self.stt is None:
            self.emit({"type": "error", "text": "Speech recognition isn't loaded on the Mac yet. Try again in a moment."})
            return ""
        if len(audio) < 1600 or float(np.max(np.abs(audio))) < 1e-3:
            return ""
        return self._on_utterance(audio) or ""

    async def _watch_state(self):
        """Push speaking / listening state and the mic level to the UI ~12 times a second."""
        while True:
            self._push_state()
            if (self.listening or self.phone_mic) and self.listener:
                self.emit({"type": "level", "value": round(self.listener.level, 3)})
            await asyncio.sleep(0.08)

    def _push_state(self, force=False):
        if not self.is_active():          # 5.4: a background chat only updates its sidebar row
            if force:
                self.chat_activity()
            return
        if self.speaking():
            state = "speaking"
        elif self._shown_busy():
            state = "thinking"
        elif not self.models_ready:
            state = "loading"
        elif self.transcribing:
            state = "transcribing"
        elif (self.listening or self.phone_mic) and self.listener and self.listener.hearing:
            state = "hearing"
        elif self.listening or self.phone_mic:
            state = "listening"
        else:
            state = "idle"
        if force or state != self._state:
            self._status(state)

    def _status(self, state: str, detail: str = ""):
        if state in ("hearing", "transcribing", "loading") and not detail:
            detail = {"hearing": "Hearing you…", "transcribing": "Transcribing…",
                      "loading": "Loading…"}[state]
        if state == "listening" and self.phone_mic and not detail:
            detail = "Listening on the phone"          # 11.1a: the Mac mic is paused meanwhile
        self._state = state
        self.emit({"type": "status", "state": state, "detail": detail,
                   "listening": self.listening, "phone_mic": self.phone_mic, "busy": self._shown_busy()})

    # ------------------------------------------------------------ Claude

    def _client_key(self):
        s = self.settings
        return (self.chat["id"], self.chat["cwd"], bool(s["mute"]), tuple(s["allow"]),
                bool(s.get("full_access")), tuple(sorted(s.get("disabled_tools") or [])),
                self.typing())   # (typing stays last: tests read client_key[-1])   # 5.6: the model is switched live (set_model)

    def typing(self) -> bool:
        """R8: typing mode: no mic, no speech, written replies."""
        return self.settings.get("mode") == "typing"

    def set_mode(self, mode: str) -> dict:
        """R8: switch between voice and typing mode (saved in the settings). The session is rebuilt with
        that mode's prompt (same conversation), and Claude gets a short note with the next message."""
        mode = "typing" if str(mode).strip().lower().startswith("typ") else "voice"
        if mode != self.settings.get("mode"):
            for sess in self.sessions:        # 5.4: every live chat hears about it with its next message
                sess.pending_note = MODE_NOTES[mode]
        self.update_settings({"mode": mode})
        if mode == "typing":
            self.stop_speech()
            if self.phone_mic:                 # 11.1a: typing mode ends the phone's voice chat too
                self.set_phone_mic(False, why="typing mode", resume=False)
            if self.listening:
                self.set_listening(False)
        elif self.settings.get("auto_listen") and self.settings.get("setup_completed") and \
                self.models_ready and not self.listening:
            self.set_listening(True)
        self.emit({"type": "settings", "settings": self.settings})
        self._push_state(force=True)
        return self.settings

    async def _ensure_client(self):
        sess = self._cur()

        async def go():               # 5.4: in the chat's own context, so its callbacks know their chat
            async with sess.client_lock:
                return await self._ensure_client_locked()
        return await self._in(sess, go())

    async def _ensure_client_locked(self):
        key = self._client_key()
        if self.client and self.client_key == key:
            return self.client
        await self._close_client()
        await self._wait_for_slot(self._cur())     # 5.4: the running-chats limit
        from claude_agent_sdk import ClaudeSDKClient

        args = SimpleNamespace(cwd=self.chat["cwd"], model=self.chat_model_id(),
                               allow=list(self.settings["allow"]), tts_dir=str(va.DEFAULT_TTS_DIR),
                               mute_tts=bool(self.settings["mute"]) or self.typing())
        opts = va.build_options(args, self.state_file, stop_file=self.stop_file,
                                resume=self.chat.get("session_id"), sink_file=self.sink_file)
        app_server, app_tool_names = build_app_server(self)
        # 5.1: kokoro-tts is served in-process and forwards to the one shared TTS server (engine.voice)
        opts.mcp_servers = {**opts.mcp_servers, "kokoro-tts": build_tts_server(self), "app": app_server}
        # 5.9: the user's own MCP servers too (this kokoro-tts overrides a user-level one of the same
        # name), and an explicit built-in tool set: Claude Code's default set no longer has Grep, Glob
        # or WebFetch, so the tools Claude has match Settings > Tools
        opts.strict_mcp_config = False
        opts.tools = tools_catalog.enabled(self.settings.get("disabled_tools"))
        APP_TOOLS.clear()
        APP_TOOLS.update(app_tool_names)
        # 8.1: the user's Settings > Context text (or the short default) plus a few templated lines;
        # tools, the vocabulary and screen control describe themselves in their tool descriptions
        opts.system_prompt = {"type": "preset", "preset": "claude_code",
                              "append": prompts.main_append(self, self.typing(),
                                                            bool(self.settings.get("screen_control")))}
        opts.can_use_tool = self._can_use_tool
        opts.allowed_tools = []   # every decision goes through _can_use_tool (popups, full access)
        client = ClaudeSDKClient(options=opts)
        try:
            await client.connect()
        except Exception as e:
            traceback.print_exc()
            self.emit({"type": "error", "text": AUTH_HELP if is_auth_error(e) else f"Could not start Claude Code: {e}"})
            raise
        self.client, self.client_key = client, key
        for name in ("kokoro-tts", "app"):   # 7.2: an in-process server that stops is restarted, not lost
            mcp_guard.guard_bridge(client, name, on_restart=lambda n, cause: self.voice_notice("server", cause, n))
        if not self.tts_muted() and not self.voice.running:   # load Kokoro before the first reply
            asyncio.get_running_loop().create_task(self._warm_voice())
        self.reader = asyncio.get_running_loop().create_task(self._read(client))
        asyncio.get_running_loop().create_task(self._remote_availability())
        asyncio.get_running_loop().create_task(self._apply_mcp(client))
        return client

    # ------------------------------------------------------------ 5.9: Settings > Tools

    async def _apply_mcp(self, client):
        """Turn off the MCP servers the user disabled, then read every server's status and tools.
        9.1: claude.ai connectors are never loaded in CVA (8.2), so they are skipped (an old "disabled"
        entry for one used to log "Server not found" on every new session), and failures are one line."""
        failed = []
        for name in self.settings.get("disabled_mcp") or []:
            if is_connector({"name": name}):
                continue
            try:
                await asyncio.wait_for(client.toggle_mcp_server(name, False), 10)
            except Exception as e:
                failed.append(f"{name} ({e})")
        if failed:
            print(f"mcp: could not turn off {len(failed)} server(s): {'; '.join(failed)[:300]}", flush=True)
        await self.refresh_mcp(client)

    async def refresh_mcp(self, client=None, poll: bool = True):
        """5.9: the MCP servers' status for Settings > Tools. 6.7: servers that are still connecting
        ("pending": claude.ai connectors and slow stdio servers take a few seconds) are asked about again
        a few times, so the Tools tab doesn't keep showing a status from the first second."""
        client = client or self.active.client
        if client is None:
            return
        try:
            await asyncio.sleep(MCP_FIRST_DELAY)
            st = await asyncio.wait_for(client.get_mcp_status(), 15)
        except Exception as e:
            print(f"mcp status unavailable: {e}", flush=True)
            return
        self._store_mcp(st)
        if not poll:
            return
        for wait in MCP_PENDING_RETRY:
            if not any(x.get("status") == "pending" for x in self.mcp_status):
                return
            await asyncio.sleep(wait)
            if client is not self.active.client:
                return
            try:
                st = await asyncio.wait_for(client.get_mcp_status(), 15)
            except Exception:
                return
            self._store_mcp(st)

    def _store_mcp(self, st):
        servers = []
        for x in (st or {}).get("mcpServers") or []:
            name = x.get("name")
            if is_connector(x):        # 8.2: claude.ai connectors are off in CVA (shouldn't load at all)
                continue
            tools = [t.get("name") if isinstance(t, dict) else str(t) for t in x.get("tools") or []]
            servers.append({"name": name, "status": x.get("status"), "scope": x.get("scope"),
                            "kind": (x.get("config") or {}).get("type") or x.get("source"),
                            "tools": tools[:60], "error": x.get("error")})
        if not any(x["name"] == "app" for x in servers):
            servers.append({"name": "app", "status": "connected", "scope": "app", "kind": "sdk",
                            "tools": sorted(APP_TOOLS)})
        for x in servers:
            if x["name"] in ("kokoro-tts", "app") and x.get("kind") == "sdk":
                x["builtin"] = True
                if not x["tools"]:
                    x["tools"] = ["speak", "stop", "list_voices"] if x["name"] == "kokoro-tts" else sorted(APP_TOOLS)
        self.mcp_status = servers
        self.emit({"type": "tools", "tools": self.tools_overview()})

    def tools_overview(self) -> dict:
        off = set(self.settings.get("disabled_mcp") or [])
        mcp = []
        for x in self.mcp_status:
            label = {"kokoro-tts": "Voice (kokoro-tts)", "app": "CVA app tools"}.get(x["name"], x["name"])
            status = "off" if x["name"] in off else (x.get("status") or "unknown")
            mcp.append({**x, "label": label, "enabled": x["name"] not in off, "status": status,
                        "tool_labels": [labels.describe(f"mcp__{x['name']}__{t}", {})["label"] if x["name"] != "app"
                                        else labels.describe(f"mcp__app__{t}", {})["label"] for t in x["tools"]]})
        return {"builtin": tools_catalog.overview(self.settings, va.SAFE_TOOLS), "mcp": mcp,
                "connectors_note": "claude.ai connectors are off in CVA",
                "full_access": bool(self.settings.get("full_access"))}

    def set_tool_enabled(self, name: str, on: bool) -> dict:
        """Turn a built-in tool or an MCP server on/off (Settings > Tools, or by voice)."""
        name = str(name or "").strip()
        if name in tools_catalog.all_names():
            off = [t for t in self.settings.get("disabled_tools") or [] if t != name]
            if not on:
                off.append(name)
            self.update_settings({"disabled_tools": off})      # sessions rebuild with the new tool set
        else:
            off = [t for t in self.settings.get("disabled_mcp") or [] if t != name]
            if not on:
                off.append(name)
            self.update_settings({"disabled_mcp": off})

            async def toggle():
                for sess in list(self.sessions):
                    if sess.client is not None:
                        try:
                            await asyncio.wait_for(sess.client.toggle_mcp_server(name, bool(on)), 15)
                        except Exception as e:
                            print(f"mcp toggle {name}: {e}", flush=True)
                await self.refresh_mcp()
            self._call(toggle())
        tv = self.tools_overview()
        self.emit({"type": "tools", "tools": tv})
        return tv

    def audio_devices(self) -> dict:
        """5.8: the input/output the app uses (it follows the macOS defaults)."""
        out = {"input": None, "output": None, "echo": getattr(self.listener, "aec_active", None) if self.listener else None,
               "noise_reduction": bool(self.listener and getattr(self.listener, "denoise", False))}
        try:
            from coreaudio import default_input_id, default_output_id, device_name
            out["input"] = device_name(default_input_id())
            out["output"] = device_name(default_output_id())
        except Exception as e:
            out["error"] = str(e)
        return out

    def set_tool_permission(self, name: str, allowed: bool) -> dict:
        allow = set(self.settings.get("allow") or [])
        (allow.add if allowed else allow.discard)(name)
        self.update_settings({"allow": sorted(allow)})
        return self.tools_overview()

    def _tool_off(self, name: str) -> bool:
        if tools_catalog.is_disabled(name, self.settings.get("disabled_tools")):
            return True
        if name.startswith("mcp__"):
            server = name.split("__")[1] if name.count("__") >= 2 else ""
            return server in (self.settings.get("disabled_mcp") or [])
        return False

    async def _warm_voice(self):
        try:
            await self.voice.warm()
        except Exception as e:
            print(f"tts warm-up failed: {e}", file=sys.stderr, flush=True)

    async def _can_use_tool(self, name, tool_input, ctx):
        """Called by Claude Code for every tool call its rules would ask about (main agent and its
        subagents). Full access allows everything; otherwise tools outside the allow list get a
        popup the user answers by click or voice. AskUserQuestion always becomes a popup."""
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if self._tool_off(name):        # 5.9: turned off in Settings > Tools
            return PermissionResultDeny(message=f"{name} is turned off in the app's Settings > Tools. Tell the "
                                        "user, and don't retry it.")
        if self.typing() and not getattr(ctx, "agent_id", None) and name.startswith("mcp__kokoro-tts__"):
            return PermissionResultDeny(message="Typing mode: speech is off. Reply in writing instead.")
        if self.turn_mode == "background" and not getattr(ctx, "agent_id", None) and (
                name.startswith("mcp__kokoro-tts__") or name == "AskUserQuestion"):
            return PermissionResultDeny(message="This is a background update from a helper agent. Stay "
                                        "silent: don't speak or ask the user anything now. Report it "
                                        "only when the user asks.")
        if name == "AskUserQuestion":
            questions = tool_input.get("questions") or []
            answers = await self._open_prompt({"kind": "question", "questions": questions})
            if not answers:
                return PermissionResultDeny(message="The user dismissed the question without answering.")
            return PermissionResultAllow(updated_input={**tool_input, "answers": answers})
        if self.settings.get("full_access"):
            return PermissionResultAllow()
        allowed = va.SAFE_TOOLS | set(self.settings.get("allow") or []) | APP_TOOLS
        if name in allowed:
            return PermissionResultAllow()
        ok = await self._open_prompt({"kind": "permission", "tool": name,
                                      "label": _tool_label(name, tool_input),
                                      "detail": _tool_detail(name, tool_input),
                                      "agent": getattr(ctx, "agent_id", None)})
        if ok is True:
            return PermissionResultAllow()
        self._add_message({"role": "assistant", "kind": "refused", "text": labels.describe(name, tool_input)["label"],
                           "tool": name})
        why = "The user said no." if ok is False else (
            f"The user did not approve. They said: {ok!r}" if isinstance(ok, str) else
            "Nobody answered the permission popup in time.")
        return PermissionResultDeny(message=f"{why} Don't retry {name} unless they ask.")

    async def _open_prompt(self, data: dict, chat_id: str | None = None):
        """A popup the user answers by click or voice. kinds: permission (Allow/Deny), question
        (AskUserQuestion options), confirm (4.3: title + detail + custom yes/no labels). data may carry
        its own "id" and a "timeout" in seconds (default: the prompt_timeout setting).
        5.4: it belongs to a chat (chat_id, else the current context's chat). A background chat's popup
        waits on that chat (a badge in the sidebar) and shows when the chat is opened."""
        sess = (self.session_of(chat_id) if chat_id else None) or self._cur()
        pid = data.get("id") or uuid.uuid4().hex[:8]
        data = {**data, "id": pid, "chat_id": sess.id}
        fut = asyncio.get_running_loop().create_future()
        sess.prompts[pid] = {"data": data, "future": fut, "answers": {}}
        self.emit({"type": "prompt", "prompt": data, "chat_id": sess.id})
        prev_activity = sess.activity
        sess.activity = "Waiting for your answer"
        self.chat_activity(sess)
        timeout = float(data.get("timeout") or self.settings.get("prompt_timeout") or 300)
        if sess is not self.active:
            timeout = max(timeout, 6 * 3600)      # nobody is looking at it: wait for the user
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            sess.prompts.pop(pid, None)
            if sess.activity == "Waiting for your answer":
                sess.activity = prev_activity
            self.emit({"type": "prompt_done", "id": pid, "chat_id": sess.id})
            self.chat_activity(sess)

    def _resolve_prompt(self, pid: str, answer):
        for sess in [self._cur()] + self.sessions:
            p = sess.prompts.get(pid)
            if p and not p["future"].done():
                p["future"].set_result(answer)
                return

    def _answer_prompt_by_voice(self, text: str) -> bool:
        """If a popup is open, treat what the user said as its answer. Returns True if consumed."""
        if not self.prompts:
            return False
        pid, p = next(iter(self.prompts.items()))
        data = p["data"]
        if data["kind"] == "permission":
            yn = intents.parse_yes_no(text)
            self._resolve_prompt(pid, yn if yn is not None else text)
            return True
        if data["kind"] == "confirm":
            yn = intents.parse_confirm(text, data.get("yes"), data.get("no"))
            self._resolve_prompt(pid, yn if yn is not None else text)
            return True
        questions = data.get("questions") or []
        pending = [q for q in questions if q.get("question") not in p["answers"]]
        if not pending:
            return False
        q = pending[0]
        labels = [o.get("label", "") for o in q.get("options") or []]
        idx = intents.parse_option(text, labels)
        p["answers"][q.get("question")] = labels[idx] if idx is not None else text
        if len(pending) == 1:
            self._resolve_prompt(pid, dict(p["answers"]))
        else:
            self.emit({"type": "prompt_progress", "id": pid, "answers": p["answers"]})
        return True

    async def _close_client(self):
        self._last_total_cost = 0.0
        if self.remote.get("enabled"):
            self.remote = {**self.remote, "enabled": False, "url": None}
            self.emit({"type": "remote", "remote": self.remote})
        if self.reader:
            self.reader.cancel()
            self.reader = None
        if self.client:
            client, self.client = self.client, None
            try:
                await client.disconnect()
            except Exception:
                pass
        if self.busy:
            self._end_turn()

    async def _interrupt(self):
        self.interrupted = True   # the ResultMessage of an interrupted turn is not an error to show
        try:
            await self.client.interrupt()
        except Exception:
            pass

    async def _switch_chat(self, rec: dict):
        """5.4: show another chat. The previous chat keeps its live session and helpers and carries on
        in the background (silently: only the chat on screen speaks or gets the mic)."""
        old = self.active
        if old.chat.get("id") == rec.get("id") and old.chat is rec:
            return
        self.stop_speech()                   # whatever the old chat was saying
        sess = self.session_of(rec.get("id"))
        if sess is None:
            sess = ChatSession(rec)
            self.sessions.append(sess)
        old.last_active = sess.last_active = time.time()
        self.active = sess
        sess.unread = 0
        self._start_session(sess)
        # a fresh chat that was never used has nothing to keep running
        if not old.chat.get("messages") and not old.busy and old is not sess:
            await self._in(old, self._close_client())
            self._drop_session(old)
        self.emit({"type": "chat", "chat": sess.chat, "chats": self.list_chats(),
                   "prompts": [p["data"] for p in sess.prompts.values()], "busy": sess.busy,
                   "orch_paused": sess.orch_paused, "usage": sess.chat.get("usage") or {}})
        self.chat_activity(old)
        self.chat_activity(sess)
        self._push_state(force=True)
        self.hub._emit()

        async def warm():
            try:
                await self._in(sess, self._ensure_client())
            except Exception:
                pass
        if sess.client is None and not sess.busy:
            self.loop.create_task(warm(), context=sess.ctx)

    async def _turn_worker(self):
        while True:
            first = await self.turns.get()
            text, via, audio = first[:3]
            audios = [audio] if audio else []
            if self.prompts and via == "voice":     # a popup is open: this is its answer
                self._add_message({"role": "user", "text": text, "via": via, "answer": True,
                                   "audio": audios})
                if self._answer_prompt_by_voice(text):
                    continue
            if via in BACKGROUND_VIAS and self.busy:   # agent reports wait, never interrupt
                self.loop.create_task(self._requeue_when_idle(text, via, audio))
                continue
            items = [first]
            while not self.turns.empty():          # merge anything that arrived at the same moment
                items.append(self.turns.get_nowait())
            user = [i for i in items if i[1] not in BACKGROUND_VIAS]
            bg = [i for i in items if i[1] in BACKGROUND_VIAS]
            audios = [a for i in user for a in ([i[2]] if i[2] else [])]
            images = [im for i in user for im in (i[3] if len(i) > 3 else [])]     # 9.5
            if len(user) == 1 and not bg and not images:
                slash = self._slash(user[0][0])
                if slash and await self._run_slash(slash[0], slash[1], user[0][1]):
                    continue
            if user:
                # the user is talking: background updates ride along as hidden context
                context = "\n".join(i[0] for i in bg)
                await self._run_turn(" ".join(i[0] for i in user if i[0]), user[-1][1], audios, context=context,
                                     images=images)
            else:
                mode = "notify" if any(i[1] == "agent" for i in bg) else "background"
                await self._run_turn("\n".join(i[0] for i in bg), "agent", [], mode=mode)

    async def _requeue_when_idle(self, text, via, audio):
        held = self._cur().held
        item = (text, via, audio)
        held.append(item)
        try:
            await self.turn_idle.wait()
            await asyncio.sleep(0.3)
        finally:
            if item in held:
                held.remove(item)
        self.turns.put_nowait(item)

    async def _run_turn(self, text: str, via: str, audios: list | None = None, context: str = "",
                        mode: str = "user", images: list | None = None):
        """Send a user message. Doesn't wait for the reply: the reader handles everything that comes
        back, and the ResultMessage ends the turn. A message sent while Claude is still working
        interrupts the current turn first, then Claude continues with the new input (same session,
        so the earlier context is kept)."""
        hidden = mode != "user"
        if not hidden and not any(m.get("role") == "user" and not m.get("hidden")
                                  for m in self.chat["messages"]):
            self.chat["title"] = (text[:60] + ("…" if len(text) > 60 else "")) if text else "Image"
        if context:   # R1: background updates that arrived with this message (stored, never shown)
            self._add_message({"role": "user", "text": context, "via": "agent", "hidden": True,
                               "background": True})
        self._add_message({"role": "user", "text": text, "via": via, "audio": audios or [],
                           **({"images": images} if images else {}),
                           **({"hidden": True, "background": mode == "background"} if hidden else {})})
        query = text
        self.last_query = (text, mode)
        slash = self._slash(text) if not hidden and not images else None
        if slash and slash[0] in ("cost",):           # 5.6: /usage is Claude Code's name for /cost
            slash = ("usage", slash[1])
            query = "/usage" + (f" {slash[1]}" if slash[1] else "")
        if self.pending_note and not hidden and not slash:     # R8: the mode just changed
            query, self.pending_note = f"{self.pending_note}\n\n{query}", None
        if context and not slash:
            query = (f"[Background updates from helper agents since your last reply. Don't mention them "
                     f"unless the user asks about them:\n{context}]\n\n{text}")
        if slash:
            self._cur().activity = {"compact": "Compacting…", "clear": "Clearing the context…"}.get(slash[0], f"/{slash[0]}")
        try:
            client = await self._ensure_client()
            for pid in list(self.prompts) if not hidden else []:   # a new message dismisses popups
                self._resolve_prompt(pid, None)
            if self.busy:
                self.stop_speech()          # stop any speech from the old turn
                await self._interrupt()
                try:
                    await asyncio.wait_for(self.turn_idle.wait(), 5)
                except asyncio.TimeoutError:
                    self._end_turn()
            self._begin_turn(mode)
            if images:                 # 9.5: image blocks first, then the text, in one user message
                blocks = self._image_blocks(images) + ([{"type": "text", "text": query}] if query.strip() else [])

                async def one_message():
                    yield {"type": "user", "message": {"role": "user", "content": blocks}, "parent_tool_use_id": None}
                await client.query(one_message())
            else:
                await client.query(query)
        except Exception as e:
            traceback.print_exc()
            self._add_message({"role": "assistant", "kind": "error", "text": str(e)})
            await self._close_client()
            self._end_turn()

    def _begin_turn(self, mode: str = "user"):
        sess = self._cur()
        sess.failed = False
        if mode != "background":
            sess.activity = "Thinking…"
        self.turn_mode = mode
        self.turn_start_idx = len(self.chat["messages"])
        self.busy = True
        self.turn_idle.clear()
        self.turn_t0 = time.perf_counter()
        self.first_speak = None
        self._push_state(force=True)

    def _end_turn(self):
        took = time.perf_counter() - self.turn_t0 if self.turn_t0 else 0
        mode, self.turn_mode = self.turn_mode, "user"
        self.busy = False
        self.turn_idle.set()
        self._save_chat()
        if self.after_turn:
            fns, self.after_turn = self.after_turn, []
            self._call(self._run_deferred(fns))
        sess = self._cur()
        if sess.activity in ("Thinking…", "Waiting for your answer", ""):
            last = next((m for m in reversed(sess.chat["messages"]) if m.get("role") in ("assistant", "app")
                         and not m.get("hidden") and not m.get("dup") and m.get("kind") != "tool"), None)
            sess.activity = ((last or {}).get("text") or "").strip().replace("\n", " ")[:90]
        self.emit({"type": "turn_done", "took": round(took, 1), "mode": mode, "chat_id": sess.id,
                   "spoke_after": round(self.first_speak, 1) if self.first_speak else None,
                   "chats": self.list_chats()})
        if sess is not self.active and mode != "background" and sess.chat.get("messages"):
            # 5.4: a small toast when a background chat finishes or fails
            self.emit({"type": "toast", "chat_id": sess.id, "title": sess.chat.get("title") or "Chat",
                       "failed": sess.failed,
                       "text": ("Failed: " if sess.failed else "Finished: ") + (sess.activity or "")[:100]})
        self._push_state(force=True)
        self.chat_activity(sess)

    def _auth_error(self):
        """One clear message (on the Mac and the phone) when Claude Code's login expired; the CLI often
        reports it twice (an error result, then the process exit), so a repeat within 30 s is dropped."""
        print("Claude Code login expired or missing: asked the user to run `claude auth login`",
              file=sys.stderr, flush=True)
        last = self.chat["messages"][-1] if self.chat.get("messages") else {}
        if last.get("text") == AUTH_HELP and time.time() - float(last.get("t") or 0) < 30:
            return
        self._add_message({"role": "assistant", "kind": "error", "text": AUTH_HELP})

    async def _read(self, client):
        """The one long-lived reader: every message goes to the UI the moment it arrives, whether
        or not a user turn is in progress."""
        try:
            async for msg in client.receive_messages():
                try:
                    self._handle(msg)
                except Exception:
                    traceback.print_exc()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            traceback.print_exc()
            if client is self.client:
                self.client = None
                self.reader = None
                sess, was_busy = self._cur(), self.busy
                if was_busy:
                    self._end_turn()
                asyncio.get_running_loop().create_task(_disconnect_quietly(client))
                # 8.6: a turn that died (e.g. a message over the SDK's buffer) is resumed in the same session
                # (the next turn reconnects with --resume), up to MAX_CHAT_RETRIES times in a row
                if is_auth_error(e):          # an expired login: retrying only repeats the failure
                    sess.failed = True
                    self._auth_error()
                elif was_busy and sess.crash_retries < MAX_CHAT_RETRIES:
                    sess.crash_retries += 1
                    n = sess.crash_retries
                    self.note(f"Claude Code stopped ({str(e)[:160]}). Restarting it and carrying on "
                              f"(retry {n} of {MAX_CHAT_RETRIES}).", kind="error")
                    query, mode = self.last_query
                    text = (f"[App note: your Claude Code process stopped unexpectedly and was restarted (retry {n} "
                            f"of {MAX_CHAT_RETRIES}). Carry on where you left off] {query or ''}").strip()
                    self.turns.put_nowait((text, "background" if mode == "background" else "agent", None))
                else:
                    self._add_message({"role": "assistant", "kind": "error", "text": f"Claude Code stopped: {e}"})

    def _handle(self, msg):
        from claude_agent_sdk import AssistantMessage, RateLimitEvent, ResultMessage, TextBlock, ToolUseBlock

        if isinstance(msg, RateLimitEvent):    # 4.4/4.5: the 5-hour window and limit stops
            i = msg.rate_limit_info
            self.on_rate_limit({"status": i.status, "resets_at": i.resets_at, "rate_limit_type": i.rate_limit_type,
                                "utilization": i.utilization}, "orchestrator")
            return
        from claude_agent_sdk import SystemMessage
        if isinstance(msg, SystemMessage):
            d = msg.data or {}
            if msg.subtype == "compact_boundary":     # 5.6: tell the user when the context was compacted
                meta = d.get("compact_metadata") or {}
                pre, post = meta.get("pre_tokens"), meta.get("post_tokens")
                size = f": {_k(pre)} → {_k(post)} tokens" if pre and post else ""
                how = "automatically (the context was nearly full)" if meta.get("trigger") == "auto" else ""
                self.note(f"Conversation compacted {how}{size}.".replace("compacted :", "compacted:")
                          .replace("  ", " "), kind="compact")
            elif msg.subtype == "status" and d.get("status") == "compacting":
                self._cur().activity = "Compacting…"
                self.chat_activity()
            elif msg.subtype == "init" and d.get("slash_commands") and not self.cli_info.get("commands"):
                self.cli_info["commands"] = [{"name": n, "description": "", "hint": "", "builtin": False}
                                             for n in d["slash_commands"] if not str(n).startswith("__")]
                self.emit({"type": "cli_info", **self.cli_info})
            return
        if isinstance(msg, ResultMessage):
            if not msg.is_error:
                self._cur().crash_retries = 0     # 8.6
            if msg.session_id:
                if self.last_query[0].strip().lower().startswith("/clear") and \
                        self.chat.get("session_id") and msg.session_id != self.chat.get("session_id"):
                    self.note("Context cleared: Claude starts fresh from here (the messages above stay "
                              "for reference only).", kind="compact")
                self.chat["session_id"] = msg.session_id
            interrupted, self.interrupted = self.interrupted, False
            limit, self._limit_turn = self._limit_turn, None
            if not limit and msg.is_error and usage.is_limit_text(msg.result or ""):
                limit = self._limit_info(msg.result or "")
            if limit:
                self._orchestrator_paused(limit)
            elif interrupted and self.busy and self.turn_mode != "background":   # 5.7: a small notice
                self._add_message({"role": "app", "kind": "interrupted", "text": "Interrupted"})
            elif msg.is_error and is_auth_error(msg.result) and not interrupted:
                self._cur().failed = True
                self._auth_error()
            elif msg.is_error and msg.subtype != "success" and not interrupted:
                self._cur().failed = True
                self._add_message({"role": "assistant", "kind": "error",
                                   "text": f"Claude stopped: {msg.subtype}"})
            if not limit and self.usage_window.on_activity():
                self.emit({"type": "usage_window", "window": self.usage_window.public()})
            self._on_result(msg)
            self._end_turn()
            return
        if isinstance(msg, AssistantMessage) and not getattr(msg, "parent_tool_use_id", None):
            text = " ".join(b.text for b in msg.content if isinstance(b, TextBlock))
            if getattr(msg, "error", None) == "rate_limit" or (
                    getattr(msg, "model", "") == "<synthetic>" and usage.is_limit_text(text)):
                self._limit_turn = self._limit_info(text)     # 4.4: shown as a note, not as a reply
                return
        if isinstance(msg, AssistantMessage) and getattr(msg, "model", None) and msg.model != "<synthetic>" \
                and not getattr(msg, "parent_tool_use_id", None) and self.chat.get("last_model") != msg.model:
            self.chat["last_model"] = msg.model     # 5.6: what "Default" resolved to
            self.emit({"type": "chat_model", "chat_id": self.chat.get("id"), "model": self.chat_model(),
                       "label": self.model_label(self.chat_model()), "resolved": msg.model})
        if not self.busy and isinstance(msg, AssistantMessage):
            self._begin_turn()          # Claude started on its own, e.g. a background task finished
        from claude_agent_sdk import UserMessage
        if isinstance(msg, UserMessage) and not getattr(msg, "parent_tool_use_id", None):
            self._tool_results(msg)     # 5.7: output / errors of the tool lines shown in the chat
            return
        if not isinstance(msg, AssistantMessage) or getattr(msg, "parent_tool_use_id", None):
            return                      # system frames, and subagents' inner messages
        for block in msg.content:
            if isinstance(block, ToolUseBlock):
                if block.name == "mcp__kokoro-tts__speak":
                    if self.first_speak is None and self.turn_t0:
                        self.first_speak = time.perf_counter() - self.turn_t0
                    self._add_message({"role": "assistant", "kind": "speech",
                                       "text": block.input.get("text", "")})
                elif not block.name.startswith("mcp__kokoro-tts__"):
                    info = labels.describe(block.name, block.input)   # 5.7: friendly label, icon, group
                    self._add_message({"role": "assistant", "kind": "tool", "text": info["label"],
                                       "tool": block.name, "tool_id": block.id, "icon": info["icon"],
                                       "group": info["group"], "input": labels.compact_json(block.input)})
            elif isinstance(block, TextBlock) and block.text.strip():
                self._add_message({"role": "assistant", "kind": "text", "text": block.text.strip()})

    def _tool_results(self, msg):
        """5.7: attach each tool result (output, error, refusal) to its tool line."""
        from claude_agent_sdk import ToolResultBlock
        content = msg.content if isinstance(msg.content, list) else []
        msgs = self.chat["messages"]
        for block in content:
            if not isinstance(block, ToolResultBlock):
                continue
            for i in range(len(msgs) - 1, max(-1, len(msgs) - 200), -1):
                m = msgs[i]
                if m.get("kind") == "tool" and m.get("tool_id") == block.tool_use_id:
                    out = labels.result_text(block.content)
                    m["output"] = out
                    m["error"] = bool(block.is_error)
                    if block.is_error and labels.is_refusal(out):
                        m["refused"] = True
                    m["done"] = True
                    self.emit({"type": "message_update", "chat_id": self.chat["id"], "index": i, "message": m})
                    break

    # ------------------------------------------------------------ 4.4: usage limits

    def _limit_info(self, text: str) -> dict:
        lim = self.usage_window.state.get("limit") or {}
        reset = lim.get("reset") if lim.get("t") and time.time() - lim["t"] < 120 else None
        reset = reset or usage.parse_reset(text) or self.usage_window.state.get("reset")
        return {"text": (text or "").strip()[:300], "reset": reset}

    def on_rate_limit(self, info: dict, who: str = "orchestrator"):
        """Rate-limit events from the orchestrator and from helpers (hub). Keeps the window current."""
        if self.usage_window.on_rate_limit(info or {}):
            self.emit({"type": "usage_window", "window": self.usage_window.public()})
        try:
            self._check_reserve(info or {})
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------ 8.4: usage reserve

    def _background_working(self) -> bool:
        """Helpers or background chats doing work right now (what the reserve popup is about)."""
        if any(a.status == "running" and not a.archived_at for a in list(self.hub.agents.values())):
            return True
        return any(x.busy and (x is not self.active or x.turn_mode == "background") for x in list(self.sessions))

    def _check_reserve(self, info: dict):
        """A rate-limit event: past usage_reserve % of the 5-hour window while agents work -> ask once per
        window whether to pause them until the reset."""
        pct = int(self.settings.get("usage_reserve") or 0)
        u = info.get("utilization")
        if pct <= 0 or u is None or (info.get("rate_limit_type") or "five_hour") != "five_hour":
            return
        u = float(u) * (1 if float(u) > 1.5 else 100)       # a fraction (0-1); percent just in case
        reset = info.get("resets_at") or self.usage_window.state.get("reset")
        if u < pct or not reset or self.usage_window.state.get("reserve_asked") == reset:
            return
        if not self._background_working():
            return                                           # not asked yet: asks if they start later
        self.usage_window.state["reserve_asked"] = reset
        self.usage_window.save()
        self.loop.call_soon_threadsafe(
            lambda: self.loop.create_task(self._ask_reserve(int(u), float(reset)), context=self.active.ctx))

    async def _ask_reserve(self, pct: int, reset: float):
        text = f"Agents have used {pct}% of your 5-hour limit. Pause them until the reset to keep the rest for you?"
        self.note(text, speak=True, kind="limit")          # spoken in voice mode (note() checks mode/mute)
        ok = await self._open_prompt({"kind": "confirm", "tool": "usage_reserve", "title": "Usage reserve",
                                      "detail": f"{text}\n\nThe limit resets at {usage.fmt_time(reset)}; paused work "
                                                f"carries on by itself after that.",
                                      "yes": "Pause until reset", "no": "Keep going",
                                      "timeout": max(60, min(3600, int(reset - time.time())))},
                                     chat_id=self.active.id)    # on the chat on screen
        if ok is True:
            await self.pause_for_reserve(reset)

    async def pause_for_reserve(self, reset: float) -> int:
        """Hold every working helper and background chat until this window resets (then _usage_tick resumes
        them automatically, whatever auto_resume_after_limit says)."""
        info = {"reset": float(reset), "reserve": True, "since": time.time(),
                "text": "Paused to keep the rest of the 5-hour usage for the user"}
        n = 0
        for a in list(self.hub.agents.values()):
            if a.status == "running" and not a.archived_at:
                await self.hub.pause_for_reserve(a, dict(info))
                n += 1
        for x in list(self.sessions):
            if x.busy and (x is not self.active or x.turn_mode == "background"):
                x.orch_paused = {**info, "query": x.last_query[0], "mode": "background"}
                await self._in(x, self._interrupt())
                n += 1
        when = usage.fmt_time(float(reset) + USAGE_RESUME_DELAY)
        self.note(f"Paused {n} agent{'s' if n != 1 else ''} until the usage limit resets; they carry on by "
                  f"themselves at about {when}.", kind="limit")
        return n

    def note(self, text: str, speak: bool = False, kind: str = "note"):
        """A visible app note in the chat (never hidden by background turns); spoken in voice mode only
        when asked for."""
        self._add_message({"role": "app", "kind": kind, "text": text})
        if speak and not self.typing() and not self.settings.get("mute") and self.is_active():
            async def say():
                try:
                    await self.voice.speak(text, interrupt=False)
                except Exception:
                    traceback.print_exc()
            self._call(say())

    def voice_notice(self, what: str, detail: str = "", server: str = "kokoro-tts"):
        """7.2: a small note instead of silently losing the voice (at most one of each kind a minute)."""
        now = time.monotonic()
        key = (what, server)
        if now - self._voice_notice_at.get(key, -1e9) < 60:
            return
        self._voice_notice_at[key] = now
        print(f"voice notice: {what} {server}: {detail}", file=sys.stderr, flush=True)
        text = {"restarted": "The voice had a problem and was restarted.",
                "failed": "The voice isn't working right now; replies still show here. It will try again on the next reply."
                }.get(what) or ("The voice had a problem and was restarted." if server == "kokoro-tts"
                                else "The app tools had a problem and were restarted.")

        def add():
            try:
                self._add_message({"role": "app", "kind": "voice", "text": text})
            except Exception:
                traceback.print_exc()
        try:
            running = asyncio.get_running_loop() is self.loop
        except RuntimeError:
            running = False
        if running:
            add()
        else:
            self.loop.call_soon_threadsafe(add)

    def limit_note(self, name: str, limit: dict, speak: bool = False):
        self.note(f"{name} paused: usage limit, resets {usage.fmt_time((limit or {}).get('reset'))}.",
                  speak=speak, kind="limit")

    def _orchestrator_paused(self, limit: dict):
        query, mode = self.last_query
        self.orch_paused = {**limit, "query": query, "mode": mode, "since": time.time()}
        # the user is waiting on a reply they asked for: say it out loud in voice mode
        self.limit_note("Orchestrator", limit, speak=mode in ("user", "notify"))
        self.emit({"type": "orch_paused", "paused": self.orch_paused})

    def paused_items(self) -> list[tuple[str, str, dict]]:
        """(kind, id/name, paused info) for everything waiting for a usage-limit reset."""
        out = []
        if self.orch_paused:
            out.append(("orchestrator", "Orchestrator", self.orch_paused))
        for x in list(self.sessions):           # 8.4: background chats paused too (e.g. by the reserve)
            if x.orch_paused and x is not self._cur():
                out.append(("chat", x.id, x.orch_paused))
        for a in list(self.hub.agents.values()):
            if a.status == "paused" and a.paused:
                out.append(("agent", a.id, a.paused))
        return out

    async def _usage_watch(self):
        """Every few seconds: anything paused by a usage limit whose reset time has passed (plus a minute)
        is resumed (auto_resume_after_limit) or the user is asked once ("Resume <name>?"); 4.5 warm-up;
        4.7 schedules that are due (missed ones from while the app was closed are asked about once)."""
        try:
            await self._schedule_missed()
        except Exception:
            traceback.print_exc()
        while True:
            try:
                await self._usage_tick()
            except Exception:
                traceback.print_exc()
            try:
                await self._schedule_tick()
            except Exception:
                traceback.print_exc()
            await asyncio.sleep(5)

    # ------------------------------------------------------------ 4.7: schedules

    def schedules_changed(self):
        self.emit({"type": "schedules", "schedules": self.schedules.public()})

    async def _schedule_tick(self, now: float | None = None):
        now = time.time() if now is None else now
        for item in self.schedules.due(now):
            self.schedules.advance(item, now)
            await self._run_schedule(item)
        if getattr(self, "_sched_minute", None) != int(now // 60):   # refresh "next" labels each minute
            self._sched_minute = int(now // 60)

    async def _run_schedule(self, item: dict, missed: bool = False):
        late = " (missed while the app was closed)" if missed else ""
        if item["kind"] == "reminder":
            self.note(f"Reminder: {item['text']}{late}", speak=True, kind="reminder")
        else:
            name = item.get("name") or "scheduled"
            self.note(f"Scheduled task: {item['text'][:120]}{late}", kind="schedule")
            self.loop.create_task(self.hub._spawn(
                "root", name, item["text"], f"Scheduled task {item['id']} ({self.schedules.public_one(item)})",
                agent_type=item.get("agent_type"), notify=bool(item.get("notify"))))
        self.schedules_changed()

    async def _schedule_missed(self):
        """At launch: reminders that were due while the app was closed get a note; tasks get a popup
        "Run missed <task>?" (Run / Skip). Recurring ones then move on to their next time."""
        now = time.time()
        for item in self.schedules.missed(now):
            due = schedules.fmt_when(item["next"], now)
            if item["kind"] == "reminder":
                self.schedules.advance(item, now)
                self.note(f"Missed reminder ({due}): {item['text']}", kind="reminder")
                continue
            self.schedules.advance(item, now, ran=False)
            self.loop.create_task(self._ask_missed(item, due))
        self.schedules_changed()

    async def _ask_missed(self, item: dict, due: str):
        ok = await self._open_prompt({"kind": "confirm", "tool": "run_missed_schedule", "agent": item["id"],
                                      "title": "Missed scheduled task",
                                      "detail": f"Run missed {item.get('name') or 'task'}? It was due {due} while the "
                                                f"app was closed.\n\nTask: {item['text'][:300]}",
                                      "yes": "Run", "no": "Skip", "timeout": 6 * 3600})
        if ok is True:
            item["last"] = time.time()
            item["runs"] = int(item.get("runs") or 0) + 1
            self.schedules.save()
            await self._run_schedule(item, missed=True)

    async def _usage_tick(self, now: float | None = None):
        now = time.time() if now is None else now
        await self._warmup_tick(now)
        for kind, key, info in self.paused_items():
            reset = float(info.get("reset") or (info.get("since", now) + usage.WINDOW_S))
            if now < reset + USAGE_RESUME_DELAY or info.get("asked"):
                continue
            info["asked"] = True
            name = ("Orchestrator" if kind == "orchestrator" else self.hub.agents[key].name if kind == "agent"
                    else f"chat '{(self.session_of(key).chat.get('title') or 'Untitled')}'")
            if self.settings.get("auto_resume_after_limit") or info.get("reserve"):   # 8.4: reserve pauses always resume
                self.note(f"Usage limit has reset. Resuming {name}.", kind="limit")
                await self._resume_paused(kind, key)
                continue
            if kind == "agent":
                self.hub._save(self.hub.agents[key], force=True)
            self.loop.create_task(self._ask_resume(kind, key, name))

    # ------------------------------------------------------------ 4.5: usage-window warm-up

    async def _warmup_tick(self, now: float):
        """With usage_warmup on: if no 5-hour window is active (at launch, or just after a reset while the
        app is open), send one tiny hidden "hi" so the window starts now. At most one try per 10 min."""
        if not self.settings.get("usage_warmup") or self.usage_window.active(now):
            return
        last = self.usage_window.state.get("reset")
        if last and now < float(last) + WARMUP_DELAY:         # just after the reset, not on the dot
            return
        if now - getattr(self, "_warmup_tried", 0) < getattr(self, "_warmup_wait", WARMUP_RETRY):
            return
        self._warmup_tried = now
        await self.warmup()

    async def warmup(self) -> dict:
        """One tiny message with the cheapest model: no tools, no MCP, no settings, its own throwaway session
        (not saved, not in any chat, not spoken). Returns {"ok", "reset", "error"}."""
        try:
            info = await self._warmup_query()
        except Exception as e:
            return self._warmup_failed(e)
        self._warmup_fails, self._warmup_wait = 0, WARMUP_RETRY
        if self.usage_window.state.pop("warm_error", None):
            self.usage_window.save()
        t = time.time()
        if info.get("resets_at"):
            self.usage_window.on_rate_limit({**info, "status": info.get("status") or "allowed"})
        else:
            self.usage_window.on_activity(t, source="warmup")
        self.usage_window.state["warmed_at"] = t
        self.usage_window.save()
        print(f"usage warm-up sent; window resets at {self.usage_window.state.get('reset')}", flush=True)
        self.emit({"type": "usage_window", "window": self.usage_window.public()})
        return {"ok": True, "reset": self.usage_window.state.get("reset")}

    def _warmup_failed(self, e: Exception) -> dict:
        """11.1b: one timestamped line (no traceback), the next try backs off (10 min doubling to 4 h, back
        to 10 min after a success), and an expired login shows "Sign in to Claude again" in the UI."""
        n = self._warmup_fails = getattr(self, "_warmup_fails", 0) + 1
        self._warmup_wait = min(WARMUP_RETRY * 2 ** (n - 1), WARMUP_MAX_WAIT)
        text = " ".join(str(e).split())[:200] or type(e).__name__
        auth = is_auth_error(text)
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} usage warm-up failed"
              f"{' (Claude login expired)' if auth else ''}: {text}; next try in "
              f"{round(self._warmup_wait / 60)} min", file=sys.stderr, flush=True)
        want = "signin" if auth else None
        if self.usage_window.state.get("warm_error") != want:
            if want:
                self.usage_window.state["warm_error"] = want
            else:
                self.usage_window.state.pop("warm_error", None)
            self.usage_window.save()
            self.emit({"type": "usage_window", "window": self.usage_window.public()})
        return {"ok": False, "error": text, "auth": auth}

    async def _warmup_query(self) -> dict:
        from claude_agent_sdk import ClaudeAgentOptions, RateLimitEvent, query

        opts = ClaudeAgentOptions(
            model=WARMUP_MODEL, tools=[], max_turns=1, setting_sources=[], mcp_servers={},
            strict_mcp_config=True, cwd=tempfile.gettempdir(), system_prompt="Reply with one word.",
            env=dict(va.CLAUDE_ENV), extra_args={"no-session-persistence": None})
        info = {}
        async for msg in query(prompt="hi", options=opts):
            if isinstance(msg, RateLimitEvent):
                i = msg.rate_limit_info
                if (i.rate_limit_type or "five_hour") == "five_hour":
                    info = {"status": i.status, "resets_at": i.resets_at, "rate_limit_type": "five_hour"}
            elif getattr(msg, "is_error", False) and isinstance(getattr(msg, "result", None), str):
                raise RuntimeError(msg.result)      # 11.1b: e.g. "Failed to authenticate: ..." (expired login)
        return info

    async def _ask_resume(self, kind: str, key: str, name: str):
        self.note(f"Usage limit has reset. Resume {name}?", kind="limit")
        ok = await self._open_prompt({"kind": "confirm", "tool": "resume_after_limit", "agent": name,
                                      "title": "Usage limit has reset", "detail": f"Resume {name}?",
                                      "yes": "Resume", "no": "Not now", "timeout": 6 * 3600})
        if ok is True:
            await self._resume_paused(kind, key)

    async def _resume_paused(self, kind: str, key: str):
        if kind == "chat":                       # 8.4: a background chat: same as below, in its own session
            sess = self.session_of(key)
            if sess is not None:
                await self._in(sess, self._resume_paused("orchestrator", key))
            return
        if kind == "orchestrator":
            p, self.orch_paused = self.orch_paused, None
            self.emit({"type": "orch_paused", "paused": None})
            if not p:
                return
            if p.get("reserve"):
                text = (f"[App note: you were paused to keep the rest of the user's 5-hour usage for them; the limit "
                        f"has reset now. Carry on with this] {p.get('query') or ''}")
            else:
                text = (f"[App note: the usage limit has reset. Your last reply was cut off by the limit; carry on "
                        f"with this now] {p.get('query') or ''}")
            self.send_background(text, notify=p.get("mode") in ("user", "notify"))
        else:
            a = self.hub.agents.get(key)
            if a and a.status == "paused":
                await self.hub.resume_paused(a)

    def _on_result(self, msg):
        """Item 18: session cost and tokens from each ResultMessage (stored per chat)."""
        u = self.chat.setdefault("usage", {"cost_usd": 0.0, "turns": 0, "input_tokens": 0,
                                           "output_tokens": 0, "cache_read_tokens": 0,
                                           "cache_write_tokens": 0})
        total = float(msg.total_cost_usd or 0.0)
        # total_cost_usd is cumulative for the Claude Code process; a new process starts again at 0
        delta = total - self._last_total_cost if total >= self._last_total_cost else total
        self._last_total_cost = total
        usage = msg.usage or {}
        u["cost_usd"] = round(u["cost_usd"] + max(delta, 0.0), 6)
        u["last_turn_cost_usd"] = round(max(delta, 0.0), 6)
        u["turns"] += 1
        u["input_tokens"] += int(usage.get("input_tokens") or 0)
        u["output_tokens"] += int(usage.get("output_tokens") or 0)
        u["cache_read_tokens"] += int(usage.get("cache_read_input_tokens") or 0)
        u["cache_write_tokens"] += int(usage.get("cache_creation_input_tokens") or 0)
        u["last_duration_s"] = round((msg.duration_ms or 0) / 1000, 1)
        if msg.model_usage:
            u["models"] = sorted(msg.model_usage.keys()) if isinstance(msg.model_usage, dict) else []
        self.emit({"type": "usage", "chat_id": self.chat["id"], "usage": u})
        asyncio.get_running_loop().create_task(self._refresh_context())

    async def _refresh_context(self):
        """Context-window fill of the current session (the closest thing to a plan meter the SDK has)."""
        try:
            if not self.client:
                return
            r = await asyncio.wait_for(self.client.get_context_usage(), 10)
            u = self.chat.setdefault("usage", {})
            get = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k, None))
            u["context"] = {"tokens": get("totalTokens"), "max": get("maxTokens"),
                            "percent": get("percentage"), "model": get("model")}
            self.emit({"type": "usage", "chat_id": self.chat["id"], "usage": u})
        except Exception as e:
            print(f"context usage unavailable: {e}", flush=True)

    # ------------------------------------------------------------ Remote Control (item 21)

    def set_remote_control(self, on: bool) -> dict:
        fut = self._call(self._set_remote(bool(on)))
        try:
            return fut.result(timeout=70)
        except Exception as e:
            return {**self.remote, "error": str(e)}

    async def _set_remote(self, on: bool) -> dict:
        try:
            client = await self._ensure_client()
            info = await client.get_server_info() or {}
            self.remote["available"] = info.get("remote_control_available")
            if on and self.remote["available"] is False:
                raise RuntimeError("Remote Control isn't available for this account or setup.")
            req = {"subtype": "remote_control", "enabled": on}
            if on:
                req["name"] = f"{paths.APP_NAME}: {self.chat.get('title') or 'chat'}"[:80]
            # The Python SDK has no public method yet; this is the control request the TypeScript
            # SDK's enableRemoteControl() sends (see docs/remote-control.md).
            resp = await client._query._send_control_request(req, timeout=60) or {}
            self.remote = {**self.remote, "enabled": on, "error": None,
                           "url": resp.get("session_url") if on else None}
        except Exception as e:
            self.remote = {**self.remote, "enabled": False, "url": None, "error": str(e)}
        self.emit({"type": "remote", "remote": self.remote})
        return self.remote

    async def _remote_availability(self):
        try:
            info = await self.client.get_server_info() or {}
            self.remote["available"] = info.get("remote_control_available")
            self.emit({"type": "remote", "remote": self.remote})
            self._store_cli_info(info)
        except Exception:
            pass

    # ------------------------------------------------------------ 5.6: models and slash commands

    def _store_cli_info(self, info: dict):
        cmds = []
        for c in info.get("commands") or []:
            name = str(c.get("name") or "").strip()
            if not name or name.startswith("__"):
                continue
            cmds.append({"name": name, "description": (c.get("description") or "")[:200],
                         "hint": c.get("argumentHint") or "", "builtin": bool(c.get("builtin"))})
        models = [{"value": m.get("value"), "label": m.get("displayName") or m.get("value"),
                   "resolved": m.get("resolvedModel"), "description": m.get("description") or ""}
                  for m in info.get("models") or [] if m.get("value")
                  and not str(m.get("value")).startswith("claude-")]   # the current aliases, not every old version
        if cmds:
            self.cli_info["commands"] = cmds
        if models:
            self.cli_info["models"] = models
        self.emit({"type": "cli_info", **self.cli_info})

    def chat_model(self, chat: dict | None = None) -> str:
        """The model alias the chat uses ("default", "opus", "sonnet", "haiku", "fable" or a full id)."""
        chat = chat or self.chat
        return chat.get("model") or self.settings.get("model") or "default"

    def chat_model_id(self, chat: dict | None = None) -> str | None:
        m = self.chat_model(chat)
        return None if m in ("default", "", None) else MODEL_IDS.get(m, m)

    def model_label(self, model: str | None) -> str:
        m = model or "default"
        for x in self.cli_info.get("models") or []:
            if x["value"] == m or x.get("resolved") == m:
                return x["label"]
        return MODEL_LABELS.get(m, m)

    def parse_model(self, text: str) -> str | None:
        """'sonnet', 'Sonnet 5.5', 'claude-haiku-5-5', 'the default' -> a model value, else None."""
        t = (text or "").strip().lower()
        if not t:
            return None
        if t in MODEL_IDS.values() or t.startswith("claude-"):
            return t
        for key in ("default", "opus", "sonnet", "haiku", "fable"):
            if key in t:
                return key
        for x in self.cli_info.get("models") or []:
            if t in (x["value"].lower(), x["label"].lower()):
                return x["value"]
        return None

    def set_chat_model(self, model: str, chat_id: str | None = None) -> dict:
        """5.6: switch the chat's model. A live session switches in place (SDK set_model), no restart."""
        sess = (self.session_of(chat_id) if chat_id else None) or self._cur()
        value = self.parse_model(model) or "default"
        sess.chat["model"] = value
        if sess.chat.get("messages"):
            self._write_json(CHATS_DIR / f"{sess.id}.json", sess.chat)

        async def apply():
            label = self.model_label(value)
            if sess.client is not None:
                try:
                    await sess.client.set_model(self.chat_model_id(sess.chat))
                except Exception as e:
                    print(f"set_model failed ({e}); restarting the session", flush=True)
                    await self._in(sess, self._close_client())
            if sess.chat.get("messages"):
                await self._in(sess, self._note_async(f"Model: {label}"))
            self.emit({"type": "chat_model", "chat_id": sess.id, "model": value, "label": label})
        self._call(apply())
        return {"model": value, "label": self.model_label(value)}

    async def _note_async(self, text: str):
        self.note(text)

    def _slash(self, text: str) -> tuple[str, str] | None:
        """('name', 'args') if text is a slash command, else None."""
        if not text.startswith("/") or text.startswith("//") or "\n" in text.strip():
            return None
        name, _, rest = text[1:].partition(" ")
        if not name or not all(ch.isalnum() or ch in "-_:." for ch in name):
            return None
        return name.lower(), rest.strip()

    async def _run_slash(self, name: str, args: str, via: str) -> bool:
        """Native slash commands (True = handled here). The rest go to Claude Code as messages, which
        runs them itself in stream-json mode: /compact, /clear, /context, /cost, /usage, custom
        commands and skills."""
        if name == "model":
            self._add_message({"role": "user", "text": f"/model {args}".strip(), "via": via, "command": True})
            if not args:
                opts = ", ".join(x["label"] for x in self.cli_info.get("models") or []) or \
                    "Default, Opus, Sonnet, Haiku, Fable"
                self.note(f"Model: {self.model_label(self.chat_model())}. Choose with /model <name> ({opts}).")
            elif self.parse_model(args) is None:
                self.note(f"Unknown model '{args}'. Try opus, sonnet, haiku, fable or default.")
            else:
                self.set_chat_model(args)
            return True
        return False

    # ------------------------------------------------------------ workspace files (item 13)

    def _ws_root(self) -> Path:
        return Path(self.chat.get("cwd") or self.settings["cwd"]).expanduser().resolve()

    def _ws_path(self, rel: str) -> Path:
        root = self._ws_root()
        p = (root / rel).resolve()
        ok = p == root / "CLAUDE.md" or (root / ".claude" / "agents") in p.parents or \
            (root / ".claude" / "skills") in p.parents
        if not ok or p.suffix.lower() not in (".md", ".txt", ".json", ".yaml", ".yml", ".py", ".sh"):
            raise ValueError("Only CLAUDE.md, .claude/agents/ and .claude/skills/ can be edited here.")
        return p

    def ws_list(self) -> dict:
        root = self._ws_root()
        files = []
        if (root / "CLAUDE.md").exists():
            files.append("CLAUDE.md")
        for sub in (".claude/agents", ".claude/skills"):
            d = root / sub
            if d.is_dir():
                files += sorted(str(f.relative_to(root)) for f in d.rglob("*") if f.is_file()
                                and f.suffix.lower() in (".md", ".txt", ".json", ".yaml", ".yml", ".py", ".sh"))
        return {"root": str(root), "files": files}

    def ws_read(self, rel: str) -> dict:
        try:
            p = self._ws_path(rel)
            return {"path": rel, "content": p.read_text() if p.exists() else ""}
        except Exception as e:
            return {"path": rel, "error": str(e)}

    def ws_write(self, rel: str, content: str) -> dict:
        try:
            p = self._ws_path(rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            self._write_text(p, content)
            return {"ok": True, **self.ws_list()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def ws_new(self, kind: str, name: str) -> dict:
        import re as _re

        slug = _re.sub(r"[^a-z0-9-]+", "-", (name or "").lower()).strip("-")[:40]
        if not slug:
            return {"ok": False, "error": "Give it a name."}
        if kind == "agent":
            rel = f".claude/agents/{slug}.md"
            body = (f"---\nname: {slug}\ndescription: What this agent is for, and when to use it.\n"
                    f"tools: Read, Grep, Glob\n---\n\nYou are the {slug} agent. ...\n")
        else:
            rel = f".claude/skills/{slug}/SKILL.md"
            body = (f"---\nname: {slug}\ndescription: What this skill does and when to use it.\n---\n\n"
                    f"# {slug}\n\nSteps...\n")
        p = self._ws_path(rel)
        if p.exists():
            return {"ok": False, "error": f"{rel} already exists."}
        r = self.ws_write(rel, body)
        return {**r, "path": rel}

    @staticmethod
    def _write_text(path: Path, text: str):
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(text)
        tmp.replace(path)

    # ------------------------------------------------------------ app control (item 19)

    def defer(self, fn):
        """Run fn after the current reply (and its speech) finishes. Used by tools that would
        otherwise pull the session out from under the tool call that asked for it."""
        if self.busy:
            self.after_turn.append(fn)
        else:
            self._call(self._run_deferred([fn]))

    async def _run_deferred(self, fns):
        for _ in range(150):           # let the reply finish speaking (up to 15 s)
            if not self.speaking():
                break
            await asyncio.sleep(0.1)
        for fn in fns:
            try:
                r = fn()
                if asyncio.iscoroutine(r):
                    await r
            except Exception:
                traceback.print_exc()

    def rename_chat(self, chat_id: str, title: str):
        title = (title or "").strip()[:80]
        if not title:
            return self.list_chats()
        if chat_id == self.chat["id"]:
            self.chat["title"] = title
            self._save_chat()
            self.emit({"type": "chat_title", "chat_id": chat_id, "title": title})
        else:
            path = CHATS_DIR / f"{chat_id}.json"
            rec = self._read_json(path, None)
            if rec:
                rec["title"] = title
                self._write_json(path, rec)
        chats = self.list_chats()
        self.emit({"type": "chats", "chats": chats})
        return chats

    # ------------------------------------------------------------ chats

    def _new_chat_record(self) -> dict:
        return {"id": uuid.uuid4().hex[:12], "title": "New chat", "cwd": self.settings["cwd"],
                "session_id": None, "created": _now(), "updated": _now(), "messages": []}

    def _add_message(self, m: dict):
        m = {**m, "t": _now()}
        if self.busy and self.turn_mode == "background" and m.get("role") == "assistant":
            m["hidden"] = m["background"] = True     # R1: a silent background turn shows nothing
        if m.get("role") == "assistant" and m.get("kind") in ("text", "speech"):
            self._mark_repeats(m)
        self.chat["messages"].append(m)
        self.chat["updated"] = m["t"]
        self.emit({"type": "message", "chat_id": self.chat["id"], "message": m,
                   "index": len(self.chat["messages"]) - 1})
        self._save_chat()
        sess = self._cur()                  # 5.4: sidebar status line and unread count
        visible = not m.get("hidden") and not m.get("dup") and m.get("role") in ("assistant", "app")
        if visible and m.get("kind") in ("speech", "text", "note", "error", "limit"):
            sess.activity = (m.get("text") or "").strip().replace("\n", " ")[:90]
        elif m.get("role") == "assistant" and m.get("kind") == "tool" and not m.get("hidden"):
            sess.activity = m.get("text", "")[:90]
        if visible and sess is not self.active and m.get("kind") != "tool":
            sess.unread += 1
        if sess is not self.active or visible:
            self.chat_activity(sess)

    def _mark_repeats(self, new: dict):
        """Item 10: hide a written line that only repeats what was spoken in the same turn."""
        turn = self.chat["messages"][self.turn_start_idx:]
        spoken = [x["text"] for x in turn if x.get("kind") == "speech"]
        if new["kind"] == "text":
            if spoken and fuzzy.is_repeat_of_any(new["text"], spoken):
                new["dup"] = True
            return
        spoken.append(new["text"])
        for i, x in enumerate(turn, start=self.turn_start_idx):
            if x.get("kind") == "text" and not x.get("dup") and fuzzy.is_repeat_of_any(x["text"], spoken):
                x["dup"] = True
                self.emit({"type": "message_update", "chat_id": self.chat["id"], "index": i, "message": x})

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


MCP_FIRST_DELAY = 1.0        # 5.9: seconds after a session starts before asking for MCP status
MCP_PENDING_RETRY = (2, 4, 8, 15)   # 6.7: ask again while any server is still "pending"
USAGE_RESUME_DELAY = usage.RESUME_DELAY   # 4.4/8.3: seconds after the reset before resuming (or asking)
WARMUP_DELAY = 30            # 4.5: seconds after a reset before the warm-up "hi"
WARMUP_RETRY = 600           # 4.5: at most one warm-up try per 10 minutes
WARMUP_MAX_WAIT = 4 * 3600   # 11.1b: failed tries back off (10 min doubling) up to this
WARMUP_MODEL = "claude-haiku-5-5"   # the cheapest model
MODEL_IDS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5",
             "fable": "claude-fable-5-2"}       # 5.6: the picker's models (the CLI's own list wins when known)
MODEL_LABELS = {"default": "Default", "opus": "Opus 5.5", "sonnet": "Sonnet 5.5", "haiku": "Haiku 5.5",
                "fable": "Fable 5.2", "claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5",
                "claude-haiku-5-5": "Haiku 5.5", "claude-fable-5-2": "Fable 5.2"}


def _k(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _sniff_image(raw: bytes) -> str | None:
    """9.5: the image type from its first bytes."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


BACKGROUND_VIAS = ("agent", "background")   # R1: turns that come from helper agents, not the user
APP_TOOLS: set[str] = set()   # in-process app tools (filled in by later items)


def _tool_detail(name: str, inp: dict) -> str:
    """The full thing a permission popup should show (command, path, url...)."""
    for key in ("command", "file_path", "url", "path", "pattern", "query", "prompt", "description"):
        if inp.get(key):
            return str(inp[key])[:600]
    try:
        return json.dumps(inp)[:600]
    except Exception:
        return ""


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


def _session_prop(name):
    return property(lambda self: getattr(self._cur(), name),
                    lambda self, v: setattr(self._cur(), name, v))


for _n in SESSION_ATTRS:
    setattr(Engine, _n, _session_prop(_n))
