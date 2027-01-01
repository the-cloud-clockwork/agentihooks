import json

import pytest

from scripts.ci_lab.collection_inputs import cached_cases
from scripts.ci_lab.units import Unit


@pytest.mark.feature("lab-stale-test-names")
def test_cached_parameter_units_cover_their_manifest_cases() -> None:
    cases = {"tests/test_values.py::test_value[1]", "tests/test_values.py::test_value[2]"}
    unit = Unit("test", "key", ("tests/test_values.py",), json.dumps({"tests": dict.fromkeys(cases)}))

    assert cached_cases((unit,), lambda kind, key: True) == cases
    assert cached_cases((unit,), lambda kind, key: None) == set()


@pytest.mark.feature("lab-stale-test-names")
def test_cached_whole_units_without_manifest_cases_keep_their_module_coverage() -> None:
    unit = Unit("test", "key", ("tests/test_values.py",), '{"tests": {}}')

    assert cached_cases((unit,), lambda kind, key: True) == {"tests/test_values.py"}
