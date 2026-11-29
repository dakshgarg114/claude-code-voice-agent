"""4.7: scheduled tasks and reminders.

Claude turns natural times ("at 5", "every weekday at 9", "tomorrow morning") into structured data,
so this module only stores and runs explicit times:
  - one-shot: "at" = a Unix time
  - recurring: "cron" = a standard 5-field cron expression (minute hour day-of-month month day-of-week),
    in the Mac's local time

Kept in <data dir>/schedules.json; they run only while the app is open (Engine._schedule_tick). Items:
  {"id", "kind": "reminder" | "task", "text", "name", "at", "cron", "agent_type", "notify", "paused",
   "next", "last", "done", "created", "runs"}
"""

import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

MISSED_GRACE = 120          # seconds late before a run counts as missed (the app was closed)
_DOW = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
_MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                    "nov", "dec"], start=1)}
_DAYNAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


# ---------------------------------------------------------------- cron

def _field(spec: str, lo: int, hi: int, names: dict | None = None) -> set[int]:
    out = set()
    for part in spec.lower().split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty cron field")
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = int(s)
            if step < 1:
                raise ValueError("bad step")
        if part in ("*", "?"):
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            a, b = _val(x, names), _val(y, names)
        else:
            a = _val(part, names)
            b = hi if step > 1 else a
        if a < lo or b > hi or a > b:
            raise ValueError(f"cron value out of range: {part}")
        out.update(range(a, b + 1, step))
    return out


def _val(x: str, names) -> int:
    x = x.strip()
    if names and x[:3] in names:
        return names[x[:3]]
    return int(x)


class Cron:
    def __init__(self, expr: str):
        parts = (expr or "").split()
        if len(parts) != 5:
            raise ValueError("A cron expression has 5 fields: minute hour day-of-month month day-of-week.")
        self.expr = " ".join(parts)
        self.minutes = _field(parts[0], 0, 59)
        self.hours = _field(parts[1], 0, 23)
        self.doms = _field(parts[2], 1, 31)
        self.months = _field(parts[3], 1, 12, _MON)
        dows = _field(parts[4], 0, 7, _DOW)
        self.dows = {0 if d == 7 else d for d in dows}
        self.dom_any = parts[2] in ("*", "?")
        self.dow_any = parts[4] in ("*", "?")

    def _day_ok(self, d: datetime) -> bool:
        if d.month not in self.months:
            return False
        dom_ok = d.day in self.doms
        dow_ok = (d.isoweekday() % 7) in self.dows
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any:
            return dow_ok
        if self.dow_any:
            return dom_ok
        return dom_ok or dow_ok          # standard cron: either one

    def next_after(self, ts: float) -> float | None:
        start = datetime.fromtimestamp(ts).replace(second=0, microsecond=0) + timedelta(minutes=1)
        day = start.replace(hour=0, minute=0)
        hours, minutes = sorted(self.hours), sorted(self.minutes)
        for _ in range(366 * 5):
            if self._day_ok(day):
                for h in hours:
                    for m in minutes:
                        cand = day.replace(hour=h, minute=m)
                        if cand >= start:
                            return cand.timestamp()
            day += timedelta(days=1)
        return None


def describe_cron(expr: str) -> str:
    """'every weekday at 9:00' for the common shapes, else the expression itself."""
    try:
        c = Cron(expr)
    except ValueError:
        return expr
    p = c.expr.split()
    if len(c.minutes) == 1 and len(c.hours) == 1 and p[3] == "*":
        at = _hm(next(iter(c.hours)), next(iter(c.minutes)))
        if c.dom_any and c.dow_any:
            return f"every day at {at}"
        if c.dom_any and c.dows == {1, 2, 3, 4, 5}:
            return f"weekdays at {at}"
        if c.dom_any and c.dows == {0, 6}:
            return f"weekends at {at}"
        if c.dom_any:
            return "every " + ", ".join(_DAYNAMES[d] for d in sorted(c.dows)) + f" at {at}"
        if c.dow_any and len(c.doms) == 1:
            return f"on day {next(iter(c.doms))} of every month at {at}"
    if p[0].startswith("*/") and p[1:] == ["*", "*", "*", "*"]:
        return f"every {p[0][2:]} minutes"
    if p[0].isdigit() and p[1:] == ["*", "*", "*", "*"]:
        return f"every hour at :{int(p[0]):02d}"
    return f"cron {c.expr}"


