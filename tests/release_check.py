"""Round 3, P5: verify the release build (dist/CVA.app and dist/CVA.dmg) on this Mac.

  .venv/bin/python tests/release_check.py             # everything: app in dist/, then the DMG copy
  .venv/bin/python tests/release_check.py --offline   # no live Claude turn
  .venv/bin/python tests/release_check.py --no-dmg    # only dist/CVA.app
  .venv/bin/python tests/release_check.py --download-only   # P3: real Kokoro download (~390 MB) into
                                                            # a temp HF_HOME, deleted afterwards

Silent: no window is shown (hidden webview), TTS is muted, the mic is never opened, every run uses a
throwaway data dir, and the wizard / launch checks run with a throwaway HOME. The live turn needs the
real HOME (Claude Code's sign-in) and uses claude-haiku-5-5 in a temp workspace.

1. static: Info.plist, code signature, launcher, bundled Python + Claude Code CLI, no repo paths
   (grep str(ROOT), docs excepted), no __pycache__ in the bundle
2. launch check: the real Contents/MacOS launcher with VOICE_AGENT_LAUNCH_CHECK=1 (imports everything,
   then exits before the window) and HOME set to a temp folder
3. wizard probe (tests/release_probe.py in the bundled Python, hidden webview, temp HOME)
4. live probe: one muted spoken turn with haiku; kokoro-tts must run from the bundle
5. DMG: mount it read-only, check its layout, copy the app to a temp folder (with a space in its
   path), and run 1-3 (and 4) again from there to prove the app is relocatable; then unmount
"""

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
def _dist() -> Path:   # 5.12: --dist DIR checks a build written elsewhere (e.g. build/...)
    if "--dist" in sys.argv:
        return Path(sys.argv[sys.argv.index("--dist") + 1]).resolve()
    return ROOT / "dist"


APP = _dist() / "CVA.app"
DMG = _dist() / "CVA.dmg"
LIVE = "--offline" not in sys.argv
DO_DMG = "--no-dmg" not in sys.argv
results: dict[str, bool] = {}
temps: list[Path] = []


def check(name, ok, detail=""):
    results[name] = bool(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""), flush=True)


def tmpdir(prefix) -> Path:
    p = Path(tempfile.mkdtemp(prefix=prefix)).resolve()
    temps.append(p)
    return p


def clean_env(home: Path, data: Path, **extra) -> dict:
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "USER": os.environ.get("USER", ""),
           "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "LANG": "en_US.UTF-8",
           "VOICE_AGENT_DATA_DIR": str(data), "KOKORO_MUTE": "1", "VOICE_AGENT_TEST_MUTE": "1",
           "HF_HUB_OFFLINE": "1", "PROBE_REPO": str(ROOT),
           "PYTHONPYCACHEPREFIX": str(tmpdir("va-pyc-")), "NUMBA_CACHE_DIR": str(tmpdir("va-numba-"))}
    env.update(extra)
    return env


def static_checks(app: Path, tag: str):
    res = app / "Contents" / "Resources"
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    check(f"{tag}: Info.plist (name, id, 1.0.0, mic text, macOS 13, arm64)",
          info.get("CFBundleName") == "CVA" and info.get("CFBundleIdentifier") == "local.cva"
          and info.get("CFBundleShortVersionString") == (res / "VERSION").read_text().strip()
          and info.get("NSMicrophoneUsageDescription") and info.get("LSMinimumSystemVersion") == "13.0"
          and info.get("LSArchitecturePriority") == ["arm64"] and info.get("CFBundleExecutable") == "CVA",
          json.dumps({k: info.get(k) for k in ("CFBundleName", "CFBundleIdentifier", "CFBundleShortVersionString")}))
    launcher = app / "Contents" / "MacOS" / "CVA"
    check(f"{tag}: launcher is executable", os.access(launcher, os.X_OK))
    # 5.11: a native launcher embedding the bundled Python (permissions are asked for CVA, not python3.12)
    kind = subprocess.run(["file", "-b", str(launcher)], capture_output=True, text=True).stdout
    links = subprocess.run(["otool", "-L", str(launcher)], capture_output=True, text=True).stdout
    rpaths = subprocess.run(["otool", "-l", str(launcher)], capture_output=True, text=True).stdout
    check(f"{tag}: launcher is a native arm64 executable", "Mach-O 64-bit executable arm64" in kind, kind.strip())
    check(f"{tag}: launcher embeds the bundled libpython (@rpath, bundle-relative)",
          "@rpath/libpython3.12.dylib" in links and "@executable_path/../Resources/python/lib" in rpaths
          and "/Users/" not in "".join(links.splitlines()[1:]))
    check(f"{tag}: launcher.cfg uses bundle-relative paths", (res / "launcher.cfg").exists()
          and "@RES/python/bin/python3.12" in (res / "launcher.cfg").read_text())
    sig = subprocess.run(["codesign", "-dv", str(app)], capture_output=True, text=True).stderr
    check(f"{tag}: signed as the bundle (Identifier=local.cva, Mach-O main executable)",
          "Identifier=local.cva" in sig and "Mach-O" in sig, sig.strip()[:200])
    py = res / "python" / "bin" / "python3.12"
    arch = subprocess.run(["lipo", "-archs", str(py)], capture_output=True, text=True).stdout.strip()
    check(f"{tag}: bundled Python 3.12 (arm64)", py.exists() and arch == "arm64", arch)
    otool = subprocess.run(["otool", "-L", str(py)], capture_output=True, text=True).stdout
    check(f"{tag}: bundled Python links only system libraries",
          all(ln.strip().startswith(("/System/", "/usr/lib/")) for ln in otool.splitlines()[1:] if ln.strip()))
    cli = res / "python/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude"
    ver = subprocess.run([str(cli), "--version"], capture_output=True, text=True, cwd="/tmp").stdout.strip() \
        if cli.exists() else ""
    check(f"{tag}: bundled Claude Code CLI runs", "Claude Code" in ver, ver)
    sig = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True)
    check(f"{tag}: code signature verifies", sig.returncode == 0, sig.stderr.strip()[-300:])
    grep = subprocess.run(["grep", "-rIl", str(ROOT), str(app)], capture_output=True, text=True).stdout
    hits = [ln for ln in grep.splitlines() if not ln.endswith((".md", ".txt"))]
    check(f"{tag}: no repo path inside the bundle (docs excepted)", not hits, "; ".join(hits[:5]))
    grep_bin = subprocess.run(["grep", "-rl", str(ROOT), str(app)], capture_output=True, text=True).stdout
    check(f"{tag}: no build-folder path, binaries included", not grep_bin.strip(), grep_bin[:300])
    pyc = [str(p) for p in app.rglob("__pycache__")][:3]
    check(f"{tag}: no __pycache__ in the bundle", not pyc, "; ".join(pyc))
    for d in ("app/main.py", "tts/server.py", "workspace-template/CLAUDE.md", "app/ui/index.html", "voice_agent.py"):
        if not (res / d).exists():
            check(f"{tag}: {d} in Resources", False)


