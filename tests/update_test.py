"""7.3: in-app updates against a LOCAL fake GitHub release server. No GitHub, no /Applications.

  .venv/bin/python tests/update_test.py

Builds small ad-hoc-signed CVA.app bundles (bundle id local.cva) in build/r7-update/, packs them the
way a release does (CVA.app.zip with ditto, CVA.dmg with hdiutil, SHA256SUMS.txt with `shasum -a 256`
lines), serves a fake `releases/latest` JSON (with ETags) and the assets from 127.0.0.1, and installs
into a temporary folder. Checks: semver, the ETag cache, drafts/prereleases, skip, errors (server down,
timeout, rate limit), download progress, checksum mismatch, a missing checksum, the wrong bundle id, a
broken signature, the zip and the DMG, the detached install helper (waits for the app to quit, backups
(last 3), quarantine cleared, restore on failure), the engine flow end to end in a child process that
quits like the app, and CVA Dev refusing to install.
"""
import hashlib
import http.server
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import updater  # noqa: E402

WORK = ROOT / "build" / "r7-update"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)


# ------------------------------------------------------------------------------------------ fixtures
def make_app(dest: Path, version: str, bundle_id: str = "local.cva", sign: bool = True) -> Path:
    app = dest / "CVA.app"
    shutil.rmtree(app, ignore_errors=True)
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": bundle_id, "CFBundleName": "CVA", "CFBundleExecutable": "CVA",
        "CFBundleShortVersionString": version, "CFBundleVersion": "1", "CFBundlePackageType": "APPL"}))
    exe = app / "Contents" / "MacOS" / "CVA"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    (app / "Contents" / "Resources" / "VERSION").write_text(version + "\n")
    if sign:
        subprocess.run(["codesign", "--force", "--deep", "-s", "-", str(app)], check=True, capture_output=True)
    return app


def pack(app: Path, out: Path, dmg: bool = True) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(app), str(out / "CVA.app.zip")], check=True)
    names = ["CVA.app.zip"]
    if dmg:
        src = Path(tempfile.mkdtemp(prefix="cva-dmg-src-"))
        subprocess.run(["ditto", str(app), str(src / "CVA.app")], check=True)
        subprocess.run(["hdiutil", "create", "-quiet", "-volname", "CVA", "-srcfolder", str(src), "-ov",
                        "-format", "UDZO", str(out / "CVA.dmg")], check=True)
        shutil.rmtree(src, ignore_errors=True)
        names.insert(0, "CVA.dmg")
    sums = subprocess.run(["shasum", "-a", "256", *names], cwd=out, check=True, capture_output=True, text=True).stdout
    (out / "SHA256SUMS.txt").write_text(sums)
    return {n: (out / n) for n in names + ["SHA256SUMS.txt"]}


