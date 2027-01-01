"""The registered check of a test file's parameter source fails once the planner keeps old case names or an old key."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import collection_inputs, expand_tests
from scripts.ci_lab.units import Unit
from scripts.feature_checks import lab_parameter_source
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-parameter-source-cases")
def test_the_parameter_source_check_passes_on_the_planner() -> None:
    check = fresh_proof.CHECKS["lab-parameter-source-cases"]
    assert check is lab_parameter_source.listed
    assert check()


@pytest.mark.feature("lab-parameter-source-cases")
def test_the_parameter_source_check_fails_once_units_name_the_cases_of_the_older_list() -> None:
    plan = expand_tests.units

    def older(manifest: Mapping[str, Any], *rest: Any) -> Sequence[Unit]:
        return [replace(unit, members=tuple(manifest["tests"])) for unit in plan(manifest, *rest)[:1]]

    with patch.object(expand_tests, "units", older):
        assert not lab_parameter_source.listed()


@pytest.mark.feature("lab-parameter-source-cases")
def test_the_parameter_source_check_fails_once_the_source_leaves_the_key() -> None:
    with patch.object(collection_inputs.NamedInputs, "of", return_value={}):
        assert not lab_parameter_source.listed()
