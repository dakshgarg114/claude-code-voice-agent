"""6.8: Screen control. When Settings > Permissions & Security > Screen control is on, the orchestrator
gets tools to see and use the Mac's screen (app_tools.screen_tools):

  screenshot(display?, window_id?, app?)   an image Claude can see (downscaled to <= 1568 px)
  click(x, y, button?, double?)            in the LAST screenshot's image coordinates
  move(x, y), scroll(x, y, dy, dx?)        same coordinates
  type_text(text), press_keys("cmd+s")     keyboard
  list_windows(), focus_app(name)

Coordinates: a screenshot covers a rectangle of the global desktop in points (a display, or a
window). The image Claude sees has W x H pixels, so (ix, iy) maps to
    rect.x + ix * rect.w / W,  rect.y + iy * rect.h / H
which is correct on Retina displays (2 pixels per point, plus our downscaling) and on any display in a
multi-monitor layout (global coordinates; the main display's top-left is 0,0, others can be negative).

Safety (checked here, enforced by the tool handlers, which ask the user with a popup):
- a click on, or typing into, a password field (AXSecureTextField) needs the user's OK;
- a click on something that looks like a payment or purchase confirmation needs the user's OK, and so
  does typing something that looks like a card number;
- macOS security prompts (password / Touch ID sheets, privacy prompts, Gatekeeper) ignore synthetic
  clicks by design: those are never clicked, the user is alerted instead; after any click on a dialog,
  if it is still there unchanged the result says the click may have been ignored.

The backend does the I/O: QuartzBackend uses `screencapture`, Quartz (CGWindowList, CGEvent,
CGPreflightScreenCaptureAccess), the Accessibility C API through ctypes (AXIsProcessTrusted, element at a
point) and AppKit (activate an app). Tests use a fake backend: nothing here runs on its own.
"""

from __future__ import annotations

import base64
import ctypes
import os
import re
import subprocess
import tempfile
import time

MAX_EDGE = 1568                 # longest image side sent to Claude
SCREEN_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
ACCESSIBILITY_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
# processes that show macOS security prompts; they ignore synthetic (CGEvent) clicks on purpose
SECURE_OWNERS = {"securityagent", "coreautha", "usernotificationcenter", "universalaccessauthwarn",
                 "coreservicesuiagent", "localauthenticationremoteservice", "authenticationservicesagent",
                 "tccd"}
PAYMENT = re.compile(r"\b(pay(ment)?|purchase|buy( now)?|place (your )?order|check ?out|confirm (payment|purchase|order)|"
                     r"subscribe|apple pay|send money|transfer( funds)?|donate|complete order)\b", re.I)
CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")

KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
    ".": 47, "tab": 48, "space": 49, "`": 50, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111, "home": 115, "pageup": 116, "forwarddelete": 117, "end": 119, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
}
MODIFIERS = {"cmd": 0x100000, "command": 0x100000, "shift": 0x20000, "alt": 0x80000, "option": 0x80000,
             "opt": 0x80000, "ctrl": 0x40000, "control": 0x40000, "fn": 0x800000}


class ScreenError(Exception):
    pass


def parse_keys(combo: str) -> tuple[int, int, str]:
    """"cmd+shift+t" -> (keycode, modifier flags, normalised text)."""
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*", str(combo or "").strip()) if p.strip()]
    if not parts:
        raise ScreenError("no keys given")
    flags = 0
    for m in parts[:-1]:
        if m not in MODIFIERS:
            raise ScreenError(f"unknown modifier {m!r} (use cmd, shift, option, ctrl, fn)")
        flags |= MODIFIERS[m]
    key = {"⏎": "return", "spacebar": "space", "esc": "escape", "arrowleft": "left", "arrowright": "right",
           "arrowup": "up", "arrowdown": "down", "del": "delete", "plus": "=", "minus": "-"}.get(parts[-1], parts[-1])
    if key not in KEYCODES:
        raise ScreenError(f"unknown key {parts[-1]!r}")
    return KEYCODES[key], flags, "+".join(parts[:-1] + [key])


# ---------------------------------------------------------------- the logic (backend-independent)