def _hm(h: int, m: int) -> str:
    return datetime(2000, 1, 1, h, m).strftime("%I:%M%p").lstrip("0").lower().replace(":00", "")


def fmt_when(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "never"
    now = time.time() if now is None else now
    d, today = datetime.fromtimestamp(ts), datetime.fromtimestamp(now)
    hm = d.strftime("%I:%M%p").lstrip("0").lower().replace(":00", "")
    if d.date() == today.date():
        return f"today {hm}"
    if d.date() == (today + timedelta(days=1)).date():
        return f"tomorrow {hm}"
    if abs((d.date() - today.date()).days) < 7:
        return d.strftime("%A ") + hm
    return d.strftime("%a %b %-d ") + hm


def parse_at(value, now: float | None = None) -> float:
    """A one-shot time: a Unix time, or ISO 8601 local time ("2026-11-29T17:00", "2026-11-29 17:00")."""
    now = time.time() if now is None else now
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value or "").strip()
    if not s:
        raise ValueError("No time given.")
    if re.fullmatch(r"\d{9,11}(\.\d+)?", s):
        return float(s)
    s = s.replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        try:
            t = datetime.strptime(s, "%H:%M")
        except ValueError:
            raise ValueError(f"Use ISO 8601 local time like 2026-11-29T17:00 (got {value!r}).")
        base = datetime.fromtimestamp(now)
        d = base.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        if d.timestamp() <= now:
            d += timedelta(days=1)
    return d.timestamp()


# ---------------------------------------------------------------- store

