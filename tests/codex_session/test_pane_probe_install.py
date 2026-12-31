import os
import shutil
import subprocess
import sys
import sysconfig
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

import pytest
from packaging.requirements import Requirement


@pytest.fixture(scope="module")
def probe_wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("pane-probe-wheel")
    root = Path(__file__).resolve().parents[2]
    source = output / "source"
    source.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy2(root / name, source / name)
    for name in ("hooks", "scripts", "profiles"):
        shutil.copytree(root / name, source / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    built = subprocess.run(
        ["uv", "build", "--wheel", "--no-build-isolation", "--python", sys.executable, "--out-dir", str(output)],
        cwd=source,
        env={
            **os.environ,
            "SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS": "0.0.0",
            "UV_OFFLINE": "true",
            "UV_CACHE_DIR": str(output / "uv-cache"),
        },
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    return next(output.glob("*.whl"))


@pytest.mark.feature("dead-pane-watch-installed-interpreter")
@pytest.mark.parametrize("installation", ["tool", "image-prefix"])
def test_pane_probe_is_carried_by_tool_and_image_installations(
    probe_wheel: Path, tmp_path: Path, installation: str
) -> None:
    environ = {
        **os.environ,
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_OFFLINE": "true",
        "UV_CACHE_DIR": str(tmp_path / "uv-cache"),
    }
    if installation == "tool":
        environ.pop("PYTHONPATH", None)
        with ZipFile(probe_wheel) as wheel:
            metadata = BytesParser().parsebytes(
                wheel.read(next(name for name in wheel.namelist() if name.endswith(".dist-info/METADATA")))
            )
        excluded = tmp_path / "probe-dependencies.txt"
        excluded.write_text(
            "".join(f"{Requirement(str(requirement)).name}\n" for requirement in metadata.get_all("Requires-Dist", []))
        )
        argv = [
            "uv",
            "tool",
            "install",
            "--python",
            sys.executable,
            "--excludes",
            str(excluded),
            f"{probe_wheel}[all]",
        ]
        command = tmp_path / "bin" / "agentihooks-pane-probe"
    else:
        prefix = tmp_path / "package"
        argv = [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--prefix",
            str(prefix),
            "--no-deps",
            str(probe_wheel),
        ]
        command = prefix / "bin" / "agentihooks-pane-probe"
        environ["PYTHONPATH"] = sysconfig.get_path("purelib", vars={"base": str(prefix), "platbase": str(prefix)})
    installed = subprocess.run(
        argv, cwd=tmp_path, env=environ, capture_output=True, text=True, timeout=180, check=False
    )
    assert installed.returncode == 0, installed.stderr
    completed = subprocess.run(
        [str(command), "--help"],
        cwd=tmp_path,
        env={**environ, "PATH": str(tmp_path / "empty")},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "probe" in completed.stdout
    assert "--session" in completed.stdout