class ScreenControl:
    def __init__(self, backend=None):
        self.backend = backend or QuartzBackend()
        self.last = None            # {"rect": (x, y, w, h) in points, "w": px, "h": px, "window": id | None}
        self.log: list[str] = []    # readable record of every action (also shown as tool cards)

    # -- permissions
    def permissions(self) -> dict:
        return self.backend.permissions()

    # -- seeing
    def displays(self) -> list:
        return self.backend.displays()

    def list_windows(self) -> list:
        return self.backend.windows()

    def screenshot(self, display: int | None = None, window_id: int | None = None, app: str | None = None) -> dict:
        perms = self.backend.permissions()
        if perms.get("screen_recording") is False:
            raise ScreenError("Screen Recording permission is off for CVA. Ask the user to turn it on: Settings > "
                              "Permissions & Security > Screen control > Open Screen Recording settings.")
        wins = None
        if app and window_id is None:
            wins = self.backend.windows()
            match = [w for w in wins if app.lower() in (w.get("app") or "").lower() and w.get("layer", 0) == 0]
            if not match:
                raise ScreenError(f"No window of {app!r} is on screen.")
            window_id = match[0]["id"]
        if window_id is not None:
            wins = wins or self.backend.windows()
            win = next((w for w in wins if w["id"] == int(window_id)), None)
            if win is None:
                raise ScreenError(f"No window {window_id} on screen (list_windows shows them).")
            rect = tuple(win["bounds"])
            png = self.backend.capture_window(int(window_id))
            what = f"window {window_id} ({win.get('app')}: {win.get('title') or 'untitled'})"
        else:
            ds = self.backend.displays()
            i = int(display or 0)
            if not 0 <= i < len(ds):
                raise ScreenError(f"There are {len(ds)} display(s): use display 0..{len(ds) - 1}.")
            rect = tuple(ds[i]["bounds"])
            png = self.backend.capture_rect(rect)
            what = f"display {i}" + (" (main)" if i == 0 else "")
        data, w, h, mime = self.backend.downscale(png, MAX_EDGE)
        self.last = {"rect": rect, "w": w, "h": h, "window": window_id}
        self._log(f"Screenshot of {what}")
        n = len(self.backend.displays())
        text = (f"Screenshot of {what}: {w}x{h} px. Give click/move/scroll coordinates in this image's pixels "
                f"(0,0 = top left). {n} display(s) connected.")
        return {"data": base64.b64encode(data).decode(), "mime": mime, "w": w, "h": h, "text": text}

    # -- coordinates
    def to_global(self, x: float, y: float) -> tuple[float, float]:
        if not self.last:
            raise ScreenError("Take a screenshot first: coordinates are in the last screenshot's pixels.")
        rx, ry, rw, rh = self.last["rect"]
        w, h = self.last["w"], self.last["h"]
        if not (0 <= x <= w and 0 <= y <= h):
            raise ScreenError(f"({x:g}, {y:g}) is outside the last screenshot ({w}x{h}).")
        return rx + x * rw / w, ry + y * rh / h

    # -- safety
    def check_click(self, gx: float, gy: float) -> dict:
        """What's at a global point and whether clicking it needs the user: {'risk': None | 'password' |
        'payment' | 'secure_prompt', 'reason', 'element', 'window'}."""
        el = self.backend.element_at(gx, gy) or {}
        win = self.backend.window_at(gx, gy) or {}
        owner = (win.get("app") or el.get("app") or "").lower().replace(" ", "")
        if owner in SECURE_OWNERS:
            return {"risk": "secure_prompt", "element": el, "window": win,
                    "reason": f"This is a macOS security prompt ({win.get('app') or el.get('app')}); it ignores "
                              "synthetic clicks, so the user has to click it."}
        if el.get("role") == "AXSecureTextField" or el.get("subrole") == "AXSecureTextField":
            return {"risk": "password", "element": el, "window": win, "reason": "a password field"}
        label = " ".join(str(el.get(k) or "") for k in ("title", "description", "value", "help"))
        if (el.get("role") in ("AXButton", "AXLink", "AXMenuItem", "AXRadioButton", "AXCheckBox", None, "")
                and PAYMENT.search(label)):
            return {"risk": "payment", "element": el, "window": win,
                    "reason": f"what looks like a payment or purchase button ({label.strip()[:60]})"}
        return {"risk": None, "element": el, "window": win, "reason": ""}

    def check_typing(self, text: str) -> dict:
        el = self.backend.focused_element() or {}
        if el.get("role") == "AXSecureTextField" or el.get("subrole") == "AXSecureTextField":
            return {"risk": "password", "reason": "the focused field is a password field", "element": el}
        if CARD.search(text or ""):
            return {"risk": "payment", "reason": "the text looks like a card number", "element": el}
        return {"risk": None, "reason": "", "element": el}

    # -- acting
    def click(self, x, y, button="left", double=False) -> dict:
        gx, gy = self.to_global(float(x), float(y))
        before = self.backend.window_at(gx, gy)
        self.backend.click(gx, gy, button, bool(double))
        self._log(f"{'Double-' if double else ''}{button} click at ({x:g}, {y:g}) → screen ({gx:.0f}, {gy:.0f})")
        note = ""
        if before and (before.get("layer", 0) != 0 or (before.get("bounds") or [0, 0, 9999, 9999])[2] < 700):
            time.sleep(self.backend.settle_s)
            after = self.backend.window_at(gx, gy)
            if after and after.get("id") == before.get("id") and after.get("bounds") == before.get("bounds"):
                note = (" The dialog under the click is still there, unchanged: macOS may have ignored the "
                        "synthetic click. Take a screenshot to check; if it's still there, ask the user to click it.")
        return {"x": gx, "y": gy, "note": note}

    def move(self, x, y) -> dict:
        gx, gy = self.to_global(float(x), float(y))
        self.backend.move(gx, gy)
        self._log(f"Move the pointer to ({x:g}, {y:g})")
        return {"x": gx, "y": gy}

    def scroll(self, x, y, dy, dx=0) -> dict:
        gx, gy = self.to_global(float(x), float(y))
        self.backend.scroll(gx, gy, int(dy), int(dx or 0))
        self._log(f"Scroll {'down' if int(dy) < 0 else 'up'} {abs(int(dy))} at ({x:g}, {y:g})")
        return {"x": gx, "y": gy}

    def type_text(self, text: str) -> dict:
        self.backend.type_text(str(text))
        self._log(f"Type {len(str(text))} characters")
        return {"chars": len(str(text))}

    def press_keys(self, combo: str) -> dict:
        code, flags, norm = parse_keys(combo)
        self.backend.press(code, flags)
        self._log(f"Press {norm}")
        return {"keys": norm}

    def focus_app(self, name: str) -> dict:
        ok = self.backend.activate(str(name))
        if not ok:
            raise ScreenError(f"{name!r} isn't running (or has no window to bring forward).")
        self._log(f"Bring {name} to the front")
        return {"app": name}

    def _log(self, s: str):
        self.log.append(s)
        del self.log[:-200]


