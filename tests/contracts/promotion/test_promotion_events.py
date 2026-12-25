from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_the_gate_grades_no_pull_request_and_no_push(event: str) -> None:
    root = Path(__file__).resolve().parents[3]
    triggers = yaml.safe_load((root / ".github/workflows/test.yml").read_text())[True]
    assert event not in triggers
