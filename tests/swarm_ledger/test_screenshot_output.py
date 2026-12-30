import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from tests import pass_record
from tests.swarm_ledger.screenshot_output import directory


@pytest.mark.feature("lab-test-output-folders")
@pytest.mark.parametrize("configured", [False, True])
def test_screenshots_keep_the_default_archive_or_use_the_writable_attempt_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.chdir(source)
    if configured:
        expected = tmp_path / "attempt-output"
        monkeypatch.setenv("CI_RESULTS", str(expected))
        source.chmod(0o555)
    else:
        expected = source / "test-results"
        monkeypatch.delenv("CI_RESULTS", raising=False)
    try:
        config = cast(pytest.Config, SimpleNamespace(stash=pytest.Stash()))
        output = directory(config)
        assert output.resolve() == expected
        output.mkdir(parents=True, exist_ok=True)
        (output / "page.png").write_bytes(b"screenshot")
        assert (expected / "page.png").read_bytes() == b"screenshot"
        if configured:
            assert not (source / "test-results").exists()
    finally:
        source.chmod(0o755)


@pytest.mark.feature("lab-test-output-folders")
@pytest.mark.parametrize("worker", [False, True])
def test_screenshots_use_the_destination_retained_by_the_pass_recorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: bool
) -> None:
    expected = tmp_path / "attempt-output"
    monkeypatch.setenv("CI_RESULTS", str(expected))
    controller = SimpleNamespace(
        stash=pytest.Stash(), getoption=lambda name, default=None: "load", pluginmanager=Mock()
    )
    pass_record.pytest_configure(controller)
    config = controller
    if worker:
        node = SimpleNamespace(config=controller, workerinput={})
        pass_record.pytest_configure_node(node)
        config = SimpleNamespace(stash=pytest.Stash(), workerinput=node.workerinput, pluginmanager=Mock())
        pass_record.pytest_configure(config)
    assert "CI_RESULTS" not in os.environ
    output = directory(cast(pytest.Config, config))
    assert output == expected
    output.mkdir(parents=True, exist_ok=True)
    (output / "page.png").write_bytes(b"screenshot")
    assert (expected / "page.png").read_bytes() == b"screenshot"
