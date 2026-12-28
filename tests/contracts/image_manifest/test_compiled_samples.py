import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[3]
PACKAGES = Path("opt/venv/lib/python3.12/site-packages")
FOLDED = 'value = "ghp_" + "A" * 36\nstrict = "xoxb-" + "1234567890-abcdef"\n'


def scanned(folder: Path) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Compile the packages of a folder, put them in an image and scan it with the scan of the worker image."""
    packages, image, out = folder / PACKAGES, f"compiled-samples:{uuid4().hex[:12]}", folder / "out"
    subprocess.run([sys.executable, "-m", "compileall", "-q", "-j", "2", str(packages)], check=True, timeout=120)
    (folder / "Dockerfile").write_text("FROM scratch\nCOPY opt/ /opt/\n")
    build = ["docker", "build", "--quiet", "--tag", image, str(folder)]
    subprocess.run(build, check=True, capture_output=True, timeout=120)
    try:
        scan = ["bash", str(ROOT / "docker/swarm-node/scan.sh"), image, str(out)]
        done = subprocess.run(scan, capture_output=True, text=True, timeout=180)
    finally:
        subprocess.run(["docker", "rmi", "--force", image], check=True, capture_output=True, timeout=60)
    assert done.returncode in (0, 1), done.stderr
    return done, (out / "findings.txt").read_text().splitlines()


@pytest.mark.docker
@pytest.mark.feature("worker-image-compiled-samples")
def test_the_image_scan_finds_no_sample_in_the_compiled_shipped_files(tmp_path: Path) -> None:
    for package in ("hooks", "scripts"):
        shutil.copytree(ROOT / package, tmp_path / PACKAGES / package, ignore=shutil.ignore_patterns("__pycache__"))
    done, findings = scanned(tmp_path)
    assert list((tmp_path / PACKAGES / "scripts/feature_checks/__pycache__").glob("drill_log.*.pyc"))
    assert findings == []
    assert done.returncode == 0


@pytest.mark.docker
@pytest.mark.feature("worker-image-compiled-samples")
def test_the_image_scan_refuses_samples_that_python_joins_when_it_compiles(tmp_path: Path) -> None:
    source = tmp_path / PACKAGES / "scripts/folded.py"
    source.parent.mkdir(parents=True)
    source.write_text(FOLDED)
    done, findings = scanned(tmp_path)
    assert done.returncode == 1
    assert sorted(line.split()[0] for line in findings) == ["github-pat", "slack-access-token"]
    assert all(line.endswith(".pyc") for line in findings)
