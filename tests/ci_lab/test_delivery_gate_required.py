"""The optional gate_required flag of the delivery.yaml lab block, read by the lab delivery module and the scheduler."""

from pathlib import Path

import jsonschema
import pytest
import yaml

from scripts.ci_lab import delivery, scheduler
from tests.ci_lab.test_delivery import block, tree


@pytest.mark.feature("lab-posts-gate-required")
def test_a_lab_block_without_the_gate_required_flag_parses_as_before(tmp_path: Path) -> None:
    assert "gate_required" not in delivery.lab(tree(tmp_path, block()))
    assert scheduler._lab_block(yaml.safe_dump({"lab": block()})) == block()


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize("flag", [True, False])
def test_a_boolean_gate_required_flag_is_accepted(tmp_path: Path, flag: bool) -> None:
    assert delivery.lab(tree(tmp_path, block(gate_required=flag)))["gate_required"] is flag
    assert scheduler._lab_block(yaml.safe_dump({"lab": block(gate_required=flag)}))["gate_required"] is flag


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize("flag", ["yes", 1, None])
def test_a_gate_required_flag_that_is_not_a_boolean_is_refused(tmp_path: Path, flag: object) -> None:
    with pytest.raises(delivery.DeliveryError, match="gate_required"):
        delivery.lab(tree(tmp_path, block(gate_required=flag)))
    with pytest.raises(jsonschema.ValidationError):
        scheduler._lab_block(yaml.safe_dump({"lab": block(gate_required=flag)}))
