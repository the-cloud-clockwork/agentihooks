import os
import shutil
import subprocess
from pathlib import Path

from tests.test_worktree_skill import _isolated_bin


def test_probe(tmp_path: Path) -> None:
    found = shutil.which("git")
    assert found
    head = Path(found).read_bytes()[:300]
    bare = _isolated_bin(tmp_path / "bin")
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    env = {"PATH": str(bare), "HOME": str(tmp_path)}
    command = ["git", "-C", str(tmp_path / "repo"), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    done = subprocess.run([str(bare / "git"), *command[1:]], env=env, capture_output=True, text=True)
    raise AssertionError(
        f"PROBE which={found} real={os.path.realpath(found)} head={head!r} code={done.returncode} out={done.stdout!r} err={done.stderr!r}"
    )
