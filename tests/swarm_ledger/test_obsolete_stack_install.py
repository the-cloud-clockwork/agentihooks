from pathlib import Path

import pytest
import yaml


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
@pytest.mark.parametrize("prefix", ["", "scripts/swarm/stack/"])
def test_hosted_adoption_keeps_the_private_control_stack_opt_in(prefix: str) -> None:
    root = Path(__file__).resolve().parents[2]
    adopted = yaml.load((root / prefix / "deploy/compose/adopt.yaml").read_text(), Loader=yaml.BaseLoader)
    assert adopted["services"]["controller"]["profiles"] == ["standalone-ledger"]
    assert adopted["services"]["nats"]["profiles"] == ["standalone-ledger", "join"]
