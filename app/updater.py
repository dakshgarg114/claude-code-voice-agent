"""7.3: in-app updates from GitHub releases (design: docs/update-button.md).

Checking: one unauthenticated request to the repo's `releases/latest` (short timeout, ETag cache: an
unchanged release answers 304 and costs nothing against the rate limit). Drafts and prereleases never
count. Versions are compared as semver.

Updating (release app only):
  1. download the release's `CVA.app.zip` (or `CVA.dmg`) into ~/Library/Caches/CVA/updates, with progress;
  2. check its SHA-256 against the release's `SHA256SUMS.txt` (abort on a mismatch or a missing entry);
  3. unpack it (ditto / hdiutil) into a staging folder and check the app: bundle id `local.cva`, the
     version the release says, and `codesign --verify --deep --strict`;
  4. start a small detached helper script (`install_script`), then the app quits. The helper waits for
     the app's pid to exit, moves the old bundle to ~/Library/Caches/CVA/app-backups/ (keeping the last
     3, like scripts/release.sh), copies the new one in with ditto, clears the quarantine flag and opens
     it again. If the copy fails it puts the old bundle back.
User data (~/Library/Application Support/CVA) is never touched, and helper agents keep running in
their own processes (4.3).

Tests point it at a local fake release server with CVA_UPDATE_API (tests/update_test.py).
"""

import hashlib
import http.client
import json
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import safeio

REPO = "dakshgarg114/claude-code-voice-agent"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
ASSETS = ("CVA.app.zip", "CVA.dmg")      # preferred first
SUMS = "SHA256SUMS.txt"
BUNDLE_ID = "local.cva"
CHECK_EVERY = 24 * 3600
USER_AGENT = "CVA-updater"               # generic: no user or machine details
KEEP_BACKUPS = 3
RETRIES = 2                              # 9.1: a dropped download is tried again twice (resumed when possible)
RETRY_WAIT = float(os.environ.get("CVA_UPDATE_RETRY_WAIT") or 2.0)
NET_ERRORS = (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError)


class UpdateError(Exception):
    pass


# ------------------------------------------------------------------------------------------- versions
_SEMVER = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$")


def parse_version(v: str):
    """'v1.4.0' -> ((1, 4, 0), ()); '1.4.0-beta.2' -> ((1, 4, 0), ('beta', 2)). None if not a version."""
    m = _SEMVER.match(str(v or ""))
    if not m:
        return None
    core = tuple(int(x or 0) for x in m.group(1, 2, 3))
    pre = tuple(int(p) if p.isdigit() else p for p in m.group(4).split(".")) if m.group(4) else ()
    return core, pre