class Fake:
    """The fake GitHub: /repos/o/r/releases/latest and /dl/<set>/<name>."""

    def __init__(self):
        self.release = {}
        self.files = {}          # url path -> Path
        self.etag = '"v1"'
        self.requests = 0
        self.not_modified = 0
        self.mode = "ok"         # ok / 500 / 403 / slow
        self.drop = None         # 9.1: "range" / "norange": the first download of each file breaks halfway
        self.dropped = set()
        self.ranges = 0
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/repos/"):
                    fake.requests += 1
                    if fake.mode == "slow":
                        time.sleep(3)
                    if fake.mode in ("500", "403"):
                        self.send_response(int(fake.mode))
                        self.end_headers()
                        return
                    if self.headers.get("If-None-Match") == fake.etag:
                        fake.not_modified += 1
                        self.send_response(304)
                        self.end_headers()
                        return
                    body = json.dumps(fake.release).encode()
                    self.send_response(200)
                    self.send_header("ETag", fake.etag)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                f = fake.files.get(self.path)
                if not f:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = f.read_bytes()
                rng = self.headers.get("Range")
                if rng and fake.drop != "norange" and rng.startswith("bytes="):
                    fake.ranges += 1
                    start = int(rng[6:].split("-")[0])
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                    self.send_header("Content-Length", str(len(data) - start))
                    self.end_headers()
                    self.wfile.write(data[start:])
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if fake.drop and self.path not in fake.dropped and len(data) > 1024:
                    fake.dropped.add(self.path)          # half the file, then the connection drops
                    self.wfile.write(data[: len(data) // 2])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                for i in range(0, len(data), 1 << 16):
                    self.wfile.write(data[i:i + (1 << 16)])

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.api = self.base + "/repos/o/r/releases/latest"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def publish(self, tag, files: dict, body="## What's new\n\n- Better things", draft=False, prerelease=False, set_name="a"):
        assets = []
        for name, path in files.items():
            url = f"/dl/{set_name}/{name}"
            self.files[url] = path
            assets.append({"name": name, "browser_download_url": self.base + url, "size": path.stat().st_size})
        self.release = {"tag_name": tag, "name": f"CVA {tag.lstrip('v')}", "body": body, "draft": draft,
                        "prerelease": prerelease, "html_url": f"https://github.com/o/r/releases/tag/{tag}",
                        "assets": assets, "published_at": "2026-12-01T00:00:00Z"}
        self.etag = f'"{tag}-{set_name}-{draft}-{prerelease}"'


def new_updater(fake, current="1.3.0", release=True, timeout=2.0):
    d = Path(tempfile.mkdtemp(prefix="cva-upd-"))
    return updater.Updater(current, d / "state.json", d / "cache", release=release, api_url=fake.api, timeout=timeout)


def plist_version(app):
    return plistlib.loads((Path(app) / "Contents" / "Info.plist").read_bytes()).get("CFBundleShortVersionString")


# ------------------------------------------------------------------------------------------ tests
def t_semver():
    cv = updater.compare_versions
    cases = [("1.4.0", "1.3.0", 1), ("v1.4.0", "1.4.0", 0), ("1.10.0", "1.9.9", 1), ("1.4.0-beta.1", "1.4.0", -1),
             ("1.4.0-beta.2", "1.4.0-beta.10", -1), ("1.4.0-alpha", "1.4.0-beta", -1), ("1.4.0-1", "1.4.0-alpha", -1),
             ("2.0", "1.99.99", 1), ("1.4.0+build.5", "1.4.0", 0), ("junk", "1.0.0", -1)]
    bad = [(a, b, want, cv(a, b)) for a, b, want in cases if cv(a, b) != want]
    check("semver comparison (prereleases, numeric parts, v prefix, build metadata)", not bad, bad)
    s = updater.parse_sums("ab" * 32 + "  CVA.dmg\n" + "cd" * 32 + " *CVA.app.zip\nnoise\n")
    check("SHA256SUMS.txt parsing", s == {"CVA.dmg": "ab" * 32, "CVA.app.zip": "cd" * 32}, s)


def t_check(fake, good):
    fake.publish("v1.4.0", good)
    u = new_updater(fake)
    st = u.check()
    check("check: 1.4.0 is available to 1.3.0, with notes, size and installable assets",
          st["available"] and st["latest"] == "1.4.0" and "Better things" in st["notes"] and st["installable"]
          and st["size"] > 0 and not st["error"], st)
    n304 = fake.not_modified
    st2 = u.check()
    check("check: the second check sends If-None-Match and gets 304 (ETag cache), same answer",
          fake.not_modified == n304 + 1 and st2["available"] and st2["latest"] == "1.4.0", fake.not_modified)
    u2 = updater.Updater("1.3.0", u.state_file, u.cache_dir, release=True, api_url=fake.api)
    check("check: the cache survives a restart (state file)", u2.status()["latest"] == "1.4.0" and not u2.due())
    check("check: 'Skip this version' hides it", u.status(skip="1.4.0")["skipped"] and not u.status(skip="1.3.5")["skipped"])
    check("check: up to date when the current version is the same or newer",
          not new_updater(fake, "1.4.0").check()["available"] and not new_updater(fake, "1.5.0").check()["available"])
    fake.publish("v1.5.0-beta.1", good, prerelease=True)
    pre = new_updater(fake).check()
    fake.publish("v1.5.0", good, draft=True)
    dr = new_updater(fake).check()
    check("check: prereleases and drafts never count", not pre["available"] and not dr["available"], (pre["latest"], dr["latest"]))
    fake.publish("v1.4.0", good)
    for mode, word in (("500", "500"), ("403", "rate limit")):
        fake.mode = mode
        st = new_updater(fake).check()
        check(f"check: GitHub answering {mode} gives a clear error", word in (st["error"] or "") and not st["available"], st["error"])
    fake.mode = "slow"
    t0 = time.time()
    st = new_updater(fake, timeout=1.0).check()
    check("check: a slow server times out quickly with an error", st["error"] and time.time() - t0 < 2.5, (st["error"], time.time() - t0))
    fake.mode = "ok"
    dead = updater.Updater("1.3.0", Path(tempfile.mkdtemp()) / "s.json", Path(tempfile.mkdtemp()), release=True,
                           api_url="http://127.0.0.1:9/repos/o/r/releases/latest", timeout=1)
    st = dead.check()
    check("check: no network gives 'Couldn't reach GitHub', no crash", "Couldn't reach GitHub" in (st["error"] or ""), st["error"])


def t_download(fake, good, dmg_only, badsum, wrongid, broken):
    fake.publish("v1.4.0", good)
    u = new_updater(fake)
    u.check()
    seen = []
    archive = u.download(lambda ph, f, d, t: seen.append((ph, f)))
    fr = [f for ph, f in seen if ph == "downloading"]
    check("download: CVA.app.zip preferred, progress reported up to 100%, checksum verified",
          archive.name == "CVA.app.zip" and fr and fr[-1] == 1.0 and ("verifying", 1.0) in seen
          and updater.sha256_file(archive) == hashlib.sha256(good["CVA.app.zip"].read_bytes()).hexdigest(), seen[-3:])
    app = u.stage(archive)
    check("stage: unpacked from the zip, bundle id + version + signature checked", plist_version(app) == "1.4.0", app)
    fake.publish("v1.4.0", dmg_only, set_name="dmg")
    u = new_updater(fake)
    u.check()
    archive = u.download()
    app = u.stage(archive)
    mounted = subprocess.run(["hdiutil", "info"], capture_output=True, text=True).stdout
    check("download: a DMG-only release works (mounted read-only, app copied out, unmounted)",
          archive.name == "CVA.dmg" and plist_version(app) == "1.4.0" and "cva-update-mnt-" not in mounted, archive)
    fake.publish("v1.4.0", badsum, set_name="bad")
    u = new_updater(fake)
    u.check()
    try:
        u.download()
        err = None
    except updater.UpdateError as e:
        err = str(e)
    left = list((u.cache_dir / "download-1.4.0").glob("*"))
    check("download: a checksum mismatch aborts and deletes the download", err and "SHA-256" in err and not left, (err, left))
    nosum = {k: v for k, v in good.items()}
    tmp = Path(tempfile.mkdtemp())
    (tmp / "SHA256SUMS.txt").write_text("00" * 32 + "  something-else.zip\n")
    nosum["SHA256SUMS.txt"] = tmp / "SHA256SUMS.txt"
    fake.publish("v1.4.0", nosum, set_name="nosum")
    u = new_updater(fake)
    u.check()
    try:
        u.download()
        err = None
    except updater.UpdateError as e:
        err = str(e)
    check("download: no checksum for the asset: refused", err and "no checksum" in err, err)
    nos = {k: v for k, v in good.items() if k != "SHA256SUMS.txt"}
    fake.publish("v1.4.0", nos, set_name="nosums")
    u = new_updater(fake)
    st = u.check()
    check("check: a release without SHA256SUMS.txt is not installable", st["available"] and not st["installable"], st)
    for files, word, label, sn in ((wrongid, "not CVA", "the wrong bundle id", "wrong"),
                                   (broken, "signature", "a broken code signature", "broken")):
        fake.publish("v1.4.0", files, set_name=sn)
        u = new_updater(fake)
        u.check()
        try:
            u.stage(u.download())
            err = None
        except updater.UpdateError as e:
            err = str(e)
        check(f"stage: {label} is refused", err and word in err, err)
    fake.publish("v1.4.0", good)


def t_retry(fake, good):
    """9.1: a download that drops halfway is retried (resumed with Range when the server allows it);
    a progress callback that raises (BrokenPipeError) doesn't fail the update."""
    os.environ["CVA_UPDATE_RETRY_WAIT"] = "0.1"
    updater.RETRY_WAIT = 0.1
    want = hashlib.sha256(good["CVA.app.zip"].read_bytes()).hexdigest()
    for mode, label in (("range", "resumed with a Range request"), ("norange", "started again (no resume support)")):
        fake.publish("v1.4.0", good, set_name=f"drop-{mode}")
        fake.drop, fake.dropped, fake.ranges = mode, set(), 0
        u = new_updater(fake)
        u.check()
        logs = []
        u.log = lambda m: logs.append(m)
        try:
            archive, err = u.download(), None
        except updater.UpdateError as e:
            archive, err = None, str(e)
        ok = archive is not None and updater.sha256_file(archive) == want
        check(f"retry: a download that drops halfway is {label} and verifies",
              ok and any("attempt 1 failed" in m for m in logs) and (fake.ranges >= 1) == (mode == "range"),
              (err, logs[-3:], fake.ranges))
    fake.drop = None

    def boom(*a):
        raise BrokenPipeError(32, "Broken pipe")
    fake.publish("v1.4.0", good, set_name="pipe")
    u = new_updater(fake)
    u.check()
    logs = []
    u.log = lambda m: logs.append(m)
    try:
        app, err = u.stage(u.download(boom), boom), None
    except Exception as e:
        app, err = None, f"{type(e).__name__}: {e}"
    check("retry: a progress callback raising BrokenPipeError doesn't stop download/unpack/check",
          app is not None and plist_version(app) == "1.4.0" and any("progress callback failed" in m for m in logs),
          (err, logs[-2:]))
    fake.publish("v1.4.0", good)


def wait_for(cond, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.2)
    return False


def t_install(fake, good):
    fake.publish("v1.4.0", good)
    u = new_updater(fake)
    u.check()
    new = u.stage(u.download())
    subprocess.run(["xattr", "-w", "com.apple.quarantine", "0081;00000000;Test;", str(new)], check=True)
    inst = Path(tempfile.mkdtemp(prefix="cva-install-"))
    target = make_app(inst, "1.3.0")
    backups = inst / "backups"
    backups.mkdir()
    for i in range(4):
        (backups / f"CVA-1.0.{i}-2026010{i}-000000.app").mkdir()
        time.sleep(0.05)
    data = inst / "Application Support" / "CVA"
    data.mkdir(parents=True)
    (data / "settings.json").write_text('{"keep": true}')
    app_proc = subprocess.Popen(["sleep", "60"])          # stands in for the running CVA
    log = inst / "updater.log"
    u.install(new, target, app_proc.pid, open_after=False, backups=backups, log=log)
    time.sleep(1.5)
    check("install: nothing is replaced while CVA is still running", plist_version(target) == "1.3.0")
    app_proc.send_signal(signal.SIGTERM)
    app_proc.wait()
    done = wait_for(lambda: log.exists() and "update: done" in log.read_text(), 30)
    bks = sorted(p.name for p in backups.iterdir())
    q = subprocess.run(["xattr", "-p", "com.apple.quarantine", str(target)], capture_output=True).returncode
    sig = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(target)], capture_output=True).returncode
    check("install: after CVA quits the helper swaps in 1.4.0 (ditto, signature intact, quarantine cleared)",
          done and plist_version(target) == "1.4.0" and q != 0 and sig == 0, log.read_text()[-400:] if log.exists() else "no log")
    check("install: the old app is backed up and only the last 3 backups are kept",
          len(bks) == 3 and any(b.startswith("CVA-1.3.0-") for b in bks), bks)
    check("install: user data untouched", (data / "settings.json").read_text() == '{"keep": true}')
    # a failed copy puts the old app back: the "new app" vanishes before the helper copies it
    target2 = make_app(Path(tempfile.mkdtemp(prefix="cva-install2-")), "1.3.0")
    gone = Path(tempfile.mkdtemp()) / "Missing.app"
    log2 = target2.parent / "u.log"
    u.install(gone, target2, 999999, open_after=False, backups=target2.parent / "bk", log=log2)
    wait_for(lambda: log2.exists() and "cancelled" in log2.read_text(), 15)
    check("install: a missing new app cancels the update and leaves the old one", plist_version(target2) == "1.3.0"
          and "cancelled" in log2.read_text(), log2.read_text()[-200:])


