import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import type_env, type_gate


@pytest.mark.feature("prepush-refresh-types-integration")
def test_refresh_types_runs_the_pinned_environment_and_writes_only_its_scope(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    root.mkdir()
    source = Path(__file__).resolve().parents[1]
    for name in (
        "scripts/ci_prepush/__init__.py",
        "scripts/ci_prepush/__main__.py",
        "scripts/ci_mutation/scope.py",
        "scripts/type_env.py",
        "scripts/type_gate.py",
        *type_env.INPUTS[1:],
    ):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    for name in ("scripts/__init__.py", "scripts/ci_mutation/__init__.py", "hooks/__init__.py"):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("")
    settings = (source / "pyproject.toml").read_text().split("[tool.basedpyright]", 1)[1].split("\n[", 1)[0]
    (root / "pyproject.toml").write_text(
        '[project]\nname = "prepush-type-integration"\nversion = "0.0.0"\nrequires-python = ">=3.12"\n'
        f'[project.optional-dependencies]\ndev = ["basedpyright=={type_gate.BASEDPYRIGHT_VERSION}"]\nall = []\n'
        '[build-system]\nrequires = ["setuptools>=80"]\nbuild-backend = "setuptools.build_meta"\n'
        '[tool.setuptools.packages.find]\ninclude = ["hooks*", "scripts*"]\n'
        f"[tool.basedpyright]{settings}"
    )
    for name, text in {
        "changed": "def value() -> str:\n    return 1\n",
        "direct": "from hooks.changed import value\n\nresult: int = value()\n",
        "edited": "def value() -> str:\n    return 1\n",
        "unrelated": "def value() -> str:\n    return 1\n",
        "transitive": "from hooks.direct import result\n\nvalue: int = result\n",
    }.items():
        (root / "hooks" / f"{name}.py").write_text(text)
    baseline = root / type_gate.BASELINE
    baseline.parent.mkdir()
    recorded = {
        "hooks/changed.py": 1,
        "hooks/direct.py": 1,
        "hooks/edited.py": 1,
        "hooks/transitive.py": 8,
        "hooks/unrelated.py": 7,
    }
    baseline.write_text(json.dumps(recorded))
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "UV_CACHE_DIR": str(home / "uv"),
        "GIT_CONFIG_GLOBAL": str(home / "gitconfig"),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    git = [
        "git",
        "-C",
        str(root),
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "user.name=CI",
        "-c",
        "user.email=ci@example.invalid",
    ]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "Base"]):
        subprocess.run([*git, *args], env=env, check=True, capture_output=True, text=True)
    base = subprocess.run(
        [*git, "rev-parse", "HEAD"], env=env, check=True, capture_output=True, text=True
    ).stdout.strip()
    (root / "hooks/changed.py").write_text("def value() -> int:\n    return 1\n")
    recorded["hooks/edited.py"] = 0
    baseline.write_text(json.dumps(recorded))
    for args in (["add", "."], ["commit", "-qm", "Change source and baseline"]):
        subprocess.run([*git, *args], env=env, check=True, capture_output=True, text=True)
    command = [sys.executable, "-m", "scripts.ci_prepush", "--refresh-types", "--base", base]
    clean = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=180)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    python = home / ".cache/agentihooks/type-env" / type_env.key(root) / "bin/python"
    version = subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            "import importlib.metadata, sys; print(sys.version_info[:2]); print(importlib.metadata.version('basedpyright'))",
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert version.stdout.splitlines() == ["(3, 12)", type_gate.BASEDPYRIGHT_VERSION]
    expected = {"hooks/edited.py": 1, "hooks/transitive.py": 8, "hooks/unrelated.py": 7}
    assert json.loads(baseline.read_text()) == expected
    (root / "hooks/new.py").write_text("def value() -> str:\n    return 1\n")
    red = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=180)
    assert red.returncode == 1, red.stdout + red.stderr
    assert "hooks/new.py has 1 type errors, more than the 0 the base allows" in red.stdout
    assert json.loads(baseline.read_text()) == expected
