from pathlib import Path

import pytest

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
        output = directory()
        assert output.resolve() == expected
        output.mkdir(parents=True, exist_ok=True)
        (output / "page.png").write_bytes(b"screenshot")
        assert (expected / "page.png").read_bytes() == b"screenshot"
        if configured:
            assert not (source / "test-results").exists()
    finally:
        source.chmod(0o755)
