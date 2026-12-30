import traceback
from pathlib import Path

import pytest

from scripts.feature_checks import ledger_light_imports

pytestmark = pytest.mark.unit


@pytest.mark.feature("import-check-child-diagnostics")
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_failed_child_reports_its_output(tmp_path: Path, stream: str) -> None:
    code = f"import sys; print('deliberate child failure', file=sys.{stream}); sys.exit(7)"
    with pytest.raises(AssertionError) as caught:
        ledger_light_imports.fresh(tmp_path, code)
    message = str(caught.value)
    assert "deliberate child failure" in message
    assert "7" in message
    assert "sys.exit" not in message


@pytest.mark.feature("import-check-child-diagnostics")
@pytest.mark.parametrize("tail_length", [16, 2016])
def test_failed_child_output_is_redacted_before_it_is_bounded(tmp_path: Path, tail_length: int) -> None:
    secret = "ghp_" + "a" * 36
    code = (
        "import sys; "
        f"print('x' * 4080 + {secret!r} + 'y' * {tail_length}, file=sys.stderr); "
        "print('last diagnostic', file=sys.stderr); sys.exit(1)"
    )
    with pytest.raises(AssertionError) as caught:
        ledger_light_imports.fresh(tmp_path, code)
    message = str(caught.value)
    rendered = "".join(traceback.format_exception(caught.value))
    assert secret not in rendered
    assert "a" * 10 not in message
    if tail_length == 16:
        assert "[REDACTED:" in message
    assert "last diagnostic" in message
    assert len(message) <= 4300
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.feature("import-check-child-diagnostics")
def test_successful_child_keeps_its_stdout(tmp_path: Path) -> None:
    assert ledger_light_imports.fresh(tmp_path, "print('success')") == "success\n"