def launch_check(app: Path, tag: str):
    home, data = tmpdir("va-home-"), tmpdir("va-data-")
    env = clean_env(home, data, VOICE_AGENT_LAUNCH_CHECK="1")
    r = subprocess.run([str(app / "Contents" / "MacOS" / "CVA")], env=env, cwd="/",
                       capture_output=True, text=True, timeout=300)
    log = home / "Library" / "Logs" / "CVA.log"
    text = log.read_text() if log.exists() else ""
    ok = r.returncode == 0 and "LAUNCH CHECK OK CVA" in text and "release=True" in text
    check(f"{tag}: launcher starts the bundled app (imports OK, logs to ~/Library/Logs/CVA.log)", ok,
          f"rc={r.returncode} {text[-600:]}")
    check(f"{tag}: launcher used the bundled Python and code", str(app / "Contents/Resources") in text, text[-300:])


def probe(app: Path, mode: str, tag: str, real_home: bool = False) -> dict:
    res = app / "Contents" / "Resources"
    py = res / "python" / "bin" / "python3.12"
    work = tmpdir("va-probe-")
    script = work / "release_probe.py"
    shutil.copy2(ROOT / "tests" / "release_probe.py", script)       # run from outside the repo
    home = Path.home() if real_home else tmpdir("va-home-")
    data = tmpdir("va-data-")
    extra = {"HF_HOME": str(Path.home() / ".cache" / "huggingface"), "PROBE_EXPECT_MODELS": "cached"}
    if mode == "download":
        extra = {"HF_HOME": str(tmpdir("va-hf-home-"))}       # removed in main()'s finally
    if mode == "live":
        ws = tmpdir("va-ws-")
        (data / "settings.json").write_text(json.dumps({
            "cwd": str(ws), "mute": True, "auto_listen": False, "model": "claude-haiku-5-5",
            "setup_completed": True, "mode": "voice", "record_voice": False}))
    out = work / "out.json"
    env = clean_env(home, data, **extra)
    r = subprocess.run([str(py), "-B", str(script), str(res), mode, str(out)], env=env, cwd=str(work),
                       capture_output=True, text=True, timeout=600)
    try:
        rep = json.loads(out.read_text())
    except Exception:
        check(f"{tag}: {mode} probe ran", False, f"rc={r.returncode} {r.stderr[-1500:]}")
        return {}
    for k, v in rep["checks"].items():
        check(f"{tag}: {mode}: {k}", v, json.dumps(rep["info"])[:600] if not v else "")
    if mode == "download":
        print("  download info:", json.dumps({k: rep["info"].get(k) for k in ("first_attempt", "retry")}))
    return rep