# ---------------------------------------------------------------- the real backend (macOS)


class _AX:
    """The Accessibility C API through ctypes (pyobjc's ApplicationServices wrapper isn't installed)."""
    UTF8 = 0x08000100

    def __init__(self):
        hi = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        vp = ctypes.c_void_p
        hi.AXIsProcessTrusted.restype = ctypes.c_bool
        hi.AXUIElementCreateSystemWide.restype = vp
        hi.AXUIElementCopyElementAtPosition.argtypes = [vp, ctypes.c_float, ctypes.c_float, ctypes.POINTER(vp)]
        hi.AXUIElementCopyElementAtPosition.restype = ctypes.c_int32
        hi.AXUIElementCopyAttributeValue.argtypes = [vp, vp, ctypes.POINTER(vp)]
        hi.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
        hi.AXUIElementGetPid.argtypes = [vp, ctypes.POINTER(ctypes.c_int32)]
        cf.CFStringCreateWithCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = vp
        cf.CFGetTypeID.argtypes = [vp]
        cf.CFGetTypeID.restype = ctypes.c_ulong
        cf.CFStringGetTypeID.restype = ctypes.c_ulong
        cf.CFStringGetCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [vp]
        self.hi, self.cf = hi, cf
        self.system = hi.AXUIElementCreateSystemWide()

    def trusted(self) -> bool:
        return bool(self.hi.AXIsProcessTrusted())

    def _cfstr(self, s):
        return self.cf.CFStringCreateWithCString(None, s.encode(), self.UTF8)

    def _attr(self, el, name):
        out = ctypes.c_void_p()
        key = self._cfstr(name)
        try:
            if self.hi.AXUIElementCopyAttributeValue(el, key, ctypes.byref(out)) != 0 or not out.value:
                return None
            return out.value
        finally:
            self.cf.CFRelease(key)

    def _string(self, ref):
        if not ref:
            return None
        try:
            if self.cf.CFGetTypeID(ref) != self.cf.CFStringGetTypeID():
                return None
            buf = ctypes.create_string_buffer(2048)
            return buf.value.decode("utf-8", "replace") if self.cf.CFStringGetCString(ref, buf, 2048, self.UTF8) else None
        finally:
            self.cf.CFRelease(ref)

    def describe(self, el) -> dict:
        d = {k: self._string(self._attr(el, "AX" + k.capitalize())) for k in ("role", "subrole", "title", "description", "value", "help")}
        win = self._attr(el, "AXWindow")
        if win:
            d["window_title"] = self._string(self._attr(win, "AXTitle"))
            self.cf.CFRelease(win)
        pid = ctypes.c_int32()
        if self.hi.AXUIElementGetPid(el, ctypes.byref(pid)) == 0:
            d["pid"] = pid.value
        return d

    def element_at(self, x, y) -> dict | None:
        el = ctypes.c_void_p()
        if self.hi.AXUIElementCopyElementAtPosition(self.system, float(x), float(y), ctypes.byref(el)) != 0 or not el.value:
            return None
        try:
            return self.describe(el.value)
        finally:
            self.cf.CFRelease(el.value)

    def focused(self) -> dict | None:
        el = self._attr(self.system, "AXFocusedUIElement")
        if not el:
            return None
        try:
            return self.describe(el)
        finally:
            self.cf.CFRelease(el)


