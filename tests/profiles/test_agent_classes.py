from pathlib import Path

import pytest

from scripts.profiles import render


def manifest(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    manifest(tmp_path, "profiles/engineer/profile.yml", "otel: {agent_class: engineer}")
    manifest(tmp_path, "profiles/package/roles/cicd/profile.yml", "otel: {agent_class: ci}")
    manifest(tmp_path, "profiles/headed/profile.yml", "kind: overlay")
    manifest(tmp_path, "agents/tax_runner/package/command.yml", "otel: {agent_class: tax-runner}")
    return tmp_path


@pytest.mark.feature("agent-class-count")
def test_the_command_lists_the_class_of_every_profile_and_agent_package(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert render.main(["classes", str(checkout)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "tax-runner  agents/tax_runner/package/command.yml",
        "engineer  profiles/engineer/profile.yml",
        "overlay  profiles/headed/profile.yml",
        "ci  profiles/package/roles/cicd/profile.yml",
    ]


@pytest.mark.feature("agent-class-count")
def test_the_command_fails_on_every_manifest_without_a_valid_class(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest(checkout, "profiles/bare/profile.yml", "name: bare")
    manifest(checkout, "agents/shout/package/command.yml", "otel: {agent_class: SHOUT}")
    assert render.main(["classes", str(checkout)]) == 1
    printed = capsys.readouterr()
    assert printed.err.splitlines() == [
        "ERROR: agents/shout/package/command.yml: otel.agent_class 'SHOUT' is not lowercase words joined by dashes",
        "ERROR: profiles/bare/profile.yml: declares no otel.agent_class",
    ]
    assert "engineer  profiles/engineer/profile.yml" in printed.out


@pytest.mark.feature("agent-class-count")
def test_a_folder_that_holds_no_profile_is_no_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert render.main(["classes", str(tmp_path)]) == 1
    assert "holds no profile and no agent package" in capsys.readouterr().err
