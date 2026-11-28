"""The orchestrator workspace: the folder the voice agent (orchestrator) runs in.

It holds CLAUDE.md plus .claude/agents/ and .claude/skills/. A new one is copied from
workspace-template/ in this repo and git-init'd. An existing folder is never overwritten.

  .venv/bin/python app/workspace.py [PATH]    # create PATH (default ~/claude-orchestrator) if missing
"""

import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_WORKSPACE = Path.home() / "claude-orchestrator"
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "workspace-template"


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
    shutil.copytree(template, path, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__", ".git"))
    if shutil.which("git"):
        try:
            subprocess.run(["git", "init", "-q"], cwd=path, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass  # a workspace without git still works
    return True


if __name__ == "__main__":
    target = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else DEFAULT_WORKSPACE
    created = ensure_workspace(target)
    print(f"Workspace {'created' if created else 'already exists (left as is)'}: {target}")
