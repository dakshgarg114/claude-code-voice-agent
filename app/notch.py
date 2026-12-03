"""10.6: "Show CVA in the notch". A small borderless, non-activating, click-through panel hugging the notch of
the built-in display: the CVA icon on the left (with moving waveform lines while CVA listens in voice mode,
dimmed otherwise) and a thin ring on the right with Claude plan usage (0-100% of the 5-hour window, from
Claude Code's rate_limit_event). Hovering shows "Usage 42% · resets 7:30pm".

Only on Macs with a notch: a screen whose safeAreaInsets.top > 0 (or with auxiliaryTopLeftArea) is the
notched built-in display. Follows display changes and hides when that display is off (lid closed).
Lightweight: the animation timer runs only while listening; hover uses mouse-moved monitors (no events,
no work). All AppKit calls run on the main thread.

VOICE_AGENT_FAKE_NOTCH=1 (testing on a Mac without a notch): pretend the main screen has a 200 x 32 notch.
"""

import math
import os
import time

EAR = 46            # width of each side part next to the notch
FAKE_NOTCH = (200.0, 32.0)


# ------------------------------------------------------------------ geometry (pure, testable)

def notch_geometry(screen_frame, safe_top, left_area=None, right_area=None):
    """-> (notch_x, notch_y, notch_w, notch_h) in screen coordinates, or None without a notch.
    screen_frame/left_area/right_area are (x, y, w, h) tuples."""
    if not safe_top or safe_top <= 0:
        return None
    x, y, w, h = screen_frame
    if left_area and right_area and left_area[2] > 0 and right_area[2] > 0:
        nx0 = left_area[0] + left_area[2]
        nx1 = right_area[0]
    else:
        nx0, nx1 = x + w / 2 - FAKE_NOTCH[0] / 2, x + w / 2 + FAKE_NOTCH[0] / 2
    if nx1 <= nx0:
        return None
    return (nx0, y + h - safe_top, nx1 - nx0, safe_top)


def widget_frame(notch):
    """The panel's frame: the notch plus one ear on each side."""
    nx, ny, nw, nh = notch
    return (nx - EAR, ny, nw + 2 * EAR, nh)


def _rect(r):
    return (r.origin.x, r.origin.y, r.size.width, r.size.height)


def find_notch():
    """(screen, notch geometry) of the notched built-in display, or (None, None)."""
    try:
        from AppKit import NSScreen
        screens = list(NSScreen.screens() or [])
    except Exception:
        return None, None
    for s in screens:
        try:
            top = float(s.safeAreaInsets().top) if hasattr(s, "safeAreaInsets") else 0.0
            la = _rect(s.auxiliaryTopLeftArea()) if hasattr(s, "auxiliaryTopLeftArea") else None
            ra = _rect(s.auxiliaryTopRightArea()) if hasattr(s, "auxiliaryTopRightArea") else None
        except Exception:
            continue
        if top <= 0 and la and la[2] > 0:
            top = la[3]
        g = notch_geometry(_rect(s.frame()), top, la, ra)
        if g:
            return s, g
    if os.environ.get("VOICE_AGENT_FAKE_NOTCH") == "1" and screens:
        s = NSScreen.mainScreen() or screens[0]
        return s, notch_geometry(_rect(s.frame()), FAKE_NOTCH[1])
    return None, None


def has_notch() -> bool:
    return find_notch()[1] is not None


def has_notch_safe() -> bool:
    try:
        return has_notch()
    except Exception:
        return False


def usage_text(window: dict | None, now: float | None = None) -> str:
    """Hover text: "Usage 42% · resets 7:30pm" (or what's known so far)."""
    import usage
    w = window or {}
    u = w.get("utilization")
    reset = w.get("reset")
    if u is None and not reset:
        return "Usage: no data yet (it shows after Claude's next reply)"
    parts = [f"Usage {round(u * 100)}%" if u is not None else "Usage ?"]
    if reset:
        parts.append(f"resets {usage.fmt_time(reset, now)}")
    return " · ".join(parts)


