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
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "workspace-template"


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


if __name__ == "__main__":
    target = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else DEFAULT_WORKSPACE
    created = ensure_workspace(target)
    print(f"Workspace {'created' if created else 'already exists (left as is)'}: {target}")
