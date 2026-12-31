import json
import os
import shlex
import subprocess
import sys
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ("Dockerfile", "deploy/worker/Dockerfile", "docker/swarm-node/Dockerfile", "docker/ci-lab/Dockerfile")


def _package_sources(root: Path) -> list[Path]:
    settings = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["setuptools"]
    sources = [Path(name.replace(".", "/")).with_suffix(".py") for name in settings.get("py-modules", [])]
    for package in settings.get("packages", {}).get("find", {}).get("include", []):
        sources.extend(path.relative_to(root) for path in (root / package.rstrip("*")).glob("*.py"))
    return sources


def _unavailable_sources(root: Path, image: str) -> list[Path]:
    dockerfile = root / image
    ignore = dockerfile.with_name(dockerfile.name + ".dockerignore")
    rules = (ignore if ignore.exists() else root / ".dockerignore").read_text().splitlines()
    instructions = dockerfile.read_text().replace("\\\n", " ").splitlines()
    copied = []
    for line in instructions:
        words = shlex.split(line)
        if words and words[0] == "COPY" and not any(word.startswith("--from=") for word in words):
            copied.extend(Path(word.rstrip("/")) for word in words[1:-1] if not word.startswith("--"))
    whole_context = any("type=bind,source=.," in line for line in instructions)
    missing = []
    for source in _package_sources(root):
        included = True
        for rule in rules:
            if not rule or rule.startswith("#"):
                continue
            pattern = rule.removeprefix("!").strip("/")
            if fnmatchcase(source.as_posix(), pattern) or any(
                fnmatchcase(parent.as_posix(), pattern) for parent in source.parents if parent != Path(".")
            ):
                included = rule.startswith("!")
        if not included or not (whole_context or any(source.is_relative_to(folder) for folder in copied)):
            missing.append(source)
    return missing


@pytest.mark.feature("plain-linux-runtime")
@pytest.mark.parametrize("image", IMAGES)
def test_every_image_context_carries_all_declared_python_sources(image: str) -> None:
    assert _unavailable_sources(ROOT, image) == []


@pytest.mark.feature("plain-linux-runtime")
@pytest.mark.parametrize("failure", ["ignored", "uncopied"])
def test_image_context_check_refuses_an_unavailable_declared_module(tmp_path: Path, failure: str) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.setuptools]\npy-modules = ["missing_helper"]\n')
    (tmp_path / "missing_helper.py").write_text("")
    (tmp_path / ".dockerignore").write_text("**\n" if failure == "ignored" else "")
    source = "missing_helper.py" if failure == "ignored" else "README.md"
    (tmp_path / "Dockerfile").write_text(f"FROM python:3.12\nCOPY {source} /app/\n")
    assert _unavailable_sources(tmp_path, "Dockerfile") == [Path("missing_helper.py")]


@pytest.mark.feature("plain-linux-runtime")
def test_startup_works_with_only_the_existing_editable_package_roots(tmp_path: Path) -> None:
    for package in ("hooks", "scripts", "profiles"):
        (tmp_path / package).symlink_to(ROOT / package, target_is_directory=True)
    code = (
        f"import os,runpy,sys; sys.path.insert(0, {str(tmp_path)!r}); import scripts; "
        f"helper=runpy.run_path({str(tmp_path / 'hooks/environment.py')!r}); "
        "assert helper['clean'](os.environ)['PATH']=='/usr/bin:/bin'; "
        "assert os.environ['PATH']=='/usr/bin:/bin'"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code],
        cwd=tmp_path,
        env={
            "GITHUB_ACTIONS": "true",
            "HOME": str(tmp_path),
            "GH_CONFIG_DIR": str(tmp_path / "gh"),
            "PATH": "/usr/bin:/mnt/c/Windows:/bin",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("plain-linux-runtime")
@pytest.mark.parametrize(
    "path", ["/mnt/c:/bin", "/mnt/Z/a:/mnt/data/bin", "/mnt/ç/bin:/usr/bin", "/mnt//c/./a::/bin", "/mnt/cc:/mnt/a-b"]
)
def test_script_startup_matches_the_pure_path_helper(path: str) -> None:
    from profiles.environment import clean_environment

    code = "import json,os,scripts; print(json.dumps(os.environ['PATH']))"
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "GITHUB_ACTIONS": "true", "PATH": path},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert json.loads(done.stdout) == clean_environment({"PATH": path})["PATH"]


@pytest.mark.feature("plain-linux-runtime")
def test_herdr_source_overlay_carries_every_shipped_package(tmp_path: Path) -> None:
    script = (ROOT / "deploy/helm/agentihooks-swarm/ci/hive-herdr-proof.sh").read_text()
    staging = next(line for line in script.splitlines() if line.startswith("cp -a "))
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
    for pattern in settings["packages"]["find"]["include"]:
        package = pattern.rstrip("*")
        assert f'"$root/{package}"' in staging
        (tmp_path / package).symlink_to(ROOT / package, target_is_directory=True)
    (tmp_path / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
    (tmp_path / ".dockerignore").write_text("")
    (tmp_path / "Dockerfile").write_text(script.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0])
    assert _unavailable_sources(tmp_path, "Dockerfile") == []
