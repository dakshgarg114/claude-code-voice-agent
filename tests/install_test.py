"""7b: the one-line Terminal installer (install.sh) against a LOCAL fake GitHub. No GitHub, no /Applications.

  .venv/bin/python tests/install_test.py

Every run of install.sh gets a temporary HOME (so backups, caches, logs and "Application Support" are
throwaway), a temporary --dir, CVA_DEFAULT_DIR pointing at a temporary folder (so a run without --dir can't
reach /Applications either) and --no-open. The fake serves `releases/latest`, `releases/tags/vX` and the
assets from 127.0.0.1, plus the `releases/latest/download/...` links used when the API fails. The test app
bundles are tiny ad-hoc-signed CVA.app folders (bundle id local.cva), packed like a release.

Checks: options and errors, the Mac checks, shellcheck (if available), a fresh install (checksum, bundle
checks, quarantine cleared), "already installed", --force, updates with backups (newest 3 kept), --version,
an unknown version, checksum mismatch / wrong bundle id / broken signature / version mismatch / no zip /
prerelease (all leave the installed app alone), the API being down (direct links), the default folder
falling back to ~/Applications, a running CVA that quits (or doesn't), --uninstall (data kept), --purge
(no terminal: refuses; --yes: deletes data, caches and logs but not the workspace), a non-CVA bundle left
alone, and `cat install.sh | bash -s -- ...` like the curl one-liner.
"""
import http.server
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[-400:]) if detail and not ok else ''}", flush=True)


# ------------------------------------------------------------------------------------------ fixtures
def make_app(dest: Path, version: str, bundle_id: str = "local.cva", sign: bool = True,
             exe_body: str = "#!/bin/sh\nexit 0\n", quarantine: bool = False) -> Path:
    app = dest / "CVA.app"
    shutil.rmtree(app, ignore_errors=True)
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": bundle_id, "CFBundleName": "CVA", "CFBundleExecutable": "CVA",
        "CFBundleShortVersionString": version, "CFBundleVersion": "1", "CFBundlePackageType": "APPL"}))
    exe = app / "Contents" / "MacOS" / "CVA"
    exe.write_text(exe_body)
    exe.chmod(0o755)
    (app / "Contents" / "Resources" / "VERSION").write_text(version + "\n")
    if sign:
        subprocess.run(["codesign", "--force", "--deep", "-s", "-", str(app)], check=True, capture_output=True)
    if quarantine:
        subprocess.run(["xattr", "-w", "com.apple.quarantine", "0081;00000000;Safari;", str(app)], check=True)
    return app


def pack(app: Path, out: Path, sums_override: str | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(app), str(out / "CVA.app.zip")], check=True)
    sums = subprocess.run(["shasum", "-a", "256", "CVA.app.zip"], cwd=out, check=True, capture_output=True,
                          text=True).stdout
    if sums_override is not None:
        sums = sums_override
    (out / "SHA256SUMS.txt").write_text(sums)
    return {"CVA.app.zip": out / "CVA.app.zip", "SHA256SUMS.txt": out / "SHA256SUMS.txt"}


class FakeGitHub:
    """/repos/o/r/releases/latest, /repos/o/r/releases/tags/<tag>, /assets/<tag>/<name>,
    /dl/latest/download/<name> and /dl/download/<tag>/<name> (the direct links)."""

    def __init__(self):
        self.releases = {}      # tag -> release dict
        self.files = {}         # (tag, name) -> Path
        self.latest = None
        self.api_mode = "ok"    # ok / 500
        self.hits = []
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                p = self.path
                fake.hits.append(p)
                if p.startswith("/repos/o/r/releases/"):
                    if fake.api_mode == "500":
                        return self.send(500, b'{"message":"Server Error"}')
                    rest = p[len("/repos/o/r/releases/"):]
                    tag = fake.latest if rest == "latest" else (rest[5:] if rest.startswith("tags/") else None)
                    rel = fake.releases.get(tag)
                    if not rel:
                        return self.send(404, b'{"message":"Not Found"}')
                    return self.send(200, json.dumps(rel).encode())
                parts = p.strip("/").split("/")
                key = None
                if parts[:1] == ["assets"] and len(parts) == 3:
                    key = (parts[1], parts[2])
                elif parts[:3] == ["dl", "latest", "download"] and len(parts) == 4:
                    key = (fake.latest, parts[3])
                elif parts[:2] == ["dl", "download"] and len(parts) == 4:
                    key = (parts[2], parts[3])
                f = fake.files.get(key) if key else None
                if not f:
                    return self.send(404, b"Not Found", "text/plain")
                return self.send(200, f.read_bytes(), "application/octet-stream")

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def publish(self, tag, files: dict, latest=True, prerelease=False):
        assets = []
        for name, path in files.items():
            self.files[(tag, name)] = path
            assets.append({"name": name, "label": None, "browser_download_url": f"{self.base}/assets/{tag}/{name}",
                           "size": path.stat().st_size})
        self.releases[tag] = {"tag_name": tag, "name": f"CVA {tag[1:]}", "body": None, "draft": False,
                              "prerelease": prerelease, "assets": assets}
        if latest:
            self.latest = tag


