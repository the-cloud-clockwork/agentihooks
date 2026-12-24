import json
import os
import subprocess
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

pytestmark = [pytest.mark.docker, pytest.mark.xdist_group("release-race")]

ROOT = Path(__file__).resolve().parents[3]
FIXED = ROOT / "docker/swarm-node/release.sh"
BEFORE = Path(__file__).with_name("release_before_fix.sh")
SEED, OLDER, NEWER = "v9.1.6", "v9.1.7", "v9.1.8"
OFFSETS = [0.0, 0.1, 0.2, 0.4, 0.7, 1.0, 1.5, 2.0, 2.5, 3.0]


def _run(*command: str) -> str:
    done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, f"{command}: {done.stdout}{done.stderr}"
    return done.stdout.strip()


def _digest(image: str) -> str:
    return _run("docker", "buildx", "imagetools", "inspect", "--format", "{{.Manifest.Digest}}", image)


@pytest.fixture(scope="module")
def registry(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    name = f"release-race-{uuid.uuid4().hex[:8]}"
    _run("docker", "run", "-d", "--name", name, "-p", "127.0.0.1::5000", "mirror.gcr.io/library/registry:2")
    try:
        port = _run("docker", "port", name, "5000/tcp").splitlines()[0].rsplit(":", 1)[1]
        host = f"localhost:{port}"
        for release in (SEED, OLDER, NEWER):
            context = tmp_path_factory.mktemp("image")
            (context / "Dockerfile").write_text("FROM scratch\nCOPY release /release\n")
            (context / "release").write_text(release)
            image = f"{host}/source:{release}"
            _run("docker", "build", "-q", "-t", image, str(context))
            for attempt in range(10):
                if subprocess.run(["docker", "push", "-q", image], capture_output=True).returncode == 0:
                    break
                time.sleep(1)
            else:
                pytest.fail(f"{image} was never pushed")
        yield host
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _race(host: str, script: Path, tools: Path, first: str, second: str, offset: float) -> dict[str, object]:
    repository = f"{host}/race-{uuid.uuid4().hex[:12]}"
    copies = {SEED.removeprefix("v"): SEED, "release": SEED, f"sha-{OLDER}": OLDER, f"sha-{NEWER}": NEWER}
    for tag, source in copies.items():
        _run("docker", "buildx", "imagetools", "create", "--tag", f"{repository}:{tag}", f"{host}/source:{source}")
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"}

    def start(release: str) -> subprocess.Popen[str]:
        command = ["bash", str(script), repository, release, release]
        return subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    leader = start(first)
    time.sleep(offset)
    follower = start(second)
    logs = [run.communicate(timeout=120)[0] for run in (leader, follower)]
    held = _digest(f"{repository}:release")
    older, newer = (_digest(f"{repository}:{release.removeprefix('v')}") for release in (OLDER, NEWER))
    assert older != newer
    return {
        "first": first,
        "offset": offset,
        "exits": [leader.returncode, follower.returncode],
        "release_holds": {newer: NEWER, older: OLDER}.get(held, held),
        "last_lines": [log.strip().splitlines()[-1:] for log in logs],
    }


def _races(host: str, script: Path, tmp_path: Path) -> list[dict[str, object]]:
    git = tmp_path / "git"
    lines = "".join(f"{'a' * 40}\\trefs/tags/{release}\\n" for release in (SEED, OLDER, NEWER))
    git.write_text(f"#!/usr/bin/env bash\nprintf '{lines}'\n")
    git.chmod(0o755)
    rounds = [(first, second, gap) for gap in OFFSETS for first, second in ((OLDER, NEWER), (NEWER, OLDER))]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda order: _race(host, script, tmp_path, *order), rounds))
    if report := os.environ.get("PROOF_REPORT_DIR"):
        Path(report).mkdir(parents=True, exist_ok=True)
        (Path(report) / f"race-{script.stem}.json").write_text(json.dumps(results, indent=1))
    return results


def test_overlapping_releases_leave_the_release_tag_on_the_newer_one(registry: str, tmp_path: Path) -> None:
    results = _races(registry, FIXED, tmp_path)
    assert len(results) == 20
    assert [row for row in results if row["exits"] != [0, 0] or row["release_holds"] != NEWER] == []


def test_the_script_before_the_fix_leaves_the_older_release_at_least_once(registry: str, tmp_path: Path) -> None:
    results = _races(registry, BEFORE, tmp_path)
    assert [row for row in results if row["exits"] == [0, 0] and row["release_holds"] == OLDER] != []