class Schedules:
    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            data = json.loads(self.path.read_text())
            self.items: list[dict] = data.get("items", []) if isinstance(data, dict) else []
        except (OSError, ValueError):
            self.items = []

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(self.path) + ".tmp")
        tmp.write_text(json.dumps({"items": self.items}, indent=1))
        tmp.replace(self.path)

    def _new_id(self) -> str:
        n = max([int(i["id"][1:]) for i in self.items if re.fullmatch(r"s\d+", i.get("id", ""))] + [0]) + 1
        return f"s{n}"

    def add(self, kind: str, text: str, at=None, cron: str | None = None, in_minutes=None,
            agent_type: str | None = None, notify: bool = False, name: str | None = None,
            now: float | None = None) -> dict:
        now = time.time() if now is None else now
        kind = "task" if str(kind).startswith("task") else "reminder"
        text = (text or "").strip()
        if not text:
            raise ValueError("Say what the " + ("task" if kind == "task" else "reminder") + " is.")
        item = {"id": self._new_id(), "kind": kind, "text": text, "name": (name or "").strip() or None,
                "at": None, "cron": None, "agent_type": agent_type or None, "notify": bool(notify),
                "paused": False, "next": None, "last": None, "done": False, "created": now, "runs": 0}
        self._set_time(item, at=at, cron=cron, in_minutes=in_minutes, now=now)
        self.items.append(item)
        self.save()
        return item

    def _set_time(self, item, at=None, cron=None, in_minutes=None, now=None):
        now = time.time() if now is None else now
        if cron:
            c = Cron(cron)
            item["cron"], item["at"] = c.expr, None
            item["next"] = c.next_after(now)
        elif in_minutes not in (None, ""):
            item["at"], item["cron"] = now + float(in_minutes) * 60, None
            item["next"] = item["at"]
        elif at not in (None, ""):
            ts = parse_at(at, now)
            if ts < now - 60:
                raise ValueError(f"That time ({fmt_when(ts, now)}) is in the past.")
            item["at"], item["cron"], item["next"] = ts, None, ts
        else:
            raise ValueError("Give a time: at (ISO local time), in_minutes, or cron.")
        item["done"] = False

    def get(self, key: str) -> dict | None:
        key = (key or "").strip()
        for i in self.items:
            if i["id"] == key:
                return i
        low = key.lower()
        hits = [i for i in self.items if low and (low in i["text"].lower() or low == (i.get("name") or "").lower())]
        live = [i for i in hits if not i.get("done")]
        return (live or hits or [None])[0]

    def update(self, key: str, changes: dict, now: float | None = None) -> dict:
        item = self.get(key)
        if not item:
            raise ValueError(f"No schedule {key!r}.")
        if "text" in changes and str(changes["text"]).strip():
            item["text"] = str(changes["text"]).strip()
        for k in ("agent_type", "name"):
            if k in changes:
                item[k] = changes[k] or None
        if "notify" in changes:
            item["notify"] = bool(changes["notify"])
        if any(changes.get(k) not in (None, "") for k in ("at", "cron", "in_minutes")):
            self._set_time(item, at=changes.get("at"), cron=changes.get("cron"), in_minutes=changes.get("in_minutes"),
                           now=now)
        if "paused" in changes:
            self.set_paused(item["id"], bool(changes["paused"]), now=now, save=False)
        self.save()
        return item

    def set_paused(self, key: str, paused: bool, now: float | None = None, save: bool = True) -> dict:
        item = self.get(key)
        if not item:
            raise ValueError(f"No schedule {key!r}.")
        now = time.time() if now is None else now
        item["paused"] = bool(paused)
        if not paused and item.get("cron"):             # skip the runs that passed while paused
            item["next"] = Cron(item["cron"]).next_after(now)
        if save:
            self.save()
        return item

    def remove(self, key: str) -> dict:
        item = self.get(key)
        if not item:
            raise ValueError(f"No schedule {key!r}.")
        self.items.remove(item)
        self.save()
        return item

    def due(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        return [i for i in self.items if not i.get("paused") and not i.get("done") and i.get("next")
                and i["next"] <= now]

    def missed(self, now: float | None = None) -> list[dict]:
        """At launch: runs that should have happened while the app was closed."""
        now = time.time() if now is None else now
        return [i for i in self.due(now) if i["next"] < now - MISSED_GRACE]

    def advance(self, item: dict, now: float | None = None, ran: bool = True):
        """After a run (or a skipped missed run): the next time for recurring ones, done for one-shots."""
        now = time.time() if now is None else now
        if ran:
            item["last"] = now
            item["runs"] = int(item.get("runs") or 0) + 1
        if item.get("cron"):
            item["next"] = Cron(item["cron"]).next_after(now)
        else:
            item["next"], item["done"] = None, True
        self.save()

    def public(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        out = []
        for i in sorted(self.items, key=lambda x: (x.get("done", False), x.get("next") or 9e12)):
            out.append({**i, "when": describe_cron(i["cron"]) if i.get("cron") else fmt_when(i.get("at"), now),
                        "next_label": fmt_when(i.get("next"), now) if i.get("next") else
                        ("done" if i.get("done") else "—")})
        return out

    def public_one(self, i: dict) -> str:
        return describe_cron(i["cron"]) if i.get("cron") else fmt_when(i.get("at"))

    def line(self, i: dict, now: float | None = None) -> str:
        p = self.public(now)
        pi = next((x for x in p if x["id"] == i["id"]), i)
        state = "paused" if i.get("paused") else "done" if i.get("done") else f"next {pi.get('next_label')}"
        extra = (f", agent type {i['agent_type']}" if i.get("agent_type") else "") + (", notify" if i.get("notify") else "")
        return f"{i['id']} [{i['kind']}] {i['text'][:80]!r} — {pi.get('when')} ({state}{extra})"
