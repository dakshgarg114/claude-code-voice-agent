"""4.4 / 4.5: usage limits and the 5-hour usage window.

- parse_reset(): the reset time from a limit message ("You've hit your 5-hour limit · resets 7:30pm
  (Europe/London)") as a Unix time (the next time it's that o'clock in that time zone).
- fmt_time(): "7:30pm", "tomorrow 9am" for chat notes.
- UsageWindow: the current 5-hour window (start, next reset), kept in <data dir>/usage_window.json. It is
  updated from Claude Code's rate-limit events (resetsAt), from limit messages, from the app's own
  activity (the first message after a reset starts a window) and from the warm-up "hi" (4.5).
"""

import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

WINDOW_S = 5 * 3600
LIMIT_RE = re.compile(r"(hit your|reached your|usage limit|\blimit reached)", re.I)
_RESET_RE = re.compile(
    r"resets?\s+(?:on\s+)?(?:(?P<mon>[A-Za-z]{3,9})\s+(?P<day>\d{1,2}),?\s+(?:at\s+)?)?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)?(?:\s*\((?P<tz>[^)]+)\))?", re.I)
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                       "nov", "dec"], start=1)}


def is_limit_text(text: str) -> bool:
    return bool(text) and bool(LIMIT_RE.search(text)) and "limit" in text.lower()


RESUME_DELAY = 180   # 4.4/8.3: seconds after a usage-limit reset before resuming (or asking)


def parse_reset(text: str, now: float | None = None) -> float | None:
    """Unix time of the reset named in a limit message, or None."""
    m = _RESET_RE.search(text or "")
    if not m:
        return None
    h, mi = int(m.group("h")), int(m.group("m") or 0)
    ap = (m.group("ap") or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    tz = None
    if m.group("tz"):
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(m.group("tz").strip())
        except Exception:
            tz = None
    now = time.time() if now is None else now
    base = datetime.fromtimestamp(now, tz) if tz else datetime.fromtimestamp(now)
    if m.group("mon") and m.group("mon")[:3].lower() in _MONTHS:
        try:
            cand = base.replace(month=_MONTHS[m.group("mon")[:3].lower()], day=int(m.group("day")), hour=h,
                                minute=mi, second=0, microsecond=0)
        except ValueError:
            return None
        if cand.timestamp() < now - 60:
            cand = cand.replace(year=cand.year + 1)
        return cand.timestamp()
    cand = base.replace(hour=h, minute=mi, second=0, microsecond=0)
    if cand.timestamp() <= now:
        cand += timedelta(days=1)
    return cand.timestamp()


def fmt_time(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "later"
    now = time.time() if now is None else now
    d, today = datetime.fromtimestamp(ts), datetime.fromtimestamp(now)
    hm = d.strftime("%I:%M%p").lstrip("0").lower().replace(":00", "")
    if d.date() == today.date():
        return hm
    if d.date() == (today + timedelta(days=1)).date():
        return f"tomorrow {hm}"
    return d.strftime("%a ") + hm


class UsageWindow:
    """The current 5-hour window: {"start", "reset", "source", "warmed_at", "limit"}."""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.state = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.state = {}

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(str(self.path) + ".tmp")
            tmp.write_text(json.dumps(self.state, indent=1))
            tmp.replace(self.path)
        except OSError:
            pass

    def active(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        r = self.state.get("reset")
        return bool(r) and now < float(r)

    def set_reset(self, reset: float, source: str):
        """A known reset time (Claude Code's resetsAt, or a limit message)."""
        reset = float(reset)
        if abs(float(self.state.get("reset") or 0) - reset) < 1 and self.state.get("source") == source:
            return False
        self.state.update(start=reset - WINDOW_S, reset=reset, source=source)
        self.save()
        return True

    def on_rate_limit(self, info: dict) -> bool:
        if (info.get("rate_limit_type") or "five_hour") != "five_hour" or not info.get("resets_at"):
            return False
        changed = self.set_reset(info["resets_at"], "claude")
        u = info.get("utilization")
        if u is not None:            # 10.6: how much of the window is used (the notch widget shows it)
            try:
                u = float(u)
                u = u / 100 if u > 1.5 else u
                u = round(min(max(u, 0.0), 1.0), 4)
            except (TypeError, ValueError):
                u = None
            if u is not None and (self.state.get("utilization") != u or self.state.get("util_reset") != float(info["resets_at"])):
                self.state["utilization"], self.state["util_reset"] = u, float(info["resets_at"])
                self.save()
                changed = True
        if info.get("status") == "rejected":
            self.state["limit"] = {"reset": info["resets_at"], "t": time.time()}
            self.save()
        return changed

    def on_activity(self, t: float | None = None, source: str = "activity") -> bool:
        """A message was sent: if no window is active, one starts now (until Claude reports the real one)."""
        t = time.time() if t is None else t
        if self.active(t):
            return False
        self.state.update(start=t, reset=t + WINDOW_S, source=source)
        if source == "warmup":
            self.state["warmed_at"] = t
        self.save()
        return True

    def public(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        s = self.state
        active = self.active(now)
        return {"active": active, "start": s.get("start") if active else None,
                "reset": s.get("reset") if active else None, "source": s.get("source"),
                "warmed_at": s.get("warmed_at"), "last_reset": s.get("reset") if not active else None,
                "utilization": s.get("utilization") if active and s.get("util_reset") == s.get("reset") else None,
                "warm_error": s.get("warm_error")}     # 11.1b: "signin" = the warm-up failed: login expired
