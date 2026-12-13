"""CVA (Claude Code Voice Agent) for Mac: a chat window for talking to Claude Code by voice.

  .venv/bin/python app/main.py          # run from the project folder ("CVA Dev" identity)
  ./build_app.sh                        # make "CVA Dev.app" (runs this folder's code)
  ./build_release.sh                    # make the self-contained "CVA.app" + CVA.dmg
"""

import json
import os
import queue
import sys
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR.parent))   # voice_agent.py
sys.path.insert(0, str(APP_DIR))

os.environ.setdefault("HF_HUB_OFFLINE", "1")          # models are already downloaded
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import paths  # noqa: E402,F401  (release: caches outside the bundle, SSL certificates)

import webview  # noqa: E402

from engine import Engine  # noqa: E402

APP_NAME = paths.APP_NAME


class Api:
    """Methods the web UI calls as window.pywebview.api.<name>(...). Runs on pywebview threads."""

    def __init__(self):
        self._engine = None
        self._window = None
        self._phone = None     # item 15: web_server.PhoneServer

    def get_state(self):
        print("UI connected", file=sys.stderr, flush=True)
        return self._engine.snapshot()

    def send_text(self, text, images=None):     # 9.5: images = [{"data", "media_type", "w", "h"}]
        self._engine.send_text(text, images=images if isinstance(images, list) else None)

    def chat_image(self, rel):                   # 9.5: a stored chat image as a data: URL
        return self._engine.image_data_url(str(rel or ""))

    def set_listening(self, on):
        # the Mac window's mic button: turning it on ends a phone voice chat (11.1a); the phone's own
        # mic button goes to PhoneServer (POST /mic), never here
        return self._engine.set_listening(bool(on), take_over=True)

    def set_mode(self, mode):
        """R8: "voice" or "typing"."""
        return self._engine.set_mode(str(mode))

    def stop(self):
        self._engine.stop()

    # 10.4: Custom Words (replaced the vocabulary pairs)
    def get_custom_words(self):
        return self._engine.custom_words()

    def add_custom_word(self, word):
        return self._engine.add_custom_word(str(word or ""))

    def remove_custom_word(self, word):
        return self._engine.remove_custom_word(str(word or ""))

    def get_recording(self, rel):
        return self._engine.recording_data_url(rel)

    def set_ui_playing(self, on):
        self._engine.set_ui_playing(on)

    def replay(self, index):
        return self._engine.replay(index)

    # right sidebar (item 22)
    def set_remote_control(self, on):
        return self._engine.set_remote_control(bool(on))

    def ws_list(self):
        return self._engine.ws_list()

    def ws_read(self, rel):
        return self._engine.ws_read(rel)

    def ws_write(self, rel, content):
        return self._engine.ws_write(rel, content)

    def ws_new(self, kind, name):
        return self._engine.ws_new(kind, name)

    # Agents & Skills panel (round 2, R5); logic in library.py
    def _lib(self, fn, *args):
        import library
        try:
            res = getattr(library, fn)(self._engine._ws_root(), *args)
            return {"ok": True, **res} if isinstance(res, dict) else {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def lib_list(self):
        return self._lib("list_items", None, True)   # 10.2: with the built-in agent types marked

    def lib_read(self, kind, item_id):
        return self._lib("read_item", kind, item_id)

    def lib_save(self, kind, item_id, content):
        return self._lib("write_item", kind, item_id, content)

    def lib_create(self, kind, name, description, instructions, tools=None):
        if str(kind).startswith("agent"):
            return self._lib("create_agent", name, description, instructions, tools)
        return self._lib("create_skill", name, description, instructions)

    def lib_duplicate(self, kind, item_id):
        return self._lib("duplicate", kind, item_id)

    def lib_set_enabled(self, kind, item_id, enabled):
        return self._lib("set_enabled", kind, item_id, bool(enabled))

    def lib_delete(self, kind, item_id):
        return self._lib("delete", kind, item_id)

    def lib_restore(self, kind, item_id):     # 10.2: a built-in agent type back to CVA's default
        return self._lib("restore_builtin", kind, item_id)

    def lib_start_agent(self, agent_type, task):
        if not str(task or "").strip():
            return {"ok": False, "error": "Say what the agent should do."}
        fn = getattr(self._engine.hub, "spawn_from_ui", None)
        if fn is None:
            return {"ok": False, "error": "not available"}
        try:
            res = fn(str(agent_type), str(task).strip())
            if hasattr(res, "__await__"):
                import asyncio
                res = asyncio.run_coroutine_threadsafe(res, self._engine.loop).result(timeout=60)
            return res if isinstance(res, dict) else {"ok": bool(res)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # 4.7: the Schedules tab
    def _sched(self, fn, *args):
        try:
            r = fn(*args)
            self._engine.schedules_changed()
            return {"ok": True, "item": r if isinstance(r, dict) else None, "schedules": self._engine.schedules.public()}
        except Exception as e:
            return {"ok": False, "error": str(e), "schedules": self._engine.schedules.public()}

    def sched_list(self):
        return self._engine.schedules.public()

    def sched_pause(self, sid, paused):
        return self._sched(self._engine.schedules.set_paused, str(sid), bool(paused))

    def sched_update(self, sid, changes):
        return self._sched(self._engine.schedules.update, str(sid), dict(changes or {}))

    def sched_delete(self, sid):
        return self._sched(self._engine.schedules.remove, str(sid))

    def rename_chat(self, chat_id, title):
        return self._engine.rename_chat(chat_id, title)

    def open_url(self, url):
        import subprocess

        if isinstance(url, str) and url.startswith("https://"):
            subprocess.Popen(["open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)

    # 10.7: Settings > Feedback
    def feedback_info(self):
        import app_info
        return {"email": bool(app_info.FEEDBACK_EMAIL), "kinds": list(app_info.FEEDBACK_KINDS)}

    def feedback_diagnostics(self):
        import app_info
        d = app_info.diagnostics()
        return {**d, "text": app_info.diagnostics_text(d)}

    def feedback_send(self, via, kind, text, include_diag=False, open_on_mac=True):
        """Open a pre-filled GitHub issue in the browser, or the mail app. Nothing is sent by CVA itself.
        11.1a: open_on_mac=False (the phone) only returns the link; the phone opens it itself."""
        import subprocess
        import app_info
        if not str(text or "").strip():
            return {"ok": False, "error": "Write something first."}
        diag = app_info.diagnostics() if include_diag else None
        if via == "email":
            url = app_info.feedback_mailto(str(kind), str(text), diag)
            if not url:
                return {"ok": False, "error": "Email isn't set up in this version."}
        else:
            url = app_info.feedback_github_url(str(kind), str(text), diag)
        opener = getattr(self, "_feedback_opener", None)    # tests replace this (nothing opens)
        if not open_on_mac:
            pass
        elif opener:
            opener(url)
        else:
            subprocess.Popen(["open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        return {"ok": True, "via": "email" if via == "email" else "github", "length": len(url), "url": url}

    # 7.3: updates
    def update_status(self):
        return self._engine.update_status()

    def update_check(self):
        return self._engine.update_check()

    def update_start(self):
        return self._engine.update_start()

    def update_skip(self, version):
        return self._engine.update_skip(version)

    def update_set_auto(self, on):
        self._engine.update_settings({"update_auto": bool(on)})
        return self._engine.update_status()

    def answer_prompt(self, prompt_id, answer):
        self._engine.answer_prompt(prompt_id, answer)

    def stop_agent(self, agent_id):
        return self._engine.hub.stop_from_ui(str(agent_id))

    def archive_agent(self, agent_id, on=True):    # 8.3: Agents > Archive / Unarchive
        return self._engine.hub.archive(str(agent_id), bool(on))

    def archive_finished_agents(self):            # 8.3: "Archive all finished" (this chat's helpers)
        return self._engine.hub.archive_finished(self._engine.chat.get("id"))

    def delete_agent(self, agent_id):              # 8.3: archived only; the UI asks first
        return self._engine.hub.delete(str(agent_id))

    def get_agents(self):
        return self._engine.hub.tree()

    # R4: the full-screen agent view
    def get_agent(self, agent_id):
        return self._engine.hub.detail(str(agent_id))

    def message_agent(self, agent_id, text):
        return self._engine.hub.message_from_user(str(agent_id), str(text or ""))

    def set_direct_agent(self, agent_id):
        """While an agent view is open, what the user says goes to that agent (None = orchestrator)."""
        self._engine.direct_agent = str(agent_id) if agent_id else None
        return self._engine.direct_agent

    def new_chat(self):
        return self._engine.new_chat()

    def open_chat(self, chat_id):
        return self._engine.open_chat(chat_id)

    def delete_chat(self, chat_id):
        return self._engine.delete_chat(chat_id)

    def stop_chat(self, chat_id):          # 5.4: the Stop button of one chat
        return self._engine.stop_chat(str(chat_id))

    def chats_overview(self):              # 5.4
        return self._engine.chats_overview()

    def set_chat_model(self, model):       # 5.6: the model picker
        return self._engine.set_chat_model(str(model or "default"))

    def cli_info(self):                    # 5.6: slash commands + models for the composer
        return self._engine.cli_info

    def notch_info(self):                  # 10.6: is there a notch? (Settings > General)
        import notch
        n = getattr(self._engine, "notch", None)
        return {"supported": notch.has_notch_safe(), "enabled": bool(self._engine.settings.get("notch_widget")),
                "visible": bool(n and n.visible)}

    def about_info(self):                  # 9.3: Settings > About
        import app_info
        return app_info.about_info()

    # 10.3: Settings > Models (speech recognition)
    def stt_models(self):
        return self._engine.stt_models_overview()

    def stt_use(self, repo):
        return self._engine.use_stt_model(str(repo))

    def stt_delete(self, repo):
        return self._engine.delete_stt_model(str(repo))

    def stt_search(self, query):
        return self._engine.search_stt_models(str(query or ""))

    def stt_download(self, repo):
        return self._engine.download_stt_model(str(repo))

    def stt_cancel(self, repo):
        return self._engine.cancel_stt_download(str(repo))

    def stt_test(self):
        return self._engine.test_stt_models()

    def context_info(self):                # 8.1: Settings > Context
        import prompts
        st = self._engine.settings
        return {"context": st.get("context_prompt") or "", "helper": st.get("helper_prompt") or "",
                "default_context": prompts.DEFAULT_CONTEXT, "default_helper": prompts.DEFAULT_HELPER}

    def tools_overview(self):              # 5.9: Settings > Tools
        return self._engine.tools_overview()

    def set_tool_enabled(self, name, on):
        return self._engine.set_tool_enabled(str(name), bool(on))

    def set_tool_permission(self, name, allowed):
        return self._engine.set_tool_permission(str(name), bool(allowed))

    def refresh_tools(self):
        """6.7: wait (briefly) for the fresh MCP status, so the tab shows it at once."""
        try:
            fut = self._engine._call(self._engine.refresh_mcp(poll=False))
            if hasattr(fut, "result"):
                fut.result(timeout=8)
        except Exception:
            pass
        self._engine._call(self._engine.refresh_mcp())     # and keep polling while anything is pending
        return self._engine.tools_overview()

    def audio_devices(self):               # 5.8: Settings > Audio
        return self._engine.audio_devices()

    def update_settings(self, changes):
        res = self._engine.update_settings(changes or {})
        if self._phone and self._engine.phone is None and any(k.startswith("phone_") for k in (changes or {})):
            self._phone.apply_settings()   # item 15 (the engine does it itself when engine.phone is set)
        return res

    def phone_info(self):
        return self._phone.info() if self._phone else {}

    def phone_setup_https(self):
        """6.5 (Mac only, on the user's click): `tailscale serve --bg <port>` -> the https URL."""
        import tailscale
        port = (self._phone.port if self._phone and self._phone.port else None) or \
            int(self._engine.settings.get("phone_port") or 8765)
        r = tailscale.setup_https(port)
        if r.get("ok") and r.get("url"):
            self._engine.update_settings({"phone_https_url": r["url"]})
        return {**r, "info": self.phone_info()}

    def screen_permissions(self):
        """6.8: Screen Recording / Accessibility status for CVA (read-only checks: no prompts)."""
        import screen
        sc = getattr(self._engine, "screen", None)
        try:
            return (sc.backend if sc else screen.QuartzBackend()).permissions()
        except Exception:
            return {"screen_recording": None, "accessibility": None}

    def open_privacy_pane(self, which):
        """6.8: open System Settings at Privacy & Security > Screen Recording / Accessibility."""
        import screen
        return screen.open_pane(str(which))

    def phone_qr(self):
        """6.5 (Mac only): SVG QR code of the best phone link (HTTPS, else Tailscale, else LAN) with the token."""
        import qr
        info = self.phone_info()
        url = info.get("pair_url")
        if not url:
            return {"ok": False, "message": "Turn on phone access with Tailscale or LAN (or set up the secure address) first."}
        return {"ok": True, "url": url, "svg": qr.to_svg(qr.encode(url))}

    def choose_folder(self):
        """Pick a folder (R7: nothing changes yet; the UI then asks workspace_choice/change_workspace)."""
        start = self._engine.settings.get("cwd") or str(Path.home())
        picked = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=start)
        if not picked:
            return None
        return picked[0] if isinstance(picked, (list, tuple)) else picked

    # R7: changing the workspace folder (copy / move / fresh / cancel)
    def workspace_choice(self, path):
        return self._engine.workspace_choice(path)

    def change_workspace(self, path, mode=None):
        return self._engine.change_workspace(path, mode)

    # R6: first-run setup wizard (app/setup_wizard.py, ui/wizard.js). Mac only: these are NOT in
    # the phone page (web_server.PHONE_ACTIONS: chat actions only), so the phone can't call them.
    def _wiz(self):
        if getattr(self, "_wizard", None) is None:
            from setup_wizard import SetupWizard
            self._wizard = SetupWizard(self._engine)
        return self._wizard

    def wizard_state(self, refresh=False):
        return self._wiz().state(bool(refresh))

    def wizard_pick_folder(self, start=None):
        start = start if start and Path(start).expanduser().is_dir() else str(Path.home() / "Desktop")
        picked = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=str(Path(start).expanduser()))
        if not picked:
            return None
        return picked[0] if isinstance(picked, (list, tuple)) else picked

    def wizard_init_workspace(self, path, mode=None):
        return self._wiz().init_workspace(path, mode)

    def wizard_download(self, model_id):
        return self._wiz().download(model_id)

    def wizard_open_pane(self, kind="mic"):       # 9.4: Grant (mic / accessibility / screen)
        return self._wiz().open_pane(str(kind))

    def wizard_play_voice(self):                  # 9.4: Play test voice
        return self._wiz().play_voice()

    def wizard_open_mic_settings(self):
        return self._wiz().open_mic_settings()

    def wizard_claude_check(self):
        return self._wiz().claude_check()

    def wizard_claude_login(self):
        return self._wiz().claude_login()

    def wizard_voice_test(self, on=True):
        return self._wiz().voice_test(bool(on))

    def wizard_finish(self, choices=None):
        return self._wiz().finish(choices or {})


def _set_app_identity():
    """When launched from the .app bundle the process is still the venv's python, so give it the
    app's name and icon in the Dock and menu bar."""
    try:
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle

        info = NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = APP_NAME
        info["CFBundleDisplayName"] = APP_NAME
        icon = paths.ICON_PNG
        if icon.exists():
            img = NSImage.alloc().initWithContentsOfFile_(str(icon))
            NSApplication.sharedApplication().setApplicationIconImage_(img)
    except Exception as e:  # cosmetic only
        print(f"app identity: {e}", file=sys.stderr)


def main():
    import safeio   # 9.1: a closed stdout/stderr pipe must never break the app (or an update)
    moved = safeio.install(paths.LOG_FILE)
    if moved:
        print(f"stdio: fds {moved} were a pipe/socket or closed; now writing to {paths.LOG_FILE}",
              file=sys.stderr, flush=True)
    print(f"{paths.APP_NAME} {paths.APP_VERSION} starting: code {paths.ROOT}, python {sys.executable}, "
          f"data {paths.DATA_DIR}", file=sys.stderr, flush=True)
    if os.environ.get("VOICE_AGENT_LAUNCH_CHECK") == "1":
        # round 3 release check: the launcher found the bundled Python and everything imported; no window
        print(f"LAUNCH CHECK OK {paths.APP_NAME} {paths.APP_VERSION} release={paths.RELEASE}",
              file=sys.stderr, flush=True)
        os._exit(0)
    if os.environ.get("VOICE_AGENT_LAUNCH_CHECK") != "1":
        # 4.10: first launch after the rename: copy "Voice Agent (Dev)" data to "CVA (Dev)" (never moved)
        print(f"data migration from {paths.LEGACY_NAME}: {paths.migrate_legacy_data()}", file=sys.stderr, flush=True)
    api = Api()
    events: queue.Queue = queue.Queue()
    ready = threading.Event()

    def emit(ev: dict):
        events.put(ev)
        if api._phone:
            api._phone.broadcast(ev)   # item 15: same events to connected phones
        n = getattr(getattr(api, "_engine", None), "notch", None)
        if n is not None:
            n.on_event(ev)             # 10.6: the notch widget follows listening state, level and usage

    def pump(window):
        # One thread delivers engine events to the page in order, so the engine never waits on JS.
        ready.wait()
        while True:
            ev = events.get()
            if ev is None:
                return
            try:
                window.run_js(f"window.__engine && window.__engine({json.dumps(ev)})")
            except Exception:
                pass

    engine = Engine(emit)
    api._engine = engine
    from web_server import PhoneServer
    api._phone = PhoneServer(api, engine)
    engine.phone = api._phone        # 4.1: phone_* changes by voice restart the server too
    api._phone.apply_settings()      # starts only if settings["phone_enabled"]
    window = webview.create_window(
        paths.WINDOW_TITLE, url=str(paths.UI_DIR / "index.html"), js_api=api,
        width=1120, height=780, min_size=(720, 520), background_color="#F7F6F2",
        text_select=True,
    )
    api._window = window

    def on_loaded():
        ready.set()

    closed = threading.Event()

    def on_closing():
        if closed.is_set():
            return
        closed.set()
        events.put(None)
        api._phone.stop()
        engine.shutdown()

    def quit_for_update():   # 7.3: the update helper waits for this process to exit, then swaps the bundle
        on_closing()
        window.destroy()

    engine.quit_hook = quit_for_update
    window.events.loaded += on_loaded
    window.events.closing += on_closing

    def started():
        threading.Thread(target=pump, args=(window,), daemon=True).start()
        engine.start()
        try:                          # 10.6: the notch widget (created on the main thread when enabled)
            import notch
            engine.notch = notch.NotchWidget(engine, paths.ICON_PNG)
            if engine.settings.get("notch_widget"):
                engine.notch.set_enabled(True)   # hidden while there's no notched display; shows when there is
        except Exception:
            import traceback
            traceback.print_exc()

    _set_app_identity()
    webview.start(started, debug=os.environ.get("VOICE_AGENT_DEBUG") == "1")
    os._exit(0)   # don't wait on daemon threads (mic stream, Claude subprocess)


if __name__ == "__main__":
    main()
