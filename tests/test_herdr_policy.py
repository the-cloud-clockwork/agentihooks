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