class Env:
    """A throwaway HOME + install folder + default folder for one scenario."""

    def __init__(self, fake: FakeGitHub, work: Path, name: str):
        self.root = work / name
        shutil.rmtree(self.root, ignore_errors=True)
        self.home = self.root / "home"
        self.dir = self.root / "Apps"
        self.default = self.root / "DefaultApps"
        for d in (self.home, self.dir, self.default):
            d.mkdir(parents=True)
        self.fake = fake

    @property
    def app(self):
        return self.dir / "CVA.app"

    @property
    def backups(self):
        return self.home / "Library" / "Caches" / "CVA" / "app-backups"

    def env(self, **extra):
        e = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.home), "TMPDIR": str(self.root) + "/",
             "CVA_API_BASE": self.fake.base + "/repos/o/r/releases", "CVA_DOWNLOAD_BASE": self.fake.base + "/dl",
             "CVA_DEFAULT_DIR": str(self.default), "CVA_QUIT_TIMEOUT": "20", "NO_COLOR": "1"}
        e.update({k: str(v) for k, v in extra.items()})
        return e

    def run(self, *args, use_dir=True, stdin_script=False, env=None, timeout=120):
        args = list(args)
        if use_dir:
            args += ["--dir", str(self.dir)]
        if "--uninstall" not in args and "--no-open" not in args:
            args.append("--no-open")          # never open anything during tests
        e = self.env(**(env or {}))
        assert e["CVA_DEFAULT_DIR"] != "/Applications" and "/Applications" not in args
        if stdin_script:   # like curl ... | bash -s -- args
            cmd = ["/bin/bash", "-s", "--", *args]
            p = subprocess.run(cmd, input=SCRIPT.read_text(), capture_output=True, text=True, env=e,
                               timeout=timeout, start_new_session=True)
        else:
            p = subprocess.run(["/bin/bash", str(SCRIPT), *args], capture_output=True, text=True, env=e,
                               timeout=timeout, stdin=subprocess.DEVNULL, start_new_session=True)
        return p.returncode, p.stdout + p.stderr


def version_of(app: Path):
    try:
        return plistlib.loads((app / "Contents" / "Info.plist").read_bytes()).get("CFBundleShortVersionString")
    except OSError:
        return None


def has_quarantine(app: Path) -> bool:
    out = subprocess.run(["xattr", "-r", str(app)], capture_output=True, text=True).stdout
    return "com.apple.quarantine" in out


def sig_ok(app: Path) -> bool:
    return subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True).returncode == 0


# ------------------------------------------------------------------------------------------- tests
def t_static(fake, work):
    e = Env(fake, work, "static")
    rc, out = e.run("--help", use_dir=False)
    check("--help exits 0 and shows the options", rc == 0 and "--uninstall" in out and "--version" in out, out)
    rc, out = e.run("--bogus", use_dir=False)
    check("an unknown option fails with a hint", rc != 0 and "unknown option: --bogus" in out, out)
    rc, out = e.run("--version", "1.4", use_dir=False)
    check("a malformed --version is refused", rc != 0 and "should look like 1.4.0" in out, out)
    rc, out = e.run("--purge", use_dir=False)
    check("--purge without --uninstall is refused", rc != 0 and "only works together" in out, out)
    rc, out = e.run(env={"CVA_FAKE_ARCH": "x86_64"})
    check("an Intel Mac gets a clear error", rc != 0 and "Apple silicon" in out, out)
    rc, out = e.run(env={"CVA_FAKE_MACOS": "12.7.4"})
    check("macOS 12 gets a clear error", rc != 0 and "macOS 13" in out and "12.7.4" in out, out)
    check("nothing was installed by the failed runs", not e.app.exists() and not any(e.default.iterdir()))
    sc = shutil.which("shellcheck") or str(ROOT / "build" / "r7b" / "sc" / "bin" / "shellcheck")
    if Path(sc).exists():
        p = subprocess.run([sc, "-s", "bash", str(SCRIPT)], capture_output=True, text=True)
        check("shellcheck finds nothing", p.returncode == 0, p.stdout)
    else:
        print("SKIP  shellcheck (not installed)")
    src = SCRIPT.read_text()
    check("no sudo, everything inside functions", "sudo " not in src.replace("never uses sudo", "")
          .replace("uses sudo", "") and src.rstrip().endswith('main "$@"'))


