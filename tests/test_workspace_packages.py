import shutil
import subprocess
import venv
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.lifecycle import reinstall


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, check=True, timeout=60).stdout.strip()


def _project(folder: Path, name: str) -> Path:
    folder.mkdir()
    shutil.copyfile(Path(__file__).parent / "fixtures/workspace_packages/backend.py", folder / "backend.py")
    (folder / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "1.0"\n'
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
    )
    return folder


def _entries(python: str) -> str:
    return _run(
        [
            python,
            "-c",
            "from importlib.metadata import distribution; "
            "print(','.join(sorted(e.name for name in ('fleet-fixture', 'unrelated-sentinel') "
            "for e in distribution(name).entry_points if e.group == 'agentihooks.connectors')))",
        ]
    )


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path, Path, Mock]:
    from hooks import config

    environment = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(environment)
    python = str(environment / "bin/python")
    fleet = _project(tmp_path / "fleet", "fleet-fixture")
    other = _project(tmp_path / "other", "unrelated-sentinel")
    ambient = _project(tmp_path / "ambient", "ambient-connector")
    project = ambient / "pyproject.toml"
    project.write_text(
        project.read_text()
        + '\n[project.entry-points."agentihooks.connectors"]\nproject-rules = "backend:build_editable"\n'
    )
    for folder in (fleet, other, ambient):
        _run(["uv", "pip", "install", "--python", python, "--no-deps", "--editable", str(folder)])
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr(reinstall, "decide", lambda repo: reinstall.Decision.UP_TO_DATE)
    monkeypatch.setattr(reinstall, "load_notified", lambda: {})
    monkeypatch.setattr(reinstall, "save_notified", lambda state: None)
    monkeypatch.setattr(reinstall, "refresh_rules", lambda *args: True)
    init = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "run_init", init)
    return python, fleet, other, init


@pytest.mark.feature("workspace-editable-metadata")
def test_the_hourly_sweep_refreshes_a_new_editable_entry_point_and_preserves_other_packages(
    workspace: tuple[str, Path, Path, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    python, fleet, other, init = workspace
    assert _entries(python) == ""
    sentinel = _run(
        [
            python,
            "-c",
            "from importlib.metadata import distribution; print(distribution('unrelated-sentinel').read_text('RECORD'))",
        ]
    )
    project = fleet / "pyproject.toml"
    project.write_text(
        project.read_text() + '\n[project.entry-points."agentihooks.connectors"]\nbrain = "backend:build_editable"\n'
    )
    assert _entries(python) == ""
    reinstall.run_sweep(python, fleet, [fleet], "")
    assert _entries(python) == "brain"
    init.assert_called_once_with(python, fleet)
    assert (
        _run(
            [
                python,
                "-c",
                "from importlib.metadata import distribution; print(distribution('unrelated-sentinel').read_text('RECORD'))",
            ]
        )
        == sentinel
    )
    from scripts import workspace_packages

    install = Mock(side_effect=AssertionError("unchanged package was reinstalled"))
    monkeypatch.setattr(workspace_packages, "call", install)
    init.reset_mock()
    reinstall.run_sweep(python, fleet, [fleet], "")
    init.assert_not_called()
    install.assert_not_called()
    assert (other / "pyproject.toml").exists()


@pytest.mark.feature("workspace-editable-metadata")
def test_a_failed_package_refresh_is_reported_and_retried_on_the_next_hourly_sweep(
    workspace: tuple[str, Path, Path, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    python, fleet, _other, init = workspace
    from scripts import workspace_packages

    actual = workspace_packages.call
    monkeypatch.setattr(workspace_packages, "call", Mock(side_effect=RuntimeError("fixture build failed")))
    reinstall.run_sweep(python, fleet, [fleet], "")
    init.assert_not_called()
    assert any("fixture build failed" in error for error in reinstall._errors)
    monkeypatch.setattr(workspace_packages, "call", actual)
    reinstall.run_sweep(python, fleet, [fleet], "")
    init.assert_called_once_with(python, fleet)


@pytest.mark.feature("workspace-editable-metadata")
def test_a_package_outside_the_compiled_fleet_is_left_alone(workspace: tuple[str, Path, Path, Mock]) -> None:
    python, fleet, other, _init = workspace
    project = other / "pyproject.toml"
    project.write_text(
        project.read_text() + '\n[project.entry-points."agentihooks.connectors"]\nother = "backend:build_editable"\n'
    )
    reinstall.run_sweep(python, fleet, [fleet], "")
    assert _entries(python) == ""
