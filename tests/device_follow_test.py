"""Item 4 (mic side) without opening the mic: sounddevice and CoreAudio are faked, then the default
input 'changes' and we check the Listener closes its stream, re-initialises PortAudio and reopens.

  .venv/bin/python tests/device_follow_test.py
"""
import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import voice_agent as va  # noqa: E402

log = []


class FakeStream:
    def __init__(self, **kw):
        log.append("open")

    def start(self):
        pass

    def stop(self):
        log.append("stop")

    def close(self):
        pass


sys.modules["sounddevice"] = types.SimpleNamespace(InputStream=FakeStream)
current = {"id": 10}
va.default_input_id = lambda: current["id"]
va.device_name = lambda i: f"dev{i}"
va.reinit_portaudio = lambda: log.append("reinit")

lis = va.Listener.__new__(va.Listener)   # skip loading the VAD model
va.Listener.__init__.__globals__  # noqa: B018
lis.frames, lis.stream, lis._thread, lis._reset_pending = None, None, True, False
import threading  # noqa: E402
lis._dev_lock, lis._dev_thread, lis._dev_id, lis.level = threading.RLock(), None, None, 0.0
lis._on_audio = lambda *a: None
lis.start()
assert log == ["open"], log
current["id"] = 11            # e.g. AirPods connected
time.sleep(1.5)
assert log == ["open", "stop", "reinit", "open"], log
assert lis._dev_id == 11
print("device follow ok:", log)