class QuartzBackend:
    settle_s = 0.7

    def __init__(self):
        self._ax = None

    def ax(self):
        if self._ax is None:
            self._ax = _AX()
        return self._ax

    def permissions(self) -> dict:
        """Read-only checks: neither call shows a permission prompt."""
        out = {"screen_recording": None, "accessibility": None}
        try:
            import Quartz
            out["screen_recording"] = bool(Quartz.CGPreflightScreenCaptureAccess())
        except Exception:
            pass
        try:
            out["accessibility"] = self.ax().trusted()
        except Exception:
            pass
        return out

    def displays(self) -> list:
        import Quartz
        main = Quartz.CGMainDisplayID()
        err, ids, n = Quartz.CGGetActiveDisplayList(16, None, None)
        ids = sorted(list(ids or [])[:n], key=lambda d: d != main)
        out = []
        for d in ids:
            b = Quartz.CGDisplayBounds(d)
            px = Quartz.CGDisplayPixelsWide(d)
            out.append({"id": int(d), "bounds": [b.origin.x, b.origin.y, b.size.width, b.size.height],
                        "scale": (px / b.size.width) if b.size.width else 1.0, "main": d == main})
        return out

    def windows(self) -> list:
        import Quartz
        opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        out = []
        for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
            b = w.get("kCGWindowBounds") or {}
            out.append({"id": int(w.get("kCGWindowNumber", 0)), "app": str(w.get("kCGWindowOwnerName") or ""),
                        "title": str(w.get("kCGWindowName") or ""), "layer": int(w.get("kCGWindowLayer", 0)),
                        "bounds": [float(b.get("X", 0)), float(b.get("Y", 0)), float(b.get("Width", 0)), float(b.get("Height", 0))]})
        return out

    def window_at(self, x, y) -> dict | None:
        for w in self.windows():         # front to back
            bx, by, bw, bh = w["bounds"]
            if bx <= x < bx + bw and by <= y < by + bh and w["layer"] < 1000 and bw > 1 and bh > 1:
                return w
        return None

    def _capture(self, args) -> bytes:
        fd, path = tempfile.mkstemp(suffix=".png", prefix="cva-shot-")
        os.close(fd)
        try:
            r = subprocess.run(["/usr/sbin/screencapture", "-x", *args, "-t", "png", path], capture_output=True, timeout=15)
            if r.returncode != 0 or not os.path.getsize(path):
                raise ScreenError("screencapture failed: " + (r.stderr or b"").decode("utf-8", "replace")[:200])
            with open(path, "rb") as f:
                return f.read()
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def capture_rect(self, rect) -> bytes:
        x, y, w, h = rect
        return self._capture(["-R", f"{x:.0f},{y:.0f},{w:.0f},{h:.0f}"])

    def capture_window(self, wid: int) -> bytes:
        return self._capture(["-o", "-l", str(int(wid))])

    @staticmethod
    def downscale(png: bytes, max_edge: int) -> tuple[bytes, int, int, str]:
        return downscale(png, max_edge)

    def element_at(self, x, y):
        try:
            return self.ax().element_at(x, y)
        except Exception:
            return None

    def focused_element(self):
        try:
            return self.ax().focused()
        except Exception:
            return None

    # -- events (CGEvent, posted at the HID level)
    def _post(self, ev):
        import Quartz
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def move(self, x, y):
        import Quartz
        self._post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft))

    def click(self, x, y, button="left", double=False):
        import Quartz
        right = str(button).lower().startswith("r")
        down = Quartz.kCGEventRightMouseDown if right else Quartz.kCGEventLeftMouseDown
        up = Quartz.kCGEventRightMouseUp if right else Quartz.kCGEventLeftMouseUp
        btn = Quartz.kCGMouseButtonRight if right else Quartz.kCGMouseButtonLeft
        self.move(x, y)
        time.sleep(0.03)
        for n in ((1, 2) if double else (1,)):
            for kind in (down, up):
                ev = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), btn)
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, n)
                self._post(ev)
                time.sleep(0.02)

    def scroll(self, x, y, dy, dx=0):
        import Quartz
        self.move(x, y)
        ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, int(dy), int(dx))
        self._post(ev)

    def type_text(self, text):
        import Quartz
        units = text.encode("utf-16-le")
        for i in range(0, len(units), 40):          # 20 UTF-16 units per event
            chunk = units[i:i + 40].decode("utf-16-le", "ignore")
            for down in (True, False):
                ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                Quartz.CGEventKeyboardSetUnicodeString(ev, len(chunk.encode("utf-16-le")) // 2, chunk)
                self._post(ev)
            time.sleep(0.01)

    def press(self, code, flags):
        import Quartz
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, int(code), down)
            Quartz.CGEventSetFlags(ev, int(flags))
            self._post(ev)
            time.sleep(0.02)

    def activate(self, name) -> bool:
        from AppKit import NSWorkspace
        n = name.lower()
        apps = [a for a in NSWorkspace.sharedWorkspace().runningApplications()
                if (a.localizedName() or "").lower() == n] or \
               [a for a in NSWorkspace.sharedWorkspace().runningApplications() if n in (a.localizedName() or "").lower()]
        for a in apps:
            if a.activationPolicy() == 0:           # regular app with a Dock icon
                return bool(a.activateWithOptions_(1 << 1))
        return False


