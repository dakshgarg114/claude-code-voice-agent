"""5.13: make the open-source (MIT) export of CVA in ../claude-voice-agent-public with a fresh git history.

    .venv/bin/python scripts/export_public.py [--force]

- copies the tracked files, minus personal/internal material: BUILD_PLAN*.md, PROGRESS.md, the
  builder scripts (start_builder.sh, start_round5.sh, supervise_builder.py), this script, the user's
  voice recordings (tests/*.wav) and anything git-ignored (logs, builds);
- renders replacement test audio with Kokoro (synthetic, same sentences and timing);
- rewrites personal details (GitHub user name, time-zone examples, home paths);
- adds LICENSE (MIT), README.md, CONTRIBUTING.md, tests/README.md;
- scans the result for names, e-mail addresses, tokens and absolute home paths, and prints a report;
- git init + one commit, authored with this repo's git config. No remote, no push.
--force replaces an export made earlier by this script (it carries a .cva-export marker), nothing else.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT.parent / "claude-voice-agent-public"
EXCLUDE = re.compile(r"^(BUILD_PLAN[^/]*\.md|PROGRESS\.md|scripts/(start_builder\.sh|start_round5\.sh|"
                     r"supervise_builder\.py|export_public\.py|public/.*)|tests/[^/]*\.wav)$")
TEMPLATES = ROOT / "scripts" / "public"          # README etc. for the export (not exported themselves)
GH_USER = "YOUR_GITHUB_USER"


def git(*args, cwd=ROOT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def substitutions(home: str, user: str, real_gh: str) -> list[tuple[str, str]]:
    return [
        (f"github.com/{real_gh}/", f"github.com/{GH_USER}/"),
        ("Asia/Calcutta", "Europe/London"),
        ('ZoneInfo("Asia/Kolkata")', 'ZoneInfo("Europe/London")'),
        (str(Path.home() / "Desktop/Research/MCP/TTS/.venv/bin/python"), "<your TTS venv>/bin/python"),
        (home, "~"),
        ("BUILD_PLAN*.md and PROGRESS.md", "README.md and docs/"),
        ('"Desktop/Research"', "str(ROOT)"),
    ]


def render_audio(dest: Path):
    """Synthetic replacements for the recorded test WAVs (24 kHz mono, like the originals)."""
    import numpy as np
    import soundfile as sf
    sys.path.insert(0, str(ROOT / "tts"))
    import server as tts   # tts/server.py: render_to_wav loads Kokoro and writes a WAV, no audio out
    tmp = dest / ".tmp-audio"
    tmp.mkdir(exist_ok=True)

    def say(text, name, voice="af_heart"):
        p = tmp / f"{name}.wav"
        tts.render_to_wav(text, str(p), voice=voice)
        a, sr = sf.read(p, dtype="float32")
        if a.ndim > 1:
            a = a.mean(axis=1)
        nz = np.flatnonzero(np.abs(a) > 0.01)
        return (a[nz[0]:nz[-1] + 1] if len(nz) else a), sr

    q1, sr = say("Hey Claude, what files are in this folder?", "q1")
    q2, _ = say("And can you give me a short summary of the README?", "q2")
    sil = lambda s: np.zeros(int(sr * s), dtype=np.float32)   # noqa: E731
    # first question, a pause long enough to end the turn, then the second question starting so that
    # "And can you" has been said by 5.1 s (tests/listener_test.py cuts it there)
    part, _ = say("And can you", "q2a")
    lead = 0.5
    start2 = 5.1 - len(part) / sr * 0.55           # "And can you" is just over by 5.1 s
    gap = max(1.3, start2 - lead - len(q1) / sr)
    two = np.concatenate([sil(lead), q1, sil(gap), q2, sil(1.8)])
    sf.write(dest / "tests" / "two_part_question.wav", two, sr, subtype="PCM_16")
    a1, _ = say("Can you check the weather for tomorrow", "p1", voice="am_michael")
    a2, _ = say("and tell me if I need an umbrella?", "p2", voice="am_michael")
    short = np.concatenate([sil(0.6), a1, sil(0.6), a2, sil(1.8)])
    sf.write(dest / "tests" / "short_pause.wav", short, sr, subtype="PCM_16")
    shutil.rmtree(tmp)
    return {"two_part_question.wav": round(len(two) / sr, 2), "short_pause.wav": round(len(short) / sr, 2)}


SCAN = [
    ("home path", re.compile(r"/Users/[A-Za-z0-9._-]+")),
    ("e-mail", re.compile(r"[A-Za-z0-9._%+-]+@(?!anthropic\.com)[A-Za-z0-9.-]+\.[a-z]{2,}")),
    ("Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}")),
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("generic secret", re.compile(r"(?i)(api[_-]?key|secret|password)\s*[=:]\s*['\"][^'\"]{12,}")),
]


def scan(dest: Path, names: list[str]) -> list[str]:
    hits = []
    pats = SCAN + [(f"name '{n}'", re.compile(re.escape(n), re.I)) for n in names if n]
    for p in sorted(dest.rglob("*")):
        if ".git" in p.parts or not p.is_file() or p.suffix in (".wav", ".png", ".icns"):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, rx in pats:
            for m in rx.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                hits.append(f"{p.relative_to(dest)}:{line}: {label}: {m.group(0)[:60]}")
    return hits


def main():
    force = "--force" in sys.argv
    if DEST.exists():
        if not (force and (DEST / ".cva-export").exists()):
            sys.exit(f"{DEST} exists; use --force to replace an earlier export (only if it has .cva-export)")
        shutil.rmtree(DEST)
    files = [f for f in git("ls-files").splitlines() if not EXCLUDE.match(f)]
    for f in files:
        src, dst = ROOT / f, DEST / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    (DEST / ".cva-export").write_text("made by scripts/export_public.py in the private repo\n")
    home = str(Path.home())
    user = git("config", "user.name").strip()
    email = git("config", "user.email").strip()
    remote = git("remote", "get-url", "origin").strip() if git("remote").strip() else ""
    real_gh = re.search(r"github\.com[:/]([^/]+)/", remote).group(1) if "github.com" in remote else user
    subs = substitutions(home, user, real_gh)
    changed = {}
    for f in files:
        p = DEST / f
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        new = text
        for a, b in subs:
            new = new.replace(a, b)
        if new != text:
            p.write_text(new, encoding="utf-8")
            changed[f] = sum(text.count(a) for a, _ in subs)
    for t in TEMPLATES.rglob("*"):
        if t.is_file():
            out = DEST / t.relative_to(TEMPLATES)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(t.read_text(encoding="utf-8").replace("{{AUTHOR}}", user)
                           .replace("{{YEAR}}", "2026").replace("{{GH_USER}}", GH_USER), encoding="utf-8")
    (DEST / ".cva-export").unlink()
    audio = render_audio(DEST)
    (DEST / ".cva-export").write_text("made by scripts/export_public.py in the private repo\n")
    hits = scan(DEST, [real_gh, user, email, email.split("@")[0], "daksh"])
    git("init", "-q", "-b", "main", cwd=DEST)
    git("add", "-A", cwd=DEST)
    git("reset", "-q", "--", ".cva-export", cwd=DEST)
    env = {**os.environ, "GIT_AUTHOR_NAME": user, "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_NAME": user, "GIT_COMMITTER_EMAIL": email}
    subprocess.run(["git", "-c", f"user.name={user}", "-c", f"user.email={email}", "commit", "-q", "-m",
                    "CVA (Claude Code Voice Agent): initial open-source release (MIT)"],
                   cwd=DEST, env=env, check=True)
    report = {"dest": str(DEST), "files": len(git("ls-files", cwd=DEST).splitlines()),
              "excluded": [f for f in git("ls-files").splitlines() if EXCLUDE.match(f)],
              "rewritten": changed, "audio": audio, "scan_hits": hits,
              "commit": git("log", "--format=%h %an %s", cwd=DEST).strip()}
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