def t_install_update(fake, work, apps):
    e = Env(fake, work, "update")
    fake.api_mode = "ok"
    fake.publish("v1.5.0", apps["1.5.0"])
    # curl downloads aren't quarantined, but the installer clears the flag anyway. To check that, this run's curl
    # quarantines what it saves (like a browser would); ditto passes an archive's flag on to what it unpacks.
    wrap = e.root / "wrapbin"
    wrap.mkdir()
    (wrap / "curl").write_text('#!/bin/bash\nout=""; prev=""\nfor a in "$@"; do [ "$prev" = "-o" ] && out="$a"; '
                               'prev="$a"; done\n/usr/bin/curl "$@" || exit $?\n[ -n "$out" ] && [ -f "$out" ] && '
                               '/usr/bin/xattr -w com.apple.quarantine "0081;00000000;Safari;" "$out"\nexit 0\n')
    (wrap / "curl").chmod(0o755)
    rc, out = e.run(env={"PATH": f"{wrap}:/usr/bin:/bin:/usr/sbin:/sbin"})
    check("fresh install of the latest release", rc == 0 and version_of(e.app) == "1.5.0", out)
    check("the output says what it checked", "SHA-256 matches" in out and "code signature intact" in out, out)
    check("a quarantined download: the installed app has no quarantine flag, signature intact",
          e.app.exists() and not has_quarantine(e.app) and sig_ok(e.app))
    check("no backup for a fresh install", not e.backups.exists() or not any(e.backups.iterdir()))
    check("the temp download folder is gone", not list(e.root.glob("cva-install.*")))
    n_before = len(fake.hits)
    rc, out = e.run()
    downloads = [h for h in fake.hits[n_before:] if h.startswith("/assets/")]
    check("same version again: 'already installed', no download", rc == 0 and "already installed" in out
          and not downloads, out)
    rc, out = e.run("--force")
    check("--force reinstalls and backs up", rc == 0 and version_of(e.app) == "1.5.0"
          and len(list(e.backups.glob("CVA-1.5.0-*.app"))) == 1, out)
    for v in ("1.6.0", "1.7.0", "1.8.0"):
        fake.publish("v" + v, apps[v])
        rc, out = e.run()
        if rc != 0 or version_of(e.app) != v:
            break
    names = sorted(p.name.split("-")[1] for p in e.backups.glob("CVA-*.app"))
    check("three updates in a row: on 1.8.0", rc == 0 and version_of(e.app) == "1.8.0", out)
    check("only the newest 3 backups are kept", names == ["1.5.0", "1.6.0", "1.7.0"], names)
    rc, out = e.run("--version", "1.6.0")
    check("--version installs that release (tags endpoint)", rc == 0 and version_of(e.app) == "1.6.0"
          and "/repos/o/r/releases/tags/v1.6.0" in fake.hits, out)
    rc, out = e.run("--version", "9.9.9")
    check("an unknown version: 'no release', nothing changed", rc != 0 and "no release v9.9.9" in out
          and version_of(e.app) == "1.6.0", out)