def downscale(png: bytes, max_edge: int = MAX_EDGE) -> tuple[bytes, int, int, str]:
    """Image bytes -> (JPEG bytes, width, height, mime), the longest side at most max_edge. Quartz only."""
    import Quartz
    from Foundation import NSData, NSMutableData
    src = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(png, len(png)), None)
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None) if src else None
    if img is None:
        raise ScreenError("could not read the screenshot")
    w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    s = min(1.0, max_edge / float(max(w, h)))
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    ctx = Quartz.CGBitmapContextCreate(None, nw, nh, 8, 0, Quartz.CGColorSpaceCreateDeviceRGB(),
                                       Quartz.kCGImageAlphaNoneSkipLast)
    Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationHigh)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, nw, nh), img)
    out = Quartz.CGBitmapContextCreateImage(ctx)
    data = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
    Quartz.CGImageDestinationAddImage(dest, out, {Quartz.kCGImageDestinationLossyCompressionQuality: 0.8})
    if not Quartz.CGImageDestinationFinalize(dest):
        raise ScreenError("could not encode the screenshot")
    return bytes(data), nw, nh, "image/jpeg"


def open_pane(which: str) -> bool:
    url = {"screen": SCREEN_PANE, "screen_recording": SCREEN_PANE, "accessibility": ACCESSIBILITY_PANE}.get(which)
    if not url:
        return False
    subprocess.Popen(["/usr/bin/open", url])
    return True


SCREEN_PROMPT = """\
# Screen control (on)
You can see and use this Mac's screen with the mcp__app__ screen tools: screenshot (a display, a window or \
an app), list_windows, focus_app, click / move / scroll (coordinates in the LAST screenshot's image pixels), \
type_text and press_keys ("cmd+s"). Always take a fresh screenshot before clicking, and check the result \
with another screenshot. Say briefly what you're about to do.
- When the user says "check my screen" (or "what's on my screen"), take a screenshot and describe in a \
sentence or two what matters (a dialog, an error, what the front app is doing).
- A helper or builder may be stuck on a dialog (a permission prompt, "allow", "trust this folder", a \
confirmation). If a helper seems stuck or the user asks, look at the screen, say what the dialog is, and \
approve it only if it is clearly what the user wanted (the helper's own task); otherwise ask the user.
- Never type passwords, and never click payment or purchase confirmations: the tools ask the user first \
and you should ask out loud too. macOS security prompts (password or Touch ID sheets, privacy prompts) \
ignore synthetic clicks: tell the user to click those themselves.
"""
