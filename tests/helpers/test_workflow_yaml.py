from pathlib import Path

import pytest

from tests.helpers.workflow_yaml import load_yaml, parsed

pytestmark = pytest.mark.unit


@pytest.mark.feature("workflow-yaml-parsed-once")
def test_a_workflow_is_parsed_once_per_session_and_each_caller_gets_its_own_copy(tmp_path: Path) -> None:
    path = tmp_path / "test.yml"
    path.write_text("on:\n  push:\n    branches: [dev]\njobs:\n  unit:\n    steps: []\n")
    first = load_yaml(path)
    misses = parsed.cache_info().misses
    first["jobs"]["unit"]["steps"].append("mutated")
    second = load_yaml(path)
    assert parsed.cache_info().misses == misses
    assert parsed(path.read_text()) is parsed(path.read_text())
    assert second == {True: {"push": {"branches": ["dev"]}}, "jobs": {"unit": {"steps": []}}}
    path.write_text("jobs: {}\n")
    assert load_yaml(path) == {"jobs": {}}
