from pathlib import Path

import pytest

from scripts import type_gate


@pytest.mark.timeout(600)
def test_list(capsys: pytest.CaptureFixture[str]) -> None:
    code = type_gate.main(["--tree", "--head", str(Path(__file__).parents[1])])
    assert code == 0, capsys.readouterr().out
