"""An add sent with the operator's words files and orders its entry through the ledger client and route, which read no
revision for the entry the call is about to file, and work in his ordered phase is claimed past the feature hold."""

import json
from typing import Any

import pytest

from hooks.context import operator_words
from scripts.swarm import change_class
from tests.swarm_ledger.test_api_v1 import SLUG, authority_live, live, request
from tests.swarm_ledger.test_ledger_authority import cli_ledger

__all__ = ["authority_live", "live"]

MASTER = "master@c0ffee-0001"
WORDS = "Build the reviewer seats today"


def run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["ledger", "--slug", SLUG, "--as", MASTER, *argv])
    cli_ledger.main()


def heard(live: dict[str, Any]) -> None:
    """The operator typed the words in the pane of a master that is an orchestrator of the ledger."""
    operator_words.record(MASTER, f"{WORDS} before anything else runs")
    guards = {"members": request(live, "GET", "members")[1]["revision"]}
    join = {"op": "join", "id": "boss-join", "by": MASTER, "role": "orchestrator"}
    assert request(live, "POST", "operations", {"ops": [join], "guards": guards})[0] == 200


@pytest.mark.feature("ledger-order-at-filing")
@pytest.mark.parametrize(
    ("argv", "item"),
    [
        (("phase", "add", "p7", "Reviewer seats", "--description", "Seats"), "phases/p7"),
        (("task", "add", "t7", "Fix the writer", "--phase", "p1"), "tasks/t7"),
    ],
)
def test_an_add_with_his_words_files_and_orders_its_entry_through_the_route(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: Any, item: str
) -> None:
    heard(live)
    run(monkeypatch, *argv, "--quote", WORDS)
    assert "not ordered" not in capsys.readouterr().err
    status, found = request(live, "GET", item)
    assert (status, found["data"]["ordered"]["quote"]) == (200, WORDS)


@pytest.mark.feature("ledger-order-at-filing")
def test_an_order_without_the_filing_mark_still_needs_the_revision_of_its_entry(live: dict[str, Any]) -> None:
    order = {"op": "order_set", "id": "o1", "item": "phases/p1"}
    status, refused = request(live, "POST", "operations", {"ops": [order], "guards": {}})
    assert (status, refused["error"]["code"]) == (428, "revision_required")


@pytest.mark.feature("swarm-feature-freeze-throughput")
def test_a_feature_in_his_ordered_phase_is_claimed_through_the_route_while_features_are_held(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda read=None, now=None: False)
    heard(live)
    run(monkeypatch, "phase", "add", "p7", "Reviewer seats", "--description", "Seats", "--quote", WORDS)
    for task, phase, title in (("t7", "p7", "Seat brief reader"), ("t8", "p1", "Weekly load graph")):
        spec = f"{title} " * 45 + "\nProof: the stored outcome passes."
        run(monkeypatch, "task", "add", task, title, "--phase", phase, "--description", spec)
        run(monkeypatch, "task", "set", task, "change=feature")
    answers: dict[str, Any] = {}
    for task in ("t7", "t8"):
        guard = {f"tasks/{task}": request(live, "GET", f"tasks/{task}")[1]["revision"]}
        fields = {"state": "claimed", "claimed_by": "engineer@c0ffee-0002"}
        claim = {"op": "task_update", "id": f"claim-{task}", "by": "swarm", "item": f"tasks/{task}", "fields": fields}
        answers[task] = request(
            live, "POST", "operations", {"ops": [{**claim, "if_state": ["open"]}], "guards": guard}
        )[1]
    assert answers["t7"]["applied"] == ["claim-t7"], json.dumps(answers["t7"])
    assert answers["t8"]["rejected"] == ["claim-t8"]
    assert any("held until a complete week" in text for text in answers["t8"]["_meta"]["warnings"])