def on_main(fn):
    """Run fn on the main thread (AppKit)."""
    try:
        from Foundation import NSThread
        if NSThread.isMainThread():
            fn()
            return
        from PyObjCTools import AppHelper
        AppHelper.callAfter(fn)
    except Exception:
        import traceback
        traceback.print_exc()


# ------------------------------------------------------------------ the view and the panel

_VIEW_CLASS = None


def _view_class():
    """The NSView subclass (defined once per process, on first use)."""
    global _VIEW_CLASS
    if _VIEW_CLASS is not None:
        return _VIEW_CLASS
    import objc
    from AppKit import NSBezierPath, NSColor, NSView, NSCompositingOperationSourceOver, NSMakeRect

    class CVANotchView(NSView):
        def initWithFrame_(self, frame):
            self = objc.super(CVANotchView, self).initWithFrame_(frame)
            if self is None:
                return None
            self.icon = None
            self.listening = False
            self.level = 0.0
            self.usage = None          # 0..1 or None
            self.phase = 0.0
            self.notch_w = 0.0
            return self

        def isFlipped(self):
            return False

        def drawRect_(self, rect):
            b = self.bounds()
            w, h = b.size.width, b.size.height
            # black shape: the notch plus its ears, square on top, rounded at the bottom
            NSColor.blackColor().setFill()
            r = min(9.0, h / 2.5)
            p = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(0, 0, w, h), r, r)
            p.fill()
            NSBezierPath.fillRect_(NSMakeRect(0, h - r, w, r))
            mid = h / 2
            # left ear: the icon, then the waveform lines
            s = min(18.0, h - 10)
            ix = 8.0
            if self.icon is not None:
                self.icon.drawInRect_fromRect_operation_fraction_(
                    NSMakeRect(ix, mid - s / 2, s, s), NSMakeRect(0, 0, 0, 0), NSCompositingOperationSourceOver,
                    1.0 if self.listening else 0.45)
            bx = ix + s + 4
            color = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.45, 0.85, 0.72, 1.0 if self.listening else 0.35)
            color.setFill()
            for i in range(5):
                if self.listening:
                    amp = 0.35 + 0.65 * abs(math.sin(self.phase * 2.2 + i * 1.3))
                    amp = min(1.0, amp * (0.55 + min(self.level * 6, 1.0) * 0.6))
                else:
                    amp = 0.18
                bh = max(2.0, (h - 16) * amp)
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(bx + i * 3.6, mid - bh / 2, 2.2, bh), 1.1, 1.1).fill()
            # right ear: the usage ring
            cx, rr = w - EAR / 2, min(7.0, h / 2 - 6)
            track = NSBezierPath.bezierPath()
            track.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_((cx, mid), rr, 0, 360)
            track.setLineWidth_(2.4)
            NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.18).setStroke()
            track.stroke()
            if self.usage is not None:
                u = max(0.0, min(1.0, float(self.usage)))
                col = (NSColor.colorWithCalibratedRed_green_blue_alpha_(0.45, 0.85, 0.72, 1) if u < 0.7 else
                       NSColor.colorWithCalibratedRed_green_blue_alpha_(0.95, 0.75, 0.3, 1) if u < 0.9 else
                       NSColor.colorWithCalibratedRed_green_blue_alpha_(0.95, 0.45, 0.4, 1))
                arc = NSBezierPath.bezierPath()
                arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_clockwise_(
                    (cx, mid), rr, 90, 90 - 360 * u, True)
                arc.setLineWidth_(2.4)
                col.setStroke()
                arc.stroke()

    _VIEW_CLASS = CVANotchView
    return CVANotchView


