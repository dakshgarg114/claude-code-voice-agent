"""Phone connectivity fixes (2026-12): logging, stream recovery, speech on slow links, compression,
retries. Fast, offline, no phone/mic/speakers (CI-safe). The long measurements are in phone_soak.py.

  .venv/bin/python tests/phone_link_test.py [group ...]
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phone_test import SSE, TOKEN, FakeApi, FakeEngine, req  # noqa: E402

import web_server  # noqa: E402
from web_server import PhoneServer  # noqa: E402

RESULTS = []
LOG = []
_real_log = web_server._log


def _capture(msg):
    LOG.append(msg)
    _real_log(msg)


web_server._log = _capture
COOKIE = f"va_phone={TOKEN}"


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


def wait_for(cond, timeout=5.0):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


def start():
    eng = FakeEngine()
    srv = PhoneServer(FakeApi(eng), eng)
    assert srv.start(0)
    return eng, srv


def logs(sub):
    return [m for m in LOG if sub in m]


def t_logging():
    eng, srv = start()
    try:
        port = srv.port
        LOG.clear()
        for _ in range(3):
            req(port, "GET", "/", headers={})
        check("refused requests are logged once a minute per address",
              len(logs("refused GET /")) == 1, logs("refused"))
        ev = SSE(port, "/events", COOKIE)
        check("stream open is logged", wait_for(lambda: logs("+ events stream from 127.0.0.1")), LOG[-3:])
        ev.close()
        check("stream close is logged with how long it lasted",
              wait_for(lambda: logs("- events stream from 127.0.0.1")), LOG[-3:])

        def slow():
            time.sleep(1.2)
            return {}
        srv.api.get_state = slow
        req(port, "POST", "/rpc", '{"method": "get_state", "args": []}',
            {"Content-Type": "application/json", "Cookie": COOKIE})
        check("slow requests are logged", bool(logs("rpc get_state took")) and bool(logs("slow request: POST /rpc")),
              LOG[-3:])

        def boom():
            raise RuntimeError("kaput")
        srv.api.get_state = boom
        req(port, "POST", "/rpc", '{"method": "get_state", "args": []}',
            {"Content-Type": "application/json", "Cookie": COOKIE})
        check("rpc exceptions are logged", bool(logs("rpc get_state failed: RuntimeError: kaput")), LOG[-3:])
    finally:
        srv.stop()


def t_tailscale():
    import tailscale
    route = "   route to: 100.100.100.100\ndestination: 100.64.0.0\n  interface: utun5\n      flags: <UP,DONE>\n"
    utun5 = "utun5: flags=8051<UP,POINTOPOINT,RUNNING> mtu 1280\n\tinet 100.77.127.121 --> 100.77.127.121 netmask 0xffffffff\n"
    check("routed_ip: the address on the interface tailnet traffic leaves through",
          tailscale.routed_ip(route, utun5) == "100.77.127.121")
    check("routed_ip: None when the route isn't through Tailscale",
          tailscale.routed_ip("  interface: en0\n", "en0: flags\n\tinet 192.168.1.78 netmask\n") is None)
    both = ("utun0: flags\n\tinet 100.94.20.40 --> 100.94.20.40\nen0: flags\n\tinet 192.168.1.78\n" + utun5)
    check("all_ips lists every Tailscale address", tailscale.all_ips(both) == ["100.94.20.40", "100.77.127.121"])
    eng = FakeEngine()
    eng.settings["phone_network"] = "tailscale"
    srv = PhoneServer(FakeApi(eng), eng)
    srv.ts_ip, srv._ts_all = "100.77.127.121", ["100.94.20.40", "100.77.127.121"]
    note = srv.info()["note"] or ""
    check("Settings warns when two Tailscale clients run", "Two Tailscale clients" in note and "100.77.127.121" in note,
          note)
    srv._ts_all = ["100.77.127.121"]
    check("no warning with one", "Two Tailscale" not in (srv.info()["note"] or ""))


GROUPS = {"logging": t_logging, "tailscale": t_tailscale}


def main():
    names = sys.argv[1:] or list(GROUPS)
    for n in names:
        print(f"== {n}", flush=True)
        GROUPS[n]()
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed" + (f"; FAILED: {bad}" if bad else ""))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
