"""9.1: logging that can't break the app.

An update on another Mac failed with "[Errno 32] Broken pipe" and left no "update:" lines in CVA.log:
a print to a closed stdout/stderr (a pipe from Terminal or a script that has since gone away) raised
BrokenPipeError in the middle of the update. `install()` runs first thing at launch:
  - if fd 1 or 2 is a pipe or a socket (not a TTY, not a file) or isn't open, it is pointed at the log
    file (or /dev/null when that can't be opened), so later prints land in CVA.log;
  - sys.stdout / sys.stderr are wrapped so a write or flush that still fails is dropped, never raised.
`log()` is a print that never raises, for code that must keep going (the updater).
"""

import os
import stat
import sys


def _needs_redirect(fd: int) -> bool:
    try:
        mode = os.fstat(fd).st_mode
    except OSError:
        return True                    # closed / invalid
    if os.isatty(fd):
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def redirect_fds(log_path, fds=(1, 2)) -> list:
    """Point pipe/socket/closed stdio fds at the log file (append) or /dev/null. Returns the fds moved."""
    moved = [fd for fd in fds if _needs_redirect(fd)]
    if not moved:
        return []
    target = -1
    try:
        os.makedirs(os.path.dirname(str(log_path)), exist_ok=True)
        target = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    except OSError:
        try:
            target = os.open(os.devnull, os.O_WRONLY)
        except OSError:
            return []
    for fd in moved:
        try:
            os.dup2(target, fd)
        except OSError:
            pass
    os.close(target)
    return moved


class SafeStream:
    """A text stream wrapper whose write/flush never raise (BrokenPipeError, closed file, ...)."""

    def __init__(self, inner):
        self._inner = inner

    def write(self, s):
        try:
            return self._inner.write(s)
        except (OSError, ValueError):
            return len(s) if isinstance(s, str) else 0

    def flush(self):
        try:
            self._inner.flush()
        except (OSError, ValueError):
            pass

    def __getattr__(self, name):
        return getattr(self._inner, name)


def wrap_streams():
    for name in ("stdout", "stderr"):
        cur = getattr(sys, name, None)
        if cur is not None and not isinstance(cur, SafeStream):
            setattr(sys, name, SafeStream(cur))


def install(log_path) -> list:
    """At launch: redirect broken stdio to the log, then make the Python streams unbreakable."""
    try:
        for s in (sys.stdout, sys.stderr):
            if s is not None:
                s.flush()
    except (OSError, ValueError):
        pass
    moved = redirect_fds(log_path)
    wrap_streams()
    return moved


def log(msg: str, stream=None):
    """print(msg, file=stderr, flush=True) that never raises."""
    try:
        s = stream or sys.stderr
        s.write(str(msg) + "\n")
        s.flush()
    except Exception:
        pass
