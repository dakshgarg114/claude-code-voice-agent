"""Send TTS audio to the voice agent's phone server instead of the Mac speakers (item 15).

The app's PhoneServer (app/web_server.py) listens on 127.0.0.1:<port> while a phone has its
speaker stream open, and writes "127.0.0.1:<port>" into the file named by env KOKORO_SINK_FILE
(it removes the file when the last phone disconnects). Protocol, one frame at a time:

    4-byte little-endian unsigned length, then that many bytes of float32 mono 24 kHz PCM
    length 0          = stop: drop everything queued on the phone (interrupt / stop())
    length 0xFFFFFFFF = end of utterance

Use in tts/server.py:
    sink = RemoteSink.from_env()            # None when KOKORO_SINK_FILE isn't set
    if sink and sink.active():              # the file exists -> a phone is listening
        sink.send(shaped_chunk)             # instead of player.push(chunk)
        ...; sink.end()
    speaker.stop() -> sink.stop()

Every method swallows errors (never raises into the caller) and reconnects lazily.
"""

import os
import socket
import struct
import threading

import numpy as np

STOP_LEN, END_LEN = 0, 0xFFFFFFFF


class RemoteSink:
    def __init__(self, sink_file: str | None = None):
        self.sink_file = sink_file
        self.sock: socket.socket | None = None
        self.addr: tuple[str, int] | None = None
        self.lock = threading.Lock()

    @classmethod
    def from_env(cls):
        f = os.environ.get("KOKORO_SINK_FILE")
        return cls(f) if f else None

    def target(self) -> tuple[str, int] | None:
        """(host, port) from the sink file, or None when no phone is listening."""
        if not self.sink_file:
            return self.addr
        try:
            with open(self.sink_file) as f:
                host, port = f.read().strip().rsplit(":", 1)
            return host, int(port)
        except (OSError, ValueError):
            return None

    def active(self) -> bool:
        return self.target() is not None

    def connect(self, host: str, port: int) -> bool:
        with self.lock:
            return self._connect((host, int(port)))

    def _connect(self, addr) -> bool:
        if self.sock and self.addr == addr:
            return True
        self._close()
        try:
            s = socket.create_connection(addr, timeout=2)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.settimeout(5)
            self.sock, self.addr = s, addr
            return True
        except OSError:
            return False

    def _send(self, data: bytes) -> bool:
        with self.lock:
            addr = self.target()
            if addr is None:
                self._close()
                return False
            for _ in range(2):   # one reconnect attempt (the phone server may have restarted)
                if not self._connect(addr):
                    return False
                try:
                    self.sock.sendall(data)
                    return True
                except OSError:
                    self._close()
            return False

    def send(self, audio) -> bool:
        a = np.ascontiguousarray(np.asarray(audio, dtype="<f4").reshape(-1))
        if not len(a):
            return True
        b = a.tobytes()
        return self._send(struct.pack("<I", len(b)) + b)

    def end(self) -> bool:
        return self._send(struct.pack("<I", END_LEN))

    def stop(self) -> bool:
        return self._send(struct.pack("<I", STOP_LEN))

    def _close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def close(self):
        with self.lock:
            self._close()
