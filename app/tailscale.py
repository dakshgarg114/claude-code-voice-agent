"""6.5: Tailscale helpers for phone access: find the Mac's Tailscale address, and set up (on the user's
click) an HTTPS address with `tailscale serve`, which the phone's browser needs for the microphone.

Nothing here runs by itself: the phone server asks for the address when it starts in "Tailscale only"
mode, and `setup_https` runs only when the user presses "Set up secure address (Tailscale)" in
Settings. Every function takes a `runner` (subprocess.run-like) so tests use fakes.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess

APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
CGNAT = ipaddress.ip_network("100.64.0.0/10")         # Tailscale's address range
SERVE_TIMEOUT = 25
_URL = re.compile(r"https://[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.ts\.net(?::\d+)?/?")
_ENABLE_LINK = re.compile(r"https://login\.tailscale\.com/\S+")


def cli_path() -> str | None:
    """The tailscale CLI: on PATH (Homebrew / standalone), else inside the Mac app."""
    p = shutil.which("tailscale")
    if p:
        return p
    return APP_CLI if os.path.exists(APP_CLI) else None


def _run(args, runner=None, timeout=8, cli=None):
    """(returncode, combined output). Never raises: a missing CLI or a timeout is a non-zero code."""
    cli = cli or cli_path()
    if not cli:
        return 127, "Tailscale isn't installed (no tailscale command, and no /Applications/Tailscale.app)."
    runner = runner or subprocess.run
    try:
        r = runner([cli, *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        out = e.output or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        err = e.stderr or ""
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        return 124, out + err
    except OSError as e:
        return 126, str(e)


def is_tailscale_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in CGNAT
    except ValueError:
        return False


def interface_ip(ifconfig_text: str | None = None, runner=None) -> str | None:
    """A 100.64/10 IPv4 address on any interface (Tailscale's utun), from `ifconfig`."""
    if ifconfig_text is None:
        try:
            r = (runner or subprocess.run)(["/sbin/ifconfig"], capture_output=True, text=True, timeout=5)
            ifconfig_text = r.stdout or ""
        except (OSError, subprocess.TimeoutExpired):
            return None
    for m in re.finditer(r"\binet (\d+\.\d+\.\d+\.\d+)", ifconfig_text):
        if is_tailscale_ip(m.group(1)):
            return m.group(1)
    return None


def all_ips(ifconfig_text: str | None = None, runner=None) -> list:
    """Every 100.64/10 IPv4 address on the Mac's interfaces (more than one = two Tailscale clients)."""
    if ifconfig_text is None:
        try:
            r = (runner or subprocess.run)(["/sbin/ifconfig"], capture_output=True, text=True, timeout=5)
            ifconfig_text = r.stdout or ""
        except (OSError, subprocess.TimeoutExpired):
            return []
    out = []
    for m in re.finditer(r"\binet (\d+\.\d+\.\d+\.\d+)", ifconfig_text):
        if is_tailscale_ip(m.group(1)) and m.group(1) not in out:
            out.append(m.group(1))
    return out


def routed_ip(route_text: str | None = None, ifconfig_text: str | None = None) -> str | None:
    """The Tailscale address on the interface the Mac sends tailnet traffic through (the route to
    100.100.100.100, Tailscale's own service address). When two Tailscale clients run at once (e.g.
    Tailscale.app and Homebrew's tailscaled), each has its own utun address, but replies to the phone
    all leave through ONE tunnel: the other address accepts connections whose answers are then dropped
    (seen 2026-12: pings to the iPhone from that address were 100% lost). So that's the one to use."""
    try:
        if route_text is None:
            route_text = subprocess.run(["/sbin/route", "-n", "get", "100.100.100.100"], capture_output=True,
                                        text=True, timeout=3).stdout or ""
        m = re.search(r"interface:\s*(\S+)", route_text)
        if not m:
            return None
        if ifconfig_text is None:
            ifconfig_text = subprocess.run(["/sbin/ifconfig", m.group(1)], capture_output=True, text=True,
                                           timeout=3).stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return None
    ips = all_ips(ifconfig_text)
    return ips[0] if ips else None


def ip4(runner=None, cli=None) -> str | None:
    """The Mac's Tailscale IPv4 address (100.x.y.z), or None when Tailscale isn't up. The routed one
    (routed_ip) wins when it can be found: with two Tailscale clients the CLI may name the other one."""
    if runner is None:
        r = routed_ip()
        if r:
            return r
    code, out = _run(["ip", "-4"], runner, timeout=5, cli=cli)
    if code == 0:
        for line in out.split():
            if is_tailscale_ip(line.strip()):
                return line.strip()
    return interface_ip(runner=runner)


def serve_command(port: int, cli: str | None = None) -> list:
    """`tailscale serve --bg <port>`: https://<this Mac>.<tailnet>.ts.net -> http://127.0.0.1:<port>."""
    return [cli or cli_path() or "tailscale", "serve", "--bg", str(int(port))]


def parse_serve_output(text: str) -> dict:
    """{'url': https://….ts.net/ or None, 'enable_link': login.tailscale.com link or None}."""
    url = _URL.search(text or "")
    link = _ENABLE_LINK.search(text or "")
    return {"url": (url.group(0).rstrip("/") + "/") if url else None,
            "enable_link": link.group(0).rstrip(".,)") if link else None}


def dns_name(status_json: str) -> str | None:
    """This Mac's MagicDNS name from `tailscale status --json` (Self.DNSName, trailing dot removed)."""
    try:
        name = (json.loads(status_json).get("Self") or {}).get("DNSName") or ""
    except (ValueError, AttributeError):
        return None
    name = name.rstrip(".")
    return name or None


def setup_https(port: int, runner=None, cli=None) -> dict:
    """Run `tailscale serve --bg <port>` and work out the https URL. Returns
    {'ok', 'url', 'message', 'enable_link', 'command'}. Only called when the user asks."""
    cli = cli or cli_path()
    cmd = serve_command(port, cli)
    if not cli:
        return {"ok": False, "url": None, "enable_link": None, "command": " ".join(cmd),
                "message": "Tailscale isn't installed. Install it from tailscale.com (or the App Store), sign in, "
                           "and install it on your phone too."}
    code, out = _run(cmd[1:], runner, timeout=SERVE_TIMEOUT, cli=cli)
    found = parse_serve_output(out)
    url = found["url"]
    if code == 0 and not url:
        c2, st = _run(["status", "--json"], runner, timeout=5, cli=cli)
        name = dns_name(st) if c2 == 0 else None
        url = f"https://{name}/" if name else None
    if code == 0 and url:
        return {"ok": True, "url": url, "enable_link": None, "command": " ".join(cmd),
                "message": "Secure address ready. Open it on your phone (with Tailscale on) and allow the microphone."}
    if found["enable_link"]:
        msg = ("HTTPS (Serve) isn't enabled for your tailnet yet. Open the link, enable it, then press the "
               "button again.")
    elif "stopped" in out.lower() or "not running" in out.lower() or "logged out" in out.lower():
        msg = "Tailscale isn't connected. Open Tailscale, sign in and connect, then try again."
    elif code == 124:
        msg = "Tailscale didn't answer in time. Check the Tailscale app, then try again."
    else:
        msg = "tailscale serve failed: " + (" ".join(out.split())[:240] or f"exit code {code}")
    return {"ok": False, "url": url, "enable_link": found["enable_link"], "command": " ".join(cmd), "message": msg}
