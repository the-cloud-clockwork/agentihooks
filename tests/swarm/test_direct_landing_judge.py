"""The plan trace settles the rounds of a direct landing, and the live check answers no once they mean nothing."""

import argparse
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from scripts.gates import intent
from scripts.swarm import cli, fresh_proof, trace_plan
from tests.swarm.ledger_items import LedgerItems

pytestmark = pytest.mark.unit
SLUG, ME, TASK = "demo", "engineer@a1b2c3-0001", "t-close"


@pytest.mark.feature("direct-landing-intent-judge")
def test_the_plan_trace_prints_what_the_judge_step_settled(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.gates import intent_judge

    checked, settled = {"verdict": "fail", "reason": "off"}, {"verdict": "pass", "reason": "the judge ruled"}
    doc: dict[str, Any] = {"tasks": [{"id": TASK}], "phases": []}
    ledger: Any = LedgerItems()
    ledger.state = lambda slug: doc  # pyright: ignore[reportUnknownLambdaType]
    store = MagicMock()
    store.config.return_value = SimpleNamespace(gates={})
    record = {"verdict": trace_plan.PASS, "pieces": [], "reasons": []}
    with (
        patch.object(cli, "_worker", return_value=SimpleNamespace(name=ME, task=TASK)),
        patch.object(cli, "LedgerClient", return_value=ledger),
        patch.object(trace_plan, "run", return_value=(record, False)),
        patch.object(intent, "plan_check", return_value=checked),
        patch.object(intent_judge, "settle", return_value=settled) as settle,
    ):
        cli.cmd_trace_plan(store, argparse.Namespace(slug=SLUG))
    assert json.loads(capsys.readouterr().out)["intent"] == settled
    given = settle.call_args.args
    assert (given[0], given[1], given[2].name, given[2].task, given[3]) == (store, doc, ME, TASK, checked)


@pytest.mark.feature("direct-landing-intent-judge")
@pytest.mark.parametrize(
    ("name", "wrong"),
    [
        ("note", lambda state, who, record, command: record),
        ("settle", lambda store, doc, who, checked, now_ms: checked),
        ("speaks", lambda by, judge, claimant: True),
    ],
)
def test_the_live_check_fails_once_no_round_counts_nobody_is_asked_or_anyone_rules(name: str, wrong: Any) -> None:
    from scripts.feature_checks import direct_landing_judge
    from scripts.gates import intent_judge

    assert fresh_proof.CHECKS["direct-landing-intent-judge"] is direct_landing_judge.settled
    assert direct_landing_judge.settled()
    with patch.object(intent_judge, name, wrong):
        assert not direct_landing_judge.settled()