class NotchWidget:
    """Owns the panel. engine: for usage (engine.usage_window) and state. All public methods are thread-safe."""

    def __init__(self, engine, icon_path=None):
        self.engine = engine
        self.icon_path = icon_path
        self.enabled = False
        self.panel = self.view = self.tip = self.tip_label = None
        self.timer = None
        self.monitors = []
        self.observer = None
        self.state = "idle"
        self.level = 0.0
        self.hover = False
        self.visible = False

    # ---- public (any thread)

    def set_enabled(self, on: bool):
        self.enabled = bool(on)
        on_main(self._apply)

    def on_event(self, ev: dict):
        t = ev.get("type")
        if not self.enabled or t not in ("status", "level", "usage_window", "usage", "mode"):
            return
        if t == "status":
            self.state = ev.get("state") or "idle"
            on_main(self._refresh)
        elif t == "level":
            self.level = float(ev.get("value") or 0)
        else:
            on_main(self._refresh)

    def info(self) -> dict:
        return {"supported": has_notch(), "enabled": self.enabled, "visible": self.visible}

    # ---- main thread

    def _listening(self) -> bool:
        eng = self.engine
        typing = False
        try:
            typing = bool(eng.typing())
        except Exception:
            pass
        return not typing and self.state in ("listening", "hearing", "transcribing")

    def _usage(self) -> dict:
        try:
            return self.engine.usage_window.public()
        except Exception:
            return {}

    def _apply(self):
        if self.enabled:
            self._ensure()
            self._place()
        else:
            self._teardown()

    def _ensure(self):
        if self.panel is not None:
            return
        from AppKit import (NSBackingStoreBuffered, NSColor, NSImage, NSMakeRect, NSNotificationCenter,
                            NSPanel, NSWindowCollectionBehaviorCanJoinAllSpaces,
                            NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowCollectionBehaviorIgnoresCycle,
                            NSWindowCollectionBehaviorStationary, NSWindowStyleMaskBorderless,
                            NSWindowStyleMaskNonactivatingPanel, NSMainMenuWindowLevel)
        style = NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
        p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 10, 10), style,
                                                                        NSBackingStoreBuffered, False)
        p.setLevel_(NSMainMenuWindowLevel + 2)
        p.setOpaque_(False)
        p.setBackgroundColor_(NSColor.clearColor())
        p.setHasShadow_(False)
        p.setIgnoresMouseEvents_(True)          # click-through
        p.setHidesOnDeactivate_(False)
        p.setFloatingPanel_(True)
        p.setBecomesKeyOnlyIfNeeded_(True)
        p.setReleasedWhenClosed_(False)
        p.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary
                                 | NSWindowCollectionBehaviorIgnoresCycle | NSWindowCollectionBehaviorFullScreenAuxiliary)
        v = _view_class().alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        if self.icon_path:
            img = NSImage.alloc().initWithContentsOfFile_(str(self.icon_path))
            v.icon = img
        p.setContentView_(v)
        self.panel, self.view = p, v
        # the hover tip
        from AppKit import NSTextField, NSFont
        t = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(NSMakeRect(0, 0, 240, 24), style,
                                                                        NSBackingStoreBuffered, False)
        t.setLevel_(NSMainMenuWindowLevel + 2)
        t.setOpaque_(False)
        t.setBackgroundColor_(NSColor.colorWithCalibratedWhite_alpha_(0.08, 0.94))
        t.setIgnoresMouseEvents_(True)
        t.setHasShadow_(True)
        t.setReleasedWhenClosed_(False)
        t.setCollectionBehavior_(p.collectionBehavior())
        lab = NSTextField.labelWithString_("")
        lab.setTextColor_(NSColor.whiteColor())
        lab.setFont_(NSFont.systemFontOfSize_(12))
        t.contentView().addSubview_(lab)
        self.tip, self.tip_label = t, lab
        # display changes (a monitor plugged in, the lid closed, resolution changed)
        from AppKit import NSApplicationDidChangeScreenParametersNotification
        self.observer = NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            NSApplicationDidChangeScreenParametersNotification, None, None, lambda note: self._place())
        self._watch_mouse()

    def _watch_mouse(self):
        from AppKit import NSEvent, NSEventMaskMouseMoved
        try:
            self.monitors.append(NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                NSEventMaskMouseMoved, lambda e: self._mouse()))
            self.monitors.append(NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                NSEventMaskMouseMoved, lambda e: (self._mouse(), e)[1]))
        except Exception:
            pass

    def _mouse(self):
        if not self.visible or self.panel is None:
            return
        from AppKit import NSEvent
        m = NSEvent.mouseLocation()
        f = self.panel.frame()
        inside = (f.origin.x - 2 <= m.x <= f.origin.x + f.size.width + 2 and
                  f.origin.y - 2 <= m.y <= f.origin.y + f.size.height + 2)
        if inside != self.hover:
            self.hover = inside
            self._show_tip(inside)

    def _show_tip(self, on: bool):
        if self.tip is None:
            return
        if not on:
            self.tip.orderOut_(None)
            return
        from AppKit import NSMakeRect
        self.tip_label.setStringValue_(usage_text(self._usage()))
        self.tip_label.sizeToFit()
        lw, lh = self.tip_label.frame().size.width, self.tip_label.frame().size.height
        w, h = lw + 20, lh + 10
        f = self.panel.frame()
        x = f.origin.x + f.size.width / 2 - w / 2
        self.tip.setFrame_display_(NSMakeRect(x, f.origin.y - h - 6, w, h), True)
        self.tip_label.setFrameOrigin_((10, 5))
        self.tip.contentView().setWantsLayer_(True)
        self.tip.contentView().layer().setCornerRadius_(7)
        self.tip.orderFrontRegardless()

    def _place(self):
        if not self.enabled or self.panel is None:
            return
        from AppKit import NSMakeRect
        _screen, g = find_notch()
        if g is None:                 # no notched display right now (lid closed, or no notch): hide
            self.panel.orderOut_(None)
            self._show_tip(False)
            self.visible = False
            self._timer(False)
            return
        x, y, w, h = widget_frame(g)
        self.panel.setFrame_display_(NSMakeRect(x, y, w, h), True)
        self.view.setFrame_(NSMakeRect(0, 0, w, h))
        self.view.notch_w = g[2]
        self.panel.orderFrontRegardless()
        self.visible = True
        self._refresh()

    def _refresh(self):
        if self.view is None or not self.visible:
            return
        self.view.listening = self._listening()
        self.view.usage = self._usage().get("utilization")
        self._timer(self.view.listening)
        self.view.setNeedsDisplay_(True)
        if self.hover:
            self._show_tip(True)

    def _timer(self, on: bool):
        from Foundation import NSTimer
        if on and self.timer is None:
            self.timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(1 / 15, True, lambda t: self._tick())
        elif not on and self.timer is not None:
            self.timer.invalidate()
            self.timer = None

    def _tick(self):
        if self.view is None:
            return
        self.view.phase = time.monotonic() * 3
        self.view.level = self.level
        self.view.setNeedsDisplay_(True)

    def _teardown(self):
        self._timer(False)
        if self.panel is not None:
            self.panel.orderOut_(None)
        if self.tip is not None:
            self.tip.orderOut_(None)
        from AppKit import NSEvent, NSNotificationCenter
        for m in self.monitors:
            try:
                NSEvent.removeMonitor_(m)
            except Exception:
                pass
        self.monitors = []
        if self.observer is not None:
            NSNotificationCenter.defaultCenter().removeObserver_(self.observer)
            self.observer = None
        self.panel = self.view = self.tip = self.tip_label = None
        self.visible = False
        self.hover = False


def render_png(path, listening=True, usage=0.42, icon_path=None, notch_w=200.0, h=32.0, scale=2):
    """Draw the widget into a PNG (no window): for tests and visual checks."""
    from AppKit import NSBitmapImageRep, NSImage, NSMakeRect, NSPNGFileType
    w = notch_w + 2 * EAR
    v = _view_class().alloc().initWithFrame_(NSMakeRect(0, 0, w, h))
    if icon_path:
        v.icon = NSImage.alloc().initWithContentsOfFile_(str(icon_path))
    v.listening, v.usage, v.phase, v.level, v.notch_w = listening, usage, 1.0, 0.1, notch_w
    rep = v.bitmapImageRepForCachingDisplayInRect_(v.bounds())
    v.cacheDisplayInRect_toBitmapImageRep_(v.bounds(), rep)
    data = rep.representationUsingType_properties_(NSPNGFileType, None)
    data.writeToFile_atomically_(str(path), True)
    return path
