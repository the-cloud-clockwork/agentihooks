"""Live check that a run from a git worktree beside an installed package leaves the one shared Codex hook script alone,
so the hooks of every Codex session still run once that worktree is gone. The real script is played in a new home."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
EVENT = {
    "hook_event_name": "PreToolUse",
    "tool_name": "Bash",
    "tool_input": {"command": "true"},
    "session_id": "codex-hooks-outlive-worktree",
}
WRITE = (
    "import sys; from scripts.targets import codex_target; print(codex_target.wrapper_text({}, sys.executable), end='')"
)
REFRESH = "from scripts.targets import codex_target; print(codex_target.__file__, codex_target.refresh_wrapper())"


def _wheel(folder: Path) -> Path:
    """The record a wheel leaves beside its code, which names no checkout."""
    info = folder / "agentihooks-2.0.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: agentihooks\nVersion: 2.0.0\n")
    service = folder / "scripts" / "scheduler" / "service.py"
    service.parent.mkdir(parents=True)
    service.touch()
    return folder


def _worktree(folder: Path) -> Path:
    for name in ("hooks", "profiles", "scripts"):
        shutil.copytree(ROOT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
    (folder / ".git").write_text("gitdir: /made/up\n")
    return folder


def _python(code: str, cwd: Path, environ: dict[str, str]) -> str:
    command = [sys.executable, "-c", code]
    done = subprocess.run(command, cwd=cwd, env=environ, capture_output=True, text=True, timeout=SECONDS, check=True)
    return done.stdout


def _hook(script: Path, environ: dict[str, str]) -> int:
    done = subprocess.run(
        [str(script)], input=json.dumps(EVENT), env=environ, capture_output=True, text=True, timeout=SECONDS
    )
    return done.returncode


def played(folder: Path) -> bool:
    """Whether the hook script answers and logs the command after a worktree that refreshed it is removed."""
    home, tree = folder / "home", _worktree(folder / "worktree")
    script = home / ".codex" / "agentihooks-hook.sh"
    script.parent.mkdir(parents=True)
    state = home / ".agentihooks" / "state.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"targets": {"global": {"codex": {"profile": "default"}}}}))
    environ = {"HOME": str(home), "PATH": os.defpath}
    script.write_text(_python(WRITE, ROOT, environ))
    script.chmod(0o755)
    search = os.pathsep.join([str(tree), str(_wheel(folder / "site-packages"))])
    ran = _python(REFRESH, folder, {**environ, "PYTHONPATH": search})
    shutil.rmtree(tree)
    log = home / ".agentihooks" / "logs" / "hooks.log"
    return ran.startswith(str(tree)) and _hook(script, environ) == 0 and "Pre tool use: Bash" in log.read_text()


def kept() -> bool:
    with TemporaryDirectory() as folder:
        return played(Path(folder).resolve())
