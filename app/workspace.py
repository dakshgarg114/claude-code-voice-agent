"""The orchestrator workspace: the folder the voice agent (orchestrator) runs in.

It holds CLAUDE.md plus .claude/agents/ and .claude/skills/. A new one is copied from
workspace-template/ in this repo and git-init'd. An existing folder is never overwritten.

  .venv/bin/python app/workspace.py [PATH]    # create PATH (default ~/Desktop/Orchestrator) if missing

The default used to be ~/claude-orchestrator (round 1); installs that already have a `cwd` setting
keep it, and nothing is ever moved automatically.
"""

import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_WORKSPACE = Path.home() / "Desktop" / "Orchestrator"
LEGACY_WORKSPACE = Path.home() / "claude-orchestrator"   # round-1 default, still honoured if it exists
try:
    from paths import TEMPLATE_DIR   # repo/workspace-template, or Resources/workspace-template in the .app
except ImportError:                 # run as a script from another folder
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from paths import TEMPLATE_DIR


# what init_workspace copies from the template (files and folders, relative to it)
TEMPLATE_ITEMS = ("CLAUDE.md", "README.md", ".claude/agents", ".claude/skills")
_IGNORE = {".DS_Store", "__pycache__", ".git"}


def _git_init(path: Path) -> bool:
    if not shutil.which("git"):
        return False
    try:
        r = subprocess.run(["git", "init", "-q"], cwd=path, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False  # a workspace without git still works


def init_workspace(path, template: Path = TEMPLATE_DIR, git: bool = True) -> dict:
    """Set up `path` as a workspace from `template` WITHOUT overwriting anything.

    Creates the folder if missing, then copies CLAUDE.md, README.md, .claude/agents/* and
    .claude/skills/* only where the target file doesn't exist yet. `git init` runs only when the folder
    itself was created here. Returns {"path", "created_folder", "created": [relative paths of files and
    folders made], "kept": [template files left alone because they already existed], "git": bool}.
    """
    path = Path(path).expanduser()
    template = Path(template)
    if not template.is_dir():
        raise FileNotFoundError(f"workspace template not found: {template}")
    if path.exists() and not path.is_dir():
        raise NotADirectoryError(f"not a folder: {path}")
    created_folder = not path.exists()
    path.mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    kept: list[str] = []

    def make_dir(d: Path):
        if not d.exists():
            d.mkdir(parents=True)
            created.append(str(d.relative_to(path)) + "/")

    for item in TEMPLATE_ITEMS:
        src = template / item
        if src.is_dir():
            make_dir(path / item)
            for f in sorted(src.rglob("*")):
                rel = f.relative_to(template)
                if any(part in _IGNORE for part in rel.parts):
                    continue
                dst = path / rel
                if f.is_dir():
                    make_dir(dst)
                elif dst.exists() or dst.is_symlink():
                    kept.append(str(rel))
                else:
                    make_dir(dst.parent)
                    shutil.copy2(f, dst)
                    created.append(str(rel))
        elif src.is_file():
            dst = path / item
            if dst.exists() or dst.is_symlink():
                kept.append(item)
            else:
                make_dir(dst.parent)
                shutil.copy2(src, dst)
                created.append(item)
    did_git = bool(git and created_folder and _git_init(path))
    return {"path": str(path), "created_folder": created_folder, "created": created, "kept": kept,
            "git": did_git}


def ensure_workspace(path: Path = DEFAULT_WORKSPACE, template: Path = TEMPLATE_DIR) -> bool:
    """Create `path` from `template` if it doesn't exist yet, then `git init` it.

    Returns True if the folder was created, False if it already existed (it is left untouched).
    """
    path = Path(path).expanduser()
    template = Path(template)
    if path.exists():
        return False
    if not template.is_dir():
        raise FileNotFoundError(f"workspace template not found: {template}")
    shutil.copytree(template, path, ignore=shutil.ignore_patterns(*_IGNORE))
    _git_init(path)
    return True


# ---------------------------------------------------------------- R7: changing the workspace folder

import os  # noqa: E402
import re  # noqa: E402

SETUP_ITEMS = ("CLAUDE.md", ".claude/agents", ".claude/skills")   # what copy/move carry across
CHOICES = ("copy", "move", "fresh")


def projects_root() -> Path:
    """Claude Code keeps per-folder project data (sessions, memory) in ~/.claude/projects/<slug>/.
    VOICE_AGENT_CLAUDE_PROJECTS overrides it (tests use a temp folder)."""
    return Path(os.environ.get("VOICE_AGENT_CLAUDE_PROJECTS") or Path.home() / ".claude" / "projects")


def project_slug(path) -> str:
    """Claude Code's project folder name for a working directory: every non-alphanumeric -> '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(path).expanduser().resolve()))


def memory_dir(path) -> Path:
    return projects_root() / project_slug(path) / "memory"


def needs_setup(path) -> bool:
    """True if the folder has no CLAUDE.md or no .claude/ (a missing folder counts too)."""
    p = Path(path).expanduser()
    return not (p / "CLAUDE.md").is_file() or not (p / ".claude").is_dir()


def has_setup(path) -> bool:
    """True if the folder has a CLAUDE.md or .claude/agents or .claude/skills worth carrying over."""
    p = Path(path).expanduser()
    return any((p / item).exists() for item in SETUP_ITEMS)


def _copy_missing(src: Path, dst: Path, rel: str, created: list, kept: list):
    """Copy src -> dst file by file, never overwriting (recorded relative to the workspace)."""
    if src.is_dir():
        for f in sorted(src.rglob("*")):
            if f.is_file() and not (set(f.relative_to(src).parts) & _IGNORE):
                _copy_missing(f, dst / f.relative_to(src), f"{rel}/{f.relative_to(src)}", created, kept)
        return
    if dst.exists():
        kept.append(rel)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    created.append(rel)


def change_workspace(old, new, mode: str, template: Path = TEMPLATE_DIR) -> dict:
    """Prepare `new` as the workspace, carrying the setup over from `old`.

    mode "copy": copy CLAUDE.md, .claude/agents, .claude/skills and the Claude Code project memory
                 (~/.claude/projects/<slug>/memory) into the new folder, never overwriting anything.
    mode "move": the same, then remove what was carried from the old folder. Items the new folder
                 already had are left in BOTH places (nothing is ever lost).
    mode "fresh": fill the new folder from the template (init_workspace), old folder untouched.
    Returns {"path", "mode", "created": [...], "kept": [...], "moved": [...], "memory": bool}.
    """
    if mode not in CHOICES:
        raise ValueError(f"mode must be one of {CHOICES}")
    old, new = Path(old).expanduser(), Path(new).expanduser()
    if new.exists() and not new.is_dir():
        raise NotADirectoryError(f"not a folder: {new}")
    if mode == "fresh":
        res = init_workspace(new, template)
        return {"path": str(new), "mode": mode, "created": res["created"], "kept": res["kept"],
                "moved": [], "memory": False}
    if old.resolve() == new.resolve():
        raise ValueError("That's already the workspace folder.")
    created_folder = not new.exists()
    new.mkdir(parents=True, exist_ok=True)
    created, kept, moved = [], [], []
    pairs = [(old / item, new / item, item) for item in SETUP_ITEMS]
    mem_src, mem_dst = memory_dir(old), memory_dir(new)
    pairs.append((mem_src, mem_dst, "memory"))
    for src, dst, rel in pairs:
        if not src.exists():
            continue
        before = len(kept)
        if mode == "move" and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            moved.append(rel)
            continue
        _copy_missing(src, dst, rel, created, kept)
        if mode == "move" and len(kept) == before:
            # everything was copied: remove the old copy (files only from what we carried)
            if src.is_dir():
                shutil.rmtree(src)
            else:
                src.unlink()
            moved.append(rel)
    if created_folder:
        _git_init(new)
    return {"path": str(new), "mode": mode, "created": created, "kept": kept, "moved": moved,
            "memory": mem_src.is_dir() or mem_dst.is_dir()}


if __name__ == "__main__":
    target = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else DEFAULT_WORKSPACE
    created = ensure_workspace(target)
    print(f"Workspace {'created' if created else 'already exists (left as is)'}: {target}")
