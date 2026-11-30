"""6.3: send a copy of what the speakers play to the app's echo gate (app/echo_guard.py RefReceiver).

While the file named by KOKORO_REF_FILE exists ("host:port"), the Player's audio callback pushes
every block it hands to the device, stamped with the time.monotonic() when its first sample reaches
the speaker; a sender thread forwards them over TCP:

    struct "<dI": play time (float64), byte count (uint32); then float32 mono 24 kHz PCM
    byte count 0 = stop: audio from that time on was dropped

push() is safe to call from the real-time callback (a bounded deque append, no locks, no I/O).
Everything else swallows errors and reconnects lazily; with no file, nothing happens.
"""

import collections
import os
import socket
import struct
import threading
import time

import numpy as np

HEADER = struct.Struct("<dI")
CHECK_S = 0.5


class RefTee:
    def __init__(self, path: str | None, start: bool = True):
        self.path = path
        self.q = collections.deque(maxlen=4000)
        self.on = False
        self.sock = None
        self.addr = None
        self.sent = 0
        self._next_check = 0.0
        self._next_connect = 0.0
        if start and path:
            threading.Thread(target=self._loop, daemon=True, name="ref-tee").start()

    @classmethod
    def from_env(cls):
        f = os.environ.get("KOKORO_REF_FILE")
        return cls(f) if f else None

    def target(self):
        try:
            with open(self.path) as f:
                host, port = f.read().strip().rsplit(":", 1)
            return host, int(port)
        except (OSError, ValueError, TypeError):
            return None

    def push(self, t_play: float, block):
        if self.on:
            self.q.append((t_play, block))

    def stop(self, t: float | None = None):
        if self.on:
            self.q.append((time.monotonic() if t is None else t, None))

    def step(self, now: float | None = None) -> bool:
        """One round of the sender loop (tests call it directly). True if anything was sent."""
        now = time.monotonic() if now is None else now
        if now >= self._next_check:
            self._next_check = now + CHECK_S
            addr = self.target()
            self.on = addr is not None
            if addr != self.addr:
                self._close()
                self.addr = addr
        if self.on and self.sock is None and now >= self._next_connect:
            self._next_connect = now + 1.0
            try:
                s = socket.create_connection(self.addr, timeout=1)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.settimeout(2)
                self.sock = s
            except OSError:
                self.sock = None
        items = []
        while self.q:
            try:
                items.append(self.q.popleft())
            except IndexError:
                break
        if not items or self.sock is None:
            return False
        parts = []
        for t, b in items:
            if b is None:
                parts.append(HEADER.pack(t, 0))
            else:
                data = np.ascontiguousarray(b, dtype="<f4").tobytes()
                parts.append(HEADER.pack(t, len(data)) + data)
        try:
            self.sock.sendall(b"".join(parts))
            self.sent += len(items)
            return True
        except OSError:
            self._close()
            return False

    def _loop(self):
        while True:
            try:
                if not self.step():
                    time.sleep(0.01)
            except Exception:
                time.sleep(0.1)

    def _close(self):
        s, self.sock = self.sock, None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