def compare_versions(a: str, b: str) -> int:
    """Semver precedence: -1 if a < b, 0 if equal, 1 if a > b. Unparsable versions sort lowest."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return (pa is not None) - (pb is not None)
    if pa[0] != pb[0]:
        return -1 if pa[0] < pb[0] else 1
    xa, xb = pa[1], pb[1]
    if xa == xb:
        return 0
    if not xa or not xb:               # a release is newer than its prereleases
        return 1 if not xa else -1
    for i, j in zip(xa, xb):
        if i == j:
            continue
        if isinstance(i, int) and isinstance(j, int):
            return -1 if i < j else 1
        if isinstance(i, int) != isinstance(j, int):   # numeric identifiers sort before alphanumeric
            return -1 if isinstance(i, int) else 1
        return -1 if str(i) < str(j) else 1
    return -1 if len(xa) < len(xb) else 1


def is_newer(latest: str, current: str) -> bool:
    return compare_versions(latest, current) > 0


# ------------------------------------------------------------------------------------------- checking
def _trim(rel: dict) -> dict:
    tag = str(rel.get("tag_name") or "")
    return {
        "tag": tag, "version": tag.lstrip("vV"), "name": rel.get("name") or tag,
        "notes": str(rel.get("body") or "")[:20000], "url": rel.get("html_url") or RELEASES_PAGE,
        "published": rel.get("published_at"), "draft": bool(rel.get("draft")),
        "prerelease": bool(rel.get("prerelease")),
        "assets": [{"name": a.get("name"), "url": a.get("browser_download_url"), "size": a.get("size") or 0}
                   for a in rel.get("assets") or [] if a.get("name") and a.get("browser_download_url")],
    }


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_sums(text: str) -> dict:
    """`sha256sum`/`shasum -a 256` output: '<hex>  <name>' (or '<hex> *<name>') per line."""
    out = {}
    for line in str(text).splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m:
            out[m.group(2)] = m.group(1).lower()
    return out


class Updater:
    def __init__(self, current: str, state_file, cache_dir, release: bool, bundle_path=None,
                 api_url: str | None = None, timeout: float = 8.0):
        self.current = current
        self.state_file = Path(state_file)
        self.cache_dir = Path(cache_dir)          # ~/Library/Caches/CVA/updates
        self.release = release                    # only the release app installs updates
        self.bundle_path = Path(bundle_path) if bundle_path else None
        self.api_url = api_url or os.environ.get("CVA_UPDATE_API") or API_URL
        self.timeout = timeout
        self.state = self._load()

    # ---- 9.1: every step is logged ("update: ..." in CVA.log); logging never raises
    @staticmethod
    def log(msg: str):
        safeio.log(f"update: {msg}")

    def _progress(self, progress, *args):
        if not progress:
            return
        try:
            progress(*args)
        except Exception as e:      # the UI going away must not stop (or fail) the update
            self.log(f"progress callback failed ({type(e).__name__}: {e}); carrying on")

    # ---- state (ETag cache, last check)
    def _load(self) -> dict:
        try:
            st = json.loads(self.state_file.read_text())
            return st if isinstance(st, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=1))
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def _request(self, url: str, headers: dict | None = None, timeout: float | None = None):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
        return urllib.request.urlopen(req, timeout=timeout or self.timeout)

    def check(self) -> dict:
        """Ask GitHub for the latest release (blocking; a few seconds at most). Returns status()."""
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        cached = self.state.get("release") if self.state.get("api") == self.api_url else None
        if cached and self.state.get("etag"):
            headers["If-None-Match"] = self.state["etag"]
        self.state["checked_at"] = time.time()
        try:
            with self._request(self.api_url, headers) as r:
                rel = json.loads(r.read().decode("utf-8"))
                self.state.update(release=_trim(rel), etag=r.headers.get("ETag"), api=self.api_url, error=None,
                                  not_modified=False)
        except urllib.error.HTTPError as e:
            if e.code == 304 and cached:
                self.state.update(error=None, not_modified=True)
            elif e.code == 404:
                self.state.update(release=None, etag=None, api=self.api_url, error=None, not_modified=False)  # no releases yet
            elif e.code in (403, 429):
                self.state["error"] = "GitHub's rate limit for update checks was reached; try again later."
            else:
                self.state["error"] = f"GitHub answered {e.code} {e.reason}."
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            reason = getattr(e, "reason", None) or e
            self.state["error"] = f"Couldn't reach GitHub ({reason})."
        self._save()
        st = self.status()
        self.log(f"check: current {self.current}, latest {st['latest']}, available {st['available']}"
                 + (" (not modified)" if self.state.get("not_modified") else "")
                 + (f", error: {st['error']}" if st["error"] else ""))
        return st

    def status(self, skip: str | None = None) -> dict:
        rel = self.state.get("release") if self.state.get("api") in (None, self.api_url) else None
        usable = bool(rel) and not rel.get("draft") and not rel.get("prerelease")
        latest = rel.get("version") if usable else None
        names = {a["name"] for a in (rel or {}).get("assets", [])}
        available = bool(latest) and is_newer(latest, self.current)
        return {
            "current": self.current, "latest": latest, "available": available,
            "skipped": available and skip == latest, "checked_at": self.state.get("checked_at"),
            "error": self.state.get("error"), "notes": (rel or {}).get("notes", "") if usable else "",
            "url": (rel or {}).get("url") or RELEASES_PAGE, "release_build": self.release,
            "installable": usable and SUMS in names and any(a in names for a in ASSETS),
            "size": next((a["size"] for n in ASSETS for a in (rel or {}).get("assets", []) if a["name"] == n), 0),
        }

    def due(self, every: float = CHECK_EVERY) -> bool:
        return time.time() - float(self.state.get("checked_at") or 0) >= every

    # ---- download and verify
    def _asset(self, name):
        rel = self.state.get("release") or {}
        return next((a for a in rel.get("assets", []) if a["name"] == name), None)

    def download(self, progress=None) -> Path:
        """Download the app archive and check it against SHA256SUMS.txt. Returns the archive path.
        9.1: a connection that drops (reset, broken pipe, early end) is retried RETRIES times, resuming
        with a Range request when the server allows it."""
        st = self.status()
        if not st["latest"] or not st["installable"]:
            raise UpdateError("This release has no app download (CVA.app.zip or CVA.dmg) with SHA256SUMS.txt.")
        sums_asset = self._asset(SUMS)
        self.log(f"download: {SUMS} from {sums_asset['url']}")
        sums = None
        for attempt in range(RETRIES + 1):
            try:
                with self._request(sums_asset["url"], timeout=30) as r:
                    sums = parse_sums(r.read(1 << 20).decode("utf-8", "replace"))
                break
            except NET_ERRORS as e:
                self.log(f"download: {SUMS} attempt {attempt + 1} failed: {type(e).__name__}: {getattr(e, 'reason', e)}")
                if attempt == RETRIES:
                    raise UpdateError(f"Couldn't download {SUMS} ({getattr(e, 'reason', e)}).") from e
                time.sleep(RETRY_WAIT * (attempt + 1))
        asset = next(self._asset(n) for n in ASSETS if self._asset(n))
        if asset["name"] not in sums:
            raise UpdateError(f"{SUMS} has no checksum for {asset['name']}; not installing it.")
        folder = self.cache_dir / f"download-{st['latest']}"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / asset["name"]
        part = dest.with_name(dest.name + ".part")
        part.unlink(missing_ok=True)
        h = hashlib.sha256()
        done, total = 0, int(asset.get("size") or 0)
        self.log(f"download: {asset['name']} ({total} bytes) from {asset['url']}")
        for attempt in range(RETRIES + 1):
            headers = {"Range": f"bytes={done}-"} if done else {}
            try:
                with self._request(asset["url"], headers=headers, timeout=60) as r:
                    status = getattr(r, "status", 200)
                    if done and status != 206:          # no resume support: start again
                        self.log("download: the server doesn't resume; starting again")
                        done, h = 0, hashlib.sha256()
                        part.unlink(missing_ok=True)
                    length = int(r.headers.get("Content-Length") or 0)
                    if not done:
                        total = length or total
                    last = 0.0
                    with open(part, "ab") as f:
                        while True:
                            chunk = r.read(1 << 20)
                            if not chunk:
                                break
                            f.write(chunk)
                            h.update(chunk)
                            done += len(chunk)
                            if progress and (time.monotonic() - last > 0.25 or done == total):
                                last = time.monotonic()
                                self._progress(progress, "downloading", done / total if total else 0.0, done, total)
                if total and done < total:
                    raise http.client.IncompleteRead(b"", total - done)
                break
            except NET_ERRORS as e:
                self.log(f"download: attempt {attempt + 1} failed at {done} of {total} bytes: "
                         f"{type(e).__name__}: {getattr(e, 'reason', e)}")
                if isinstance(e, urllib.error.HTTPError) and e.code == 416:   # bad range: start again
                    done, h = 0, hashlib.sha256()
                    part.unlink(missing_ok=True)
                if attempt == RETRIES:
                    part.unlink(missing_ok=True)
                    if total and 0 < done < total:
                        raise UpdateError(f"The download stopped early ({done} of {total} bytes) after "
                                          f"{RETRIES + 1} tries ({type(e).__name__}: {getattr(e, 'reason', e)}).") from e
                    raise UpdateError(f"The download failed after {RETRIES + 1} tries "
                                      f"({type(e).__name__}: {getattr(e, 'reason', e)}).") from e
                time.sleep(RETRY_WAIT * (attempt + 1))
        self.log(f"verify: SHA-256 of {asset['name']} ({done} bytes)")
        self._progress(progress, "verifying", 1.0, done, total)
        if h.hexdigest() != sums[asset["name"]]:
            part.unlink(missing_ok=True)
            raise UpdateError(f"{asset['name']} doesn't match its SHA-256 in {SUMS}; the download was "
                              "deleted and nothing was installed.")
        os.replace(part, dest)
        return dest

    def stage(self, archive: Path, progress=None) -> Path:
        """Unpack the archive into a fresh staging folder and check the app inside. Returns the .app."""
        version = self.status()["latest"]
        staging = self.cache_dir / f"staging-{version}"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        self._progress(progress, "unpacking", 1.0, 0, 0)
        archive = Path(archive)
        self.log(f"unpack: {archive.name} into {staging}")
        if archive.suffix == ".zip":
            _run(["ditto", "-x", "-k", str(archive), str(staging)], "Couldn't unpack the zip")
        else:
            mnt = Path(tempfile.mkdtemp(prefix="cva-update-mnt-"))
            _run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", str(mnt), str(archive)],
                 "Couldn't open the disk image")
            try:
                apps = sorted(mnt.glob("*.app"))
                if not apps:
                    raise UpdateError("The disk image has no app in it.")
                _run(["ditto", str(apps[0]), str(staging / apps[0].name)], "Couldn't copy the app out of the disk image")
            finally:
                try:
                    subprocess.run(["hdiutil", "detach", "-quiet", str(mnt)], stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=60)
                except (OSError, subprocess.SubprocessError):
                    pass
                shutil.rmtree(mnt, ignore_errors=True)
        apps = sorted(staging.glob("*.app"))
        if len(apps) != 1:
            raise UpdateError("The download doesn't contain exactly one app.")
        self.verify_app(apps[0], version, progress)
        return apps[0]

    @staticmethod
    def verify_app(app: Path, version: str | None, progress=None):
        """Static (release_check.py calls it on its own). `progress` errors never fail it (9.1)."""
        if progress:
            try:
                progress("checking", 1.0, 0, 0)
            except Exception as e:
                Updater.log(f"progress callback failed ({type(e).__name__}: {e}); carrying on")
        Updater.log(f"check app: {Path(app).name} (bundle id, version {version}, code signature)")
        try:
            info = plistlib.loads((Path(app) / "Contents" / "Info.plist").read_bytes())
        except (OSError, ValueError) as e:
            raise UpdateError("The downloaded app has no readable Info.plist.") from e
        if info.get("CFBundleIdentifier") != BUNDLE_ID:
            raise UpdateError(f"The downloaded app is {info.get('CFBundleIdentifier')!r}, not CVA ({BUNDLE_ID}).")
        if version and info.get("CFBundleShortVersionString") != version:
            raise UpdateError(f"The downloaded app is version {info.get('CFBundleShortVersionString')}, "
                              f"but the release is {version}.")
        _run(["codesign", "--verify", "--deep", "--strict", str(app)],
             "The downloaded app's code signature is broken")

    # ---- install
    def install(self, staged_app: Path, target: Path, pid: int, open_after: bool = True,
                backups=None, log=None) -> subprocess.Popen:
        """Start the detached helper that swaps the bundle once `pid` has exited. The caller quits next."""
        backups = Path(backups or Path.home() / "Library" / "Caches" / "CVA" / "app-backups")
        log = Path(log or Path.home() / "Library" / "Logs" / "CVA-updater.log")
        script = self.cache_dir / "install-update.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(INSTALL_SCRIPT)
        script.chmod(0o755)
        log.parent.mkdir(parents=True, exist_ok=True)
        self.log(f"swap: starting the helper (waits for pid {pid}, then replaces {target}; its log: {log})")
        return subprocess.Popen(["/bin/bash", str(script), str(pid), str(staged_app), str(target), str(backups),
                                 "1" if open_after else "0", str(log), str(KEEP_BACKUPS)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True, close_fds=True)

    def cleanup(self, keep: str | None = None):
        """Remove old downloads/staging folders (not the one for `keep`)."""
        if not self.cache_dir.is_dir():
            return
        for p in self.cache_dir.iterdir():
            if p.is_dir() and p.name.startswith(("download-", "staging-")) and not p.name.endswith(f"-{keep}"):
                shutil.rmtree(p, ignore_errors=True)


def _run(cmd, what):
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        raise UpdateError(f"{what} ({e}).") from e
    if p.returncode != 0:
        raise UpdateError(f"{what}: {(p.stderr or p.stdout).strip()[:300]}")
    return p


INSTALL_SCRIPT = r"""#!/bin/bash
# CVA update helper (7.3), started detached by the app just before it quits.
# Args: PID NEW_APP TARGET_APP BACKUP_DIR OPEN(1/0) LOG KEEP
PID="$1"; NEW="$2"; TARGET="$3"; BACKUPS="$4"; OPEN="$5"; LOG="$6"; KEEP="${7:-3}"
exec >>"$LOG" 2>&1
echo "$(date '+%F %T') update: waiting for CVA (pid $PID) to quit; new app: $NEW"
for _ in $(seq 1 240); do kill -0 "$PID" 2>/dev/null || break; sleep 0.25; done
if kill -0 "$PID" 2>/dev/null; then echo "CVA is still running after 60 s: update cancelled"; exit 1; fi
[ -d "$NEW" ] || { echo "the new app is missing: update cancelled"; exit 1; }
mkdir -p "$BACKUPS" "$(dirname "$TARGET")"
BK=""
if [ -d "$TARGET" ]; then
  OLDV=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$TARGET/Contents/Info.plist" 2>/dev/null || echo old)
  BK="$BACKUPS/$(basename "$TARGET" .app)-$OLDV-$(date +%Y%m%d-%H%M%S).app"
  mv "$TARGET" "$BK" || { echo "couldn't move the old app aside: update cancelled"; exit 1; }
  touch "$BK"   # mv keeps the old install date; the pruning below sorts backups by time
  echo "old app moved to $BK"
fi
if ditto "$NEW" "$TARGET"; then
  xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null || true
  echo "installed $(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$TARGET/Contents/Info.plist" 2>/dev/null) at $TARGET"
  ls -1dt "$BACKUPS"/*.app 2>/dev/null | tail -n +$((KEEP + 1)) | while IFS= read -r d; do rm -rf "$d"; echo "removed old backup $d"; done
else
  echo "copying the new app failed: putting the old one back"
  rm -rf "$TARGET"
  [ -n "$BK" ] && mv "$BK" "$TARGET"
fi
[ "$OPEN" = 1 ] && open -n "$TARGET"
echo "$(date '+%F %T') update: done"
"""
