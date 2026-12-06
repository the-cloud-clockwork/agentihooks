import subprocess
from pathlib import Path

import pytest

from scripts import herdr_setup


@pytest.mark.feature("herdr-host-policy")
def test_a_matching_host_passes_the_read_only_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "herdr.toml"
    contents = "[ui]\ncopy_on_select = false\n[update]\nversion_check = false\nmanifest_check = false\n"
    config.write_text(contents)
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "herdr 0.9.1\n", "")

    monkeypatch.setattr(herdr_setup.subprocess, "run", run)
    assert herdr_setup.main(["check"]) == 0
    assert config.read_text() == contents


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize(
    ("contents", "version", "difference"),
    [
        (None, "herdr 0.9.1", "config=missing-or-invalid"),
        ("not toml", "herdr 0.9.1", "config=missing-or-invalid"),
        (
            "[ui]\ncopy_on_select = false\n[update]\nversion_check = false\nmanifest_check = false\n",
            "herdr 0.9.2",
            "version=herdr 0.9.2",
        ),
        ("[ui]\ncopy_on_select = true\n", "herdr 0.9.1", "difference.ui.copy_on_select=changed"),
        ("[theme]\nname = 'terminal'\n", "herdr 0.9.1", "difference.theme.name=additional"),
        ("[theme]\n", "herdr 0.9.1", "difference.theme=additional"),
    ],
)
def test_the_check_rejects_host_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    contents: str | None,
    version: str,
    difference: str,
) -> None:
    config = tmp_path / "herdr.toml"
    if contents is not None:
        config.write_text(contents)
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, version, "")

    monkeypatch.setattr(herdr_setup.subprocess, "run", run)
    assert herdr_setup.main(["check"]) == 1
    assert difference in capsys.readouterr().out
    assert (config.read_text() if config.exists() else None) == contents


@pytest.mark.feature("herdr-host-policy")
def test_the_check_lists_every_difference_without_printing_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text("[ui]\ncopy_on_select = true\n[theme]\nname = 'private-setting'\n")
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: None)
    assert herdr_setup.main(["check"]) == 1
    output = capsys.readouterr().out
    assert "version=missing" in output
    assert "difference.ui.copy_on_select=changed" in output
    assert "difference.theme.name=additional" in output
    assert "difference.update.version_check=missing" in output
    assert "difference.update.manifest_check=missing" in output
    assert "private-setting" not in output


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("failure", [OSError, subprocess.TimeoutExpired])
def test_an_unavailable_version_fails_the_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: type[Exception]
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text("[ui]\ncopy_on_select = false\n[update]\nversion_check = false\nmanifest_check = false\n")
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if failure is OSError:
            raise OSError("unavailable")
        raise subprocess.TimeoutExpired(command, 15)

    monkeypatch.setattr(herdr_setup.subprocess, "run", run)
    assert herdr_setup.main(["check"]) == 1