def dmg_checks():
    if not DMG.exists():
        check("dmg: dist/CVA.dmg exists", False)
        return
    mnt = tmpdir("va-dmg-mnt-")
    r = subprocess.run(["hdiutil", "attach", str(DMG), "-nobrowse", "-readonly", "-noautoopen",
                        "-mountpoint", str(mnt)], capture_output=True, text=True)
    check("dmg: mounts", r.returncode == 0, r.stderr[-300:])
    if r.returncode != 0:
        return
    try:
        vol = subprocess.run(["diskutil", "info", str(mnt)], capture_output=True, text=True).stdout
        check("dmg: volume name is CVA", "Volume Name:               CVA" in vol
              or any(ln.split(":", 1)[1].strip() == "CVA" for ln in vol.splitlines()
                     if ln.strip().startswith("Volume Name:")))
        items = sorted(p.name for p in mnt.iterdir() if not p.name.startswith("."))
        apps_link = mnt / "Applications"
        check("dmg: holds CVA.app + Applications link", items == ["Applications", "CVA.app"]
              and apps_link.is_symlink() and os.readlink(apps_link) == "/Applications", str(items))
        dest_parent = tmpdir("va-relocated-") / "Somewhere Else"
        dest_parent.mkdir()
        dest = dest_parent / "CVA.app"
        cp = subprocess.run(["ditto", str(mnt / "CVA.app"), str(dest)], capture_output=True, text=True)
        check("dmg: app copies out of the DMG", cp.returncode == 0, cp.stderr[-300:])
    finally:
        subprocess.run(["hdiutil", "detach", str(mnt), "-quiet"], capture_output=True)
        if mnt.exists() and any(mnt.iterdir()):
            subprocess.run(["hdiutil", "detach", str(mnt), "-force", "-quiet"], capture_output=True)
    check("dmg: unmounted", not any(mnt.iterdir()))
    tag = "relocated copy"
    static_checks(dest, tag)
    launch_check(dest, tag)
    probe(dest, "wizard", tag)
    if LIVE:
        probe(dest, "live", tag, real_home=True)
    pyc = [str(p) for p in dest.rglob("__pycache__")][:3]
    sig = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(dest)], capture_output=True, text=True)
    check(f"{tag}: bundle unchanged after running (no __pycache__, signature still valid)",
          not pyc and sig.returncode == 0, f"{pyc} {sig.stderr[-200:]}")


def asset_checks():
    """7.3/7.4: the release assets the in-app updater downloads: CVA.app.zip and SHA256SUMS.txt (and CVA.dmg),
    checked the way app/updater.py checks them."""
    sys.path.insert(0, str(ROOT / "app"))
    import updater
    d = _dist()
    zp, sp = d / "CVA.app.zip", d / "SHA256SUMS.txt"
    check("assets: CVA.app.zip and SHA256SUMS.txt exist", zp.is_file() and sp.is_file())
    if not (zp.is_file() and sp.is_file()):
        return
    sums = updater.parse_sums(sp.read_text())
    names = ["CVA.app.zip"] + (["CVA.dmg"] if DMG.is_file() else [])
    bad = [n for n in names if sums.get(n) != updater.sha256_file(d / n)]
    check("assets: SHA256SUMS.txt matches every asset (updater format)", not bad and set(sums) == set(names), bad or sorted(sums))
    tmp = Path(tempfile.mkdtemp(prefix="cva-assets-"))
    temps.append(tmp)
    subprocess.run(["ditto", "-x", "-k", str(zp), str(tmp)], check=True)
    version = plistlib.loads((APP / "Contents" / "Info.plist").read_bytes()).get("CFBundleShortVersionString")
    try:
        updater.Updater.verify_app(tmp / "CVA.app", version)
        err = None
    except updater.UpdateError as e:
        err = str(e)
    check(f"assets: the zipped app passes the updater's checks (local.cva, {version}, signature)", err is None, err)
    res = APP / "Contents" / "Resources"
    check("assets: the bundle has the 7.x code (updater, mcp_guard, follow.js, update.js)",
          all((res / p).is_file() for p in ("app/updater.py", "app/mcp_guard.py", "app/ui/follow.js", "app/ui/update.js")))


def main() -> int:
    if not APP.exists():
        print(f"Missing {APP}: run ./build_release.sh first")
        return 2
    if "--download-only" in sys.argv:
        try:
            probe(APP, "download", "dist app")
        finally:
            for t in temps:
                shutil.rmtree(t, ignore_errors=True)
        gone = all(not t.exists() for t in temps)
        check("temp HF_HOME deleted", gone)
        bad = [k for k, v in results.items() if not v]
        print(f"\n{len(results) - len(bad)}/{len(results)} passed" + (f"; FAILED: {bad}" if bad else ""))
        return 1 if bad else 0
    try:
        static_checks(APP, "dist app")
        launch_check(APP, "dist app")
        probe(APP, "wizard", "dist app")
        if LIVE:
            probe(APP, "live", "dist app", real_home=True)
        pyc = [str(p) for p in APP.rglob("__pycache__")][:3]
        sig = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(APP)], capture_output=True)
        check("dist app: bundle unchanged after running (no __pycache__, signature still valid)",
              not pyc and sig.returncode == 0, str(pyc))
        if DO_DMG:
            dmg_checks()
        if (_dist() / "CVA.app.zip").exists() or "--assets" in sys.argv:
            asset_checks()
    finally:
        for t in temps:
            shutil.rmtree(t, ignore_errors=True)
    bad = [k for k, v in results.items() if not v]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed" + (f"; FAILED: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
