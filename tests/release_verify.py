"""7.4: verify a PUBLISHED release end to end with the app's own updater (from source), against the real GitHub API.

  .venv/bin/python tests/release_verify.py [--installed 1.3.0] [--expect 1.4.0] [--out build/release-verify]

Pretends the installed CVA is --installed, checks GitHub's releases/latest (then again, which must be a 304
from the ETag cache), downloads the app archive with SHA256SUMS.txt and verifies it, then unpacks it and runs
the bundle checks (bundle id, version, code signature). Everything goes into --out under build/. Nothing is
installed and /Applications is not touched.
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import updater  # noqa: E402


def arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def main():
    installed, expect = arg("--installed", "1.3.0"), arg("--expect", None)
    out = (ROOT / arg("--out", "build/release-verify")).resolve()
    if ROOT / "build" not in [out, *out.parents]:
        print("--out must be inside build/")
        return 2
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + str(detail)[:300]) if detail else ''}", flush=True)

    u = updater.Updater(installed, out / "state.json", out / "cache", release=True, api_url=updater.API_URL, timeout=15)
    st = u.check()
    check(f"GitHub reports a newer release than {installed}", st["available"] and not st["error"]
          and (expect is None or st["latest"] == expect), {k: st[k] for k in ("latest", "available", "error", "installable")})
    check("the release is installable from the app (an app archive + SHA256SUMS.txt)", st["installable"])
    st2 = u.check()
    check("a second check is answered from the ETag cache (304)", u.state.get("not_modified") and st2["latest"] == st["latest"])
    t0 = time.time()
    last = [0.0]

    def progress(phase, frac, done, total):
        if phase != "downloading" or frac - last[0] >= 0.25 or frac == 1.0:
            last[0] = frac
            print(f"   {phase} {frac * 100:.0f}% ({done / 1e6:.0f} of {total / 1e6:.0f} MB)", flush=True)
    try:
        archive = u.download(progress)
        err = None
    except updater.UpdateError as e:
        archive, err = None, str(e)
    check("the asset downloads and matches SHA256SUMS.txt", archive and not err, err or f"{archive} in {time.time() - t0:.0f} s")
    if archive:
        try:
            app = u.stage(archive)
            err = None
        except updater.UpdateError as e:
            app, err = None, str(e)
        check(f"the app inside passes the updater's checks (local.cva, {st['latest']}, signature)", app and not err, err or app)
    print(f"\n{sum(results)}/{len(results)} passed (files in {out.relative_to(ROOT)}; nothing installed)")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