CHILD = r"""
import os, sys, time, json
sys.path.insert(0, os.path.join(sys.argv[1], "app")); sys.path.insert(0, sys.argv[1])
import engine as E
events = []
eng = E.Engine(lambda ev: events.append(ev))
st0 = eng.update_status()
st = eng.update_check()
def quit_hook():
    print("QUIT " + json.dumps({"st0": st0, "st": st, "phases": [e["update"]["job"]["phase"] for e in events if e.get("type") == "update"]}), flush=True)
    os._exit(0)
eng.quit_hook = quit_hook
print("START " + json.dumps(eng.update_start()), flush=True)
time.sleep(60)
print("NO QUIT", [e for e in events if e.get("type") == "update"][-1:], flush=True)
os._exit(1)
"""


DEV_CHILD = r"""
import asyncio, os, sys, json
sys.path.insert(0, os.path.join(sys.argv[1], "app")); sys.path.insert(0, sys.argv[1])
import engine as E
from app_tools import build_app_server
from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge
e = E.Engine(lambda ev: None)
e.update_check()
out = {"start": e.update_start(), "st": e.update_status()}
async def tools():
    b = SdkMcpBridge("app", build_app_server(e)[0]["instance"])
    await b.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
    await b.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    r = {}
    for i, name in enumerate(("check_for_updates", "update_app")):
        res = await b.handle({"jsonrpc": "2.0", "id": 10 + i, "method": "tools/call", "params": {"name": name, "arguments": {}}})
        r[name] = " ".join(c.get("text", "") for c in res["result"]["content"])
    await b.aclose()
    return r
out["tools"] = asyncio.run(tools())
print(json.dumps(out), flush=True)
os._exit(0)
"""


