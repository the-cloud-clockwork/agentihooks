import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def kubectl() -> None:
    args = sys.argv[1:]
    assert args[:3] == ["exec", "proof", "-c"]
    assert args[4:6] == ["--", "python3"]
    home = Path(os.environ["MARKER_HOME"])
    container = "shared" if os.environ["SHARED_MARKER"] == "yes" else args[3]
    marker = home / container / "hive-ready"
    command = [part.replace("/tmp/hive-ready", str(marker)) for part in args[6:]]
    result = subprocess.run(
        [sys.executable, *command],
        env={**os.environ, "HIVE_READY_FILE": str(marker)},
        check=False,
    )
    if os.environ["BEAT_AFTER_EXEC"] == "yes":
        for container_home in home.iterdir():
            if container_home.is_dir():
                (container_home / "hive-ready").touch()
    raise SystemExit(result.returncode)


@pytest.mark.feature("hive-image-marker-proof-steady")
@pytest.mark.parametrize("shared", [False, True], ids=["private", "shared"])
@pytest.mark.parametrize("beats", [False, True], ids=["quiet", "every-exec"])
def test_marker_proof_accepts_only_private_markers_despite_beats(tmp_path: Path, shared: bool, beats: bool) -> None:
    for container in ("shared",) if shared else ("masters", "worker-hive"):
        directory = tmp_path / container
        directory.mkdir()
        (directory / "hive-ready").touch()
    executable = tmp_path / "kubectl"
    executable.write_text(
        f'#!/usr/bin/env bash\nset -euo pipefail\nexec {shlex.quote(sys.executable)} {shlex.quote(__file__)} "$@"\n'
    )
    executable.chmod(0o755)
    source = (ROOT / "deploy/worker/kind-proof.sh").read_text()
    start = 'kubectl exec "$masters_pod" -c masters -- python3 -m scripts.hive.rollout ready'
    end = 'kubectl exec "$masters_pod" -c masters -- agentihooks hive drain'
    block = source[source.index(start) : source.index(end)]
    result = subprocess.run(
        ["bash", "-c", "set -euo pipefail\nmasters_pod=proof\n" + block],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(ROOT),
            "MARKER_HOME": str(tmp_path),
            "SHARED_MARKER": "yes" if shared else "no",
            "BEAT_AFTER_EXEC": "yes" if beats else "no",
        },
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert (result.returncode == 0) is not shared, result.stdout + result.stderr


if __name__ == "__main__":
    kubectl()