def t_bad_downloads(fake, work, apps, bad):
    e = Env(fake, work, "bad")
    fake.api_mode = "ok"
    fake.publish("v1.5.0", apps["1.5.0"])
    rc, out = e.run()
    assert rc == 0, out
    data = e.home / "Library" / "Application Support" / "CVA"
    data.mkdir(parents=True)
    (data / "settings.json").write_text("{}")
    cases = [
        ("checksum mismatch", "v2.0.0", bad["badsum"], "Checksum mismatch"),
        ("wrong bundle id", "v2.0.1", bad["wrongid"], "not CVA (local.cva)"),
        ("broken signature", "v2.0.2", bad["broken"], "signature is broken"),
        ("version doesn't match the release", "v2.0.3", bad["mismatch"], "but the release is 2.0.3"),
        ("no CVA.app.zip in the release", "v2.0.4", {"CVA.dmg": bad["badsum"]["SHA256SUMS.txt"]}, "only have the DMG"),
    ]
    for name, tag, files, expect in cases:
        fake.publish(tag, files)
        rc, out = e.run()
        check(f"{name}: refused, installed app untouched", rc != 0 and expect in out and version_of(e.app) == "1.5.0"
              and sig_ok(e.app), out)
    fake.publish("v2.1.0", apps["2.1.0"], prerelease=True)
    rc, out = e.run()
    check("a prerelease as latest is refused", rc != 0 and "prerelease" in out and version_of(e.app) == "1.5.0", out)
    check("no backups were made by the refused runs", not e.backups.exists() or not any(e.backups.iterdir()))
    check("user data untouched", (data / "settings.json").read_text() == "{}")


def t_api_down(fake, work, apps):
    e = Env(fake, work, "apidown")
    fake.publish("v1.6.0", apps["1.6.0"])
    fake.api_mode = "500"
    rc, out = e.run()
    check("API down: falls back to the direct links and installs", rc == 0 and version_of(e.app) == "1.6.0"
          and "direct download links" in out and "/dl/latest/download/CVA.app.zip" in fake.hits, out)
    fake.publish("v1.5.0", apps["1.5.0"], latest=False)
    rc, out = e.run("--version", "1.5.0")
    check("API down + --version: the tag's direct links", rc == 0 and version_of(e.app) == "1.5.0"
          and "/dl/download/v1.5.0/CVA.app.zip" in fake.hits, out)
    fake.api_mode = "ok"


def t_default_dir(fake, work, apps):
    e = Env(fake, work, "defaultdir")
    fake.publish("v1.5.0", apps["1.5.0"])
    rc, out = e.run(use_dir=False)
    check("no --dir: installs into the default folder", rc == 0 and version_of(e.default / "CVA.app") == "1.5.0", out)
    shutil.rmtree(e.default / "CVA.app")
    e.default.chmod(0o555)
    try:
        rc, out = e.run(use_dir=False)
        check("default folder not writable: falls back to ~/Applications", rc == 0
              and version_of(e.home / "Applications" / "CVA.app") == "1.5.0" and "~/Applications" in out, out)
    finally:
        e.default.chmod(0o755)


def t_running_app(fake, work, apps):
    e = Env(fake, work, "running")
    fake.publish("v1.5.0", apps["1.5.0"])
    # the "installed" app: its executable keeps running while called with "hold <seconds>". A unique bundle id,
    # so the installer's quit request can't reach any real CVA.
    hold = "#!/bin/sh\nif [ \"$1\" = hold ]; then i=0; while [ $i -lt $2 ]; do sleep 1; i=$((i+1)); done; fi\nexit 0\n"
    make_app(e.dir, "1.4.0", bundle_id="local.cva.installtest", exe_body=hold)
    exe = e.app / "Contents" / "MacOS" / "CVA"
    p = subprocess.Popen(["/bin/sh", str(exe), "hold", "3"])
    try:
        t0 = time.time()
        rc, out = e.run()
        check("a running CVA is asked to quit; the install waits for it", rc == 0 and "Asking CVA to quit" in out
              and "CVA quit." in out and version_of(e.app) == "1.5.0" and time.time() - t0 >= 2, out)
    finally:
        p.kill()
    shutil.rmtree(e.app)
    make_app(e.dir, "1.4.0", bundle_id="local.cva.installtest", exe_body=hold)
    p = subprocess.Popen(["/bin/sh", str(exe), "hold", "60"])
    try:
        rc, out = e.run(env={"CVA_QUIT_TIMEOUT": "2"})
        check("a CVA that doesn't quit: stops with advice, old app untouched", rc != 0 and "didn't quit" in out
              and version_of(e.app) == "1.4.0" and p.poll() is None, out)
    finally:
        p.kill()
        p.wait()


