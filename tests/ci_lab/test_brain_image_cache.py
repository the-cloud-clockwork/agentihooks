import hashlib
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("lab-env-carries-brain-package")
@pytest.mark.parametrize("corrupt", [False, True])
def test_the_image_retains_only_a_hash_verified_brain_archive(tmp_path: Path, corrupt: bool) -> None:
    archive = tmp_path / "brain.tar.gz"
    archive.write_bytes(b"pinned brain source")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    lock = tmp_path / "brain.lock"
    lock.write_text(f"agentibrain @ {archive.as_uri()} --hash=sha256:{digest}\n")
    if corrupt:
        archive.write_bytes(b"changed source")
    cache = tmp_path / "cache"
    cache.mkdir()
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/ci_lab/brain_image.sh"), str(lock), str(cache)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert (result.returncode != 0) == corrupt, result.stderr
    marker = cache / "lockfile.sha256"
    if corrupt:
        assert not marker.exists()
    else:
        assert (cache / f"{digest}.tar.gz").read_bytes() == archive.read_bytes()
        assert marker.read_text().strip() == hashlib.sha256(lock.read_bytes()).hexdigest()
        assert (cache / "warmed-lock").read_bytes() == marker.read_bytes()