PIPE_CHILD = r"""
import os, sys, time, json
sys.path.insert(0, os.path.join(sys.argv[1], "app")); sys.path.insert(0, sys.argv[1])
out = sys.argv[3]
import safeio
time.sleep(0.5)                      # the parent has closed the read ends of our stdout/stderr by now
moved = safeio.install(sys.argv[2])
import engine as E
events = []
eng = E.Engine(lambda ev: events.append(ev))
st = eng.update_check()
def quit_hook():
    open(out, "w").write(json.dumps({"moved": moved, "phases": [e["update"]["job"]["phase"] for e in events if e.get("type") == "update"]}))
    os._exit(0)
eng.quit_hook = quit_hook
eng.update_start()
time.sleep(60)
open(out, "w").write(json.dumps({"moved": moved, "error": [e["update"]["job"] for e in events if e.get("type") == "update"][-1:]}))
os._exit(1)
"""


def t_closed_stdout(fake, good):
    """9.1: CVA started from a pipe that has since closed (Terminal, a script): stdout/stderr go to the
    log, prints can't raise BrokenPipeError, and the update runs to the quit with every step logged."""
    fake.publish("v1.4.0", good, set_name="closed")
    inst = Path(tempfile.mkdtemp(prefix="cva-install-p-"))
    target = make_app(inst, "1.3.0")
    data = Path(tempfile.mkdtemp(prefix="cva-upd-data-"))
    applog, out = inst / "CVA.log", inst / "result.json"
    env = {**os.environ, "VOICE_AGENT_DATA_DIR": str(data), "VOICE_AGENT_TEST_MUTE": "1", "VOICE_AGENT_RELEASE": "0",
           "CVA_UPDATE_API": fake.api, "CVA_UPDATE_TARGET": str(target), "CVA_UPDATE_NO_OPEN": "1",
           "CVA_UPDATE_BACKUPS": str(inst / "backups"), "CVA_UPDATE_LOG": str(inst / "updater.log")}
    script = Path(tempfile.mkdtemp()) / "pipe_child.py"
    script.write_text(PIPE_CHILD)
    p = subprocess.Popen([sys.executable, str(script), str(ROOT), str(applog), str(out)], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdout.close()
    p.stderr.close()               # nobody reads the child's output any more: writes would hit EPIPE
    try:
        p.wait(timeout=180)
    except subprocess.TimeoutExpired:
        p.kill()
    info = json.loads(out.read_text()) if out.exists() else {}
    text = applog.read_text() if applog.exists() else ""
    check("closed stdout: stdio moved to the log and the update reached the quit (no Broken pipe)",
          p.returncode == 0 and info.get("moved") == [1, 2] and "installing" in info.get("phases", []), (p.returncode, info))
    steps = ("update: check:", "update: start:", "update: download:", "update: verify:", "update: unpack:",
             "update: check app:", "update: swap:", "update: installing 1.4.0, quitting")
    check("closed stdout: every update step is in the log", all(s_ in text for s_ in steps),
          [s_ for s_ in steps if s_ not in text])
    log = inst / "updater.log"
    wait_for(lambda: log.exists() and "update: done" in log.read_text(), 30)
    check("closed stdout: the helper then swapped the app", plist_version(target) == "1.4.0")
    fake.publish("v1.4.0", good)


def t_engine(fake, good):
    fake.publish("v1.4.0", good)
    inst = Path(tempfile.mkdtemp(prefix="cva-install-e-"))
    target = make_app(inst, "1.3.0")
    data = Path(tempfile.mkdtemp(prefix="cva-upd-data-"))
    env = {**os.environ, "VOICE_AGENT_DATA_DIR": str(data), "VOICE_AGENT_TEST_MUTE": "1", "VOICE_AGENT_RELEASE": "0",
           "CVA_UPDATE_API": fake.api, "CVA_UPDATE_TARGET": str(target), "CVA_UPDATE_NO_OPEN": "1",
           "CVA_UPDATE_BACKUPS": str(inst / "backups"), "CVA_UPDATE_LOG": str(inst / "updater.log")}
    script = Path(tempfile.mkdtemp()) / "child.py"
    script.write_text(CHILD)
    p = subprocess.run([sys.executable, str(script), str(ROOT)], env=env, capture_output=True, text=True, timeout=180)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("QUIT ")), None)
    info = json.loads(line[5:]) if line else {}
    log = inst / "updater.log"
    done = wait_for(lambda: log.exists() and "update: done" in log.read_text(), 30)
    phases = info.get("phases", [])
    check("engine: check -> Update -> download/verify/unpack/check/install events -> the app quits",
          bool(line) and info["st"]["available"] and info["st"]["can_install"]
          and all(ph in phases for ph in ("downloading", "verifying", "checking", "installing")),
          (p.stdout[-300:], p.stderr[-500:]))
    check("engine: after the app quit, the helper installed 1.4.0 into the (temporary) install folder",
          done and plist_version(target) == "1.4.0", log.read_text()[-300:] if log.exists() else "no log")
    check("engine: the old app went to the backups folder", any((inst / "backups").glob("CVA-1.3.0-*.app")))
    check("engine: downloads stayed in the test's data dir (no real ~/Library/Caches/CVA* folders used)",
          (data / "update-cache").is_dir() and not (Path.home() / "Library" / "Caches" / "CVA Dev" / "updates").exists())
    # CVA Dev: no target, so Update explains how dev builds update
    env2 = {k: v for k, v in env.items() if k not in ("CVA_UPDATE_TARGET",)}
    code = DEV_CHILD
    p = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env2, capture_output=True, text=True, timeout=120)
    try:
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        r = {}
    tl = (r or {}).get("tools") or {}
    check("voice tools: check_for_updates reports the new version and what's new; update_app in CVA Dev explains",
          "is available" in tl.get("check_for_updates", "") and "Better things" in tl.get("check_for_updates", "")
          and "from source" in tl.get("update_app", ""), tl)
    check("engine: CVA Dev doesn't install; it explains that dev builds update from source",
          r and not r["start"]["ok"] and "from source" in r["start"]["error"] and not r["st"]["can_install"]
          and "from source" in (r["st"]["dev_note"] or ""), (p.stdout[-300:], p.stderr[-300:]))