def t_uninstall(fake, work, apps):
    e = Env(fake, work, "uninstall")
    fake.publish("v1.5.0", apps["1.5.0"])
    lib = e.home / "Library"
    data = lib / "Application Support" / "CVA"
    paths = [data / "settings.json", lib / "Caches" / "CVA" / "app-backups" / "CVA-1.4.0-x.app" / "f",
             lib / "Caches" / "local.cva" / "f", lib / "WebKit" / "local.cva" / "f", lib / "Logs" / "CVA.log",
             lib / "Logs" / "CVA.log.1", lib / "Logs" / "CVA-updater.log", lib / "Preferences" / "local.cva.plist"]
    keep = [lib / "Application Support" / "CVA Dev" / "settings.json", lib / "Logs" / "Other.log",
            e.home / "Desktop" / "Orchestrator" / "CLAUDE.md"]
    for f in paths + keep:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    rc, out = e.run()
    assert rc == 0, out
    rc, out = e.run("--uninstall")
    check("--uninstall removes the app and keeps the data", rc == 0 and not e.app.exists()
          and all(f.exists() for f in paths + keep) and "Kept your chats" in out, out)
    rc, out = e.run("--uninstall")
    check("--uninstall again: nothing there, still fine", rc == 0 and "isn't in" in out, out)
    rc, out = e.run("--uninstall", "--purge")
    check("--purge with no terminal and no --yes: refuses, deletes nothing", rc != 0 and "--yes" in out
          and all(f.exists() for f in paths + keep), out)
    rc, out = e.run("--uninstall", "--purge", "--yes")
    check("--purge --yes deletes data, caches, logs and prefs", rc == 0 and not any(f.exists() for f in paths)
          and not data.exists(), out)
    check("--purge keeps CVA Dev's data, other logs and the workspace", all(f.exists() for f in keep))
    # uninstall without --dir looks in the default folder and ~/Applications
    rc, out = e.run(use_dir=False)
    assert rc == 0, out
    (e.home / "Applications").mkdir(exist_ok=True)
    make_app(e.home / "Applications", "1.5.0")
    rc, out = e.run("--uninstall", use_dir=False)
    check("--uninstall without --dir: default folder and ~/Applications", rc == 0
          and not (e.default / "CVA.app").exists() and not (e.home / "Applications" / "CVA.app").exists(), out)
    make_app(e.dir, "1.0", bundle_id="com.example.other")
    rc, out = e.run("--uninstall")
    check("a CVA.app that isn't CVA is left alone", rc == 0 and e.app.exists() and "Leaving it alone" in out, out)


def t_piped(fake, work, apps):
    e = Env(fake, work, "piped")
    fake.api_mode = "ok"
    fake.publish("v1.5.0", apps["1.5.0"])
    rc, out = e.run(stdin_script=True)
    check("cat install.sh | bash -s -- --dir ... (like the curl line)", rc == 0 and version_of(e.app) == "1.5.0", out)


def main():
    work = Path(tempfile.mkdtemp(prefix="cva-install-test-"))
    print(f"work dir {work}")
    fake = FakeGitHub()
    src = work / "src"
    apps = {}
    for v in ("1.5.0", "1.6.0", "1.7.0", "1.8.0", "2.1.0"):
        app = make_app(src / v, v)
        apps[v] = pack(app, work / "rel" / v)
    bad = {
        "badsum": pack(make_app(src / "badsum", "2.0.0"), work / "rel" / "badsum",
                       sums_override="0" * 64 + "  CVA.app.zip\n"),
        "wrongid": pack(make_app(src / "wrongid", "2.0.1", bundle_id="com.example.notcva"), work / "rel" / "wrongid"),
        "mismatch": pack(make_app(src / "mismatch", "1.9.9"), work / "rel" / "mismatch"),
    }
    broken = make_app(src / "broken", "2.0.2")
    (broken / "Contents" / "Resources" / "VERSION").write_text("tampered\n")   # after signing
    bad["broken"] = pack(broken, work / "rel" / "broken")

    for t in (lambda: t_static(fake, work), lambda: t_install_update(fake, work, apps),
              lambda: t_bad_downloads(fake, work, apps, bad), lambda: t_api_down(fake, work, apps),
              lambda: t_default_dir(fake, work, apps), lambda: t_running_app(fake, work, apps),
              lambda: t_uninstall(fake, work, apps), lambda: t_piped(fake, work, apps)):
        try:
            t()
        except Exception as ex:   # a crashed scenario counts as a failure, the rest still run
            import traceback
            traceback.print_exc()
            check("scenario crashed", False, repr(ex))
    passed = sum(ok for _, ok in RESULTS)
    print(f"\ninstall_test: {passed}/{len(RESULTS)} passed")
    if passed == len(RESULTS):
        shutil.rmtree(work, ignore_errors=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
