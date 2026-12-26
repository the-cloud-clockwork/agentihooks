import subprocess
from pathlib import Path

import pytest

from tests import test_suite_speed as contracts


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_import_failure_reports_module_and_captured_output(tmp_path, monkeypatch, stream):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "__init__.py").write_text("")
    (tests / "test_broken.py").write_text(
        'import sys\ndependency = "store_double"\n'
        f'print("captured import detail", file=sys.{stream})\n'
        'raise RuntimeError("planted import exception")\n'
    )
    monkeypatch.setattr(contracts, "_ROOT", tmp_path)
    with pytest.raises((subprocess.CalledProcessError, pytest.fail.Exception)) as failure:
        contracts.double_modules.__wrapped__()
    report = str(failure.value)
    assert "tests.test_broken" in report
    assert "RuntimeError: planted import exception" in report
    assert "captured import detail" in report


def test_a_module_on_the_store_double_kept_to_one_worker_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "__init__.py").write_text("")
    (tests / "test_kept.py").write_text(
        'import pytest\ndependency = "store_double"\npytestmark = pytest.mark.xdist_group("one")\n'
    )
    monkeypatch.setattr(contracts, "_ROOT", tmp_path)
    probe = contracts.double_modules.__wrapped__()
    with pytest.raises(AssertionError) as failure:
        contracts.test_modules_on_the_store_double_run_on_every_worker(probe)
    assert "tests.test_kept" in str(failure.value)