def main():
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    t0 = time.time()
    good = pack(make_app(WORK / "src-good", "1.4.0"), WORK / "good")
    dmg_only = {k: v for k, v in pack(make_app(WORK / "src-good2", "1.4.0"), WORK / "dmgonly").items() if k != "CVA.app.zip"}
    (WORK / "badsum").mkdir()
    shutil.copy(good["CVA.app.zip"], WORK / "badsum" / "CVA.app.zip")
    (WORK / "badsum" / "SHA256SUMS.txt").write_text("ab" * 32 + "  CVA.app.zip\n")
    bad = {"CVA.app.zip": WORK / "badsum" / "CVA.app.zip", "SHA256SUMS.txt": WORK / "badsum" / "SHA256SUMS.txt"}
    wrongid = {k: v for k, v in pack(make_app(WORK / "src-wrong", "1.4.0", bundle_id="com.example.other"), WORK / "wrongid", dmg=False).items()}
    br = make_app(WORK / "src-broken", "1.4.0")
    (br / "Contents" / "Resources" / "VERSION").write_text("tampered\n")        # after signing
    broken = pack(br, WORK / "broken", dmg=False)
    print(f"fixtures built in {time.time() - t0:.1f} s ({WORK.relative_to(ROOT)})", flush=True)
    fake = Fake()
    t_semver()
    t_check(fake, good)
    t_download(fake, good, dmg_only, bad, wrongid, broken)
    t_install(fake, good)
    t_retry(fake, good)
    t_closed_stdout(fake, good)
    t_engine(fake, good)
    bad_ = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad_)}/{len(RESULTS)} passed ({time.time() - t0:.0f} s)", flush=True)
    return 1 if bad_ else 0


if __name__ == "__main__":
    sys.exit(main())
