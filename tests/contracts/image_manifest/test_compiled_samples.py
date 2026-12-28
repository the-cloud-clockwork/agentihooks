import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[3]
PACKAGES = Path("opt/venv/lib/python3.12/site-packages")
SCAN = ["bash", str(ROOT / "docker/swarm-node/scan.sh")]
FOLDED = 'value = "ghp_" + "A" * 36\nstrict = "xoxb-" + "1234567890-abcdef"\n'
pytestmark = [pytest.mark.usefixtures("scanner"), pytest.mark.timeout(func_only=True)]


@pytest.fixture(scope="module")
def scanner() -> None:
    subprocess.run([*SCAN, "--pull-scanner"], check=True, timeout=180)


@pytest.fixture(scope="module", autouse=True)
def timed() -> Iterator[None]:
    import time
    import warnings

    def wrap(real, name):
        def call(*args, **kwargs):
            start = time.monotonic()
            try:
                return real(*args, **kwargs)
            finally:
                words = " ".join(map(str, args[0])) if isinstance(args[0], list) else str(args[0])
                warnings.warn(f"MEASURED {name} {time.monotonic() - start:.2f}s {words}", stacklevel=2)

        return call

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(subprocess, "run", wrap(subprocess.run, "run"))
        patch.setattr(shutil, "copytree", wrap(shutil.copytree, "copy"))
        yield


@contextmanager
def built(folder: Path) -> Iterator[str]:
    packages, image = folder / PACKAGES, f"compiled-samples:{uuid4().hex[:12]}"
    subprocess.run([sys.executable, "-m", "compileall", "-q", "-j", "2", str(packages)], check=True, timeout=120)
    (folder / "Dockerfile").write_text("FROM scratch\nCOPY opt/ /opt/\n")
    build = ["docker", "build", "--quiet", "--tag", image, str(folder)]
    try:
        subprocess.run(build, check=True, capture_output=True, timeout=120)
        yield image
    finally:
        subprocess.run(["docker", "rmi", "--force", image], capture_output=True, timeout=60)


@pytest.fixture(scope="module")
def shipped(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, str]]:
    folder = tmp_path_factory.mktemp("shipped")
    for package in ("hooks", "scripts"):
        shutil.copytree(ROOT / package, folder / PACKAGES / package, ignore=shutil.ignore_patterns("__pycache__"))
    with built(folder) as image:
        yield folder, image


def scanned(image: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    with TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as out:
        done = subprocess.run([*SCAN, image, out], capture_output=True, text=True, timeout=180)
        assert done.returncode in (0, 1), done.stderr
        return done, Path(out, "findings.txt").read_text().splitlines()


@pytest.mark.docker
@pytest.mark.feature("worker-image-compiled-samples")
def test_the_image_scan_finds_no_sample_in_the_compiled_shipped_files(shipped: tuple[Path, str]) -> None:
    folder, image = shipped
    done, findings = scanned(image)
    assert list((folder / PACKAGES / "scripts/feature_checks/__pycache__").glob("drill_log.*.pyc"))
    assert findings == []
    assert done.returncode == 0


@pytest.mark.docker
@pytest.mark.feature("worker-image-compiled-samples")
def test_the_image_scan_refuses_samples_that_python_joins_when_it_compiles(tmp_path: Path) -> None:
    source = tmp_path / PACKAGES / "scripts/folded.py"
    source.parent.mkdir(parents=True)
    source.write_text(FOLDED)
    with built(tmp_path) as image:
        done, findings = scanned(image)
    assert done.returncode == 1
    assert sorted(line.split()[0] for line in findings) == ["github-pat", "slack-access-token"]
    assert all(line.endswith(".pyc") for line in findings)
