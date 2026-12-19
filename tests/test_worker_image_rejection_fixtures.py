import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ("missing-checksum", "unsupported-architecture", "mismatched-binary")


def fixture_writer() -> str:
    smoke = (ROOT / "docker/swarm-node/smoke.sh").read_text()
    return smoke.split("\"$rejection\" <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]


def observed(path: Path) -> tuple[int, int]:
    status = path.stat()
    return status.st_size, int(status.st_mtime)


@pytest.mark.feature("worker-rejection-fixtures-resend-their-files")
def test_every_rejection_fixture_differs_in_size_or_whole_second_time(tmp_path: Path) -> None:
    lock = tmp_path / "docker/swarm-node/versions.lock"
    policy = tmp_path / "scripts/packaging/herdr.json"
    lock.parent.mkdir(parents=True)
    policy.parent.mkdir(parents=True)
    lock.write_bytes((ROOT / "docker/swarm-node/versions.lock").read_bytes())
    policy.write_bytes((ROOT / "scripts/packaging/herdr.json").read_bytes())
    (lock.parent / "herdr.json").symlink_to("../../scripts/packaging/herdr.json")
    writer = fixture_writer()
    started = time.time()
    seen = []
    for fixture in FIXTURES:
        subprocess.run([sys.executable, "-", str(lock), fixture], input=writer, text=True, check=True)
        seen.append((observed(lock), observed(policy)))
    finished = time.time()
    lock.with_suffix(".original").replace(lock)
    policy.with_suffix(".original").replace(policy)
    seen.append((observed(lock), observed(policy)))
    for index in (0, 1):
        assert len({entry[index] for entry in seen}) == len(seen), seen
    clock = range(int(started) - 1, int(finished) + 2)
    assert not [pair for entry in seen[:-1] for pair in entry if pair[1] in clock], seen
