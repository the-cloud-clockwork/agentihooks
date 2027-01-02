import json
import subprocess
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_budget import defects, flakes
from scripts.swarm import lab_control
from scripts.swarm.ledger_client import LedgerClient, LedgerRefused
from scripts.swarm_ledger import ledger_agent_ops, ledger_core
from scripts.swarm_ledger.api import schemas
from tests.store_double import StoreDouble
from tests.swarm_ledger.test_followup_filing import context
from tests.test_ci_budget_flakes import _zip

TEST = "tests/test_probe.py::test_probe"
URL = "https://github.com/the-cloud-clockwork/agentihooks/actions/runs/31"
EARLIER = "2027-01-02T18:00:00Z"
LATER = "2027-01-02T19:00:00Z"


def writer(monkeypatch: pytest.MonkeyPatch) -> tuple[LedgerClient, dict[str, Any]]:
    doc: dict[str, Any] = {}
    ledger = LedgerClient(service=True)

    def call(slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {"operation_id": "proof", "ops": ops, "guards": {}}
        for op in schemas.check_operations(payload, ledger_core, ()):
            assert ledger_agent_ops.apply(doc, op, context())
        return {}

    monkeypatch.setattr(ledger, "_call", call)
    return ledger, doc


def mixed(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], list[str]]:
    test = {
        "test": TEST,
        "runs": ["30", "31"],
        "reports": [
            {"test": TEST, "run": "31", "errors": ["Timeout after 60 seconds\nsecond line"], "tracebacks": ["trace"]},
            {"test": TEST, "run": "30", "errors": ["old failure"], "tracebacks": ["old trace"]},
        ],
    }
    artifact = {"over_budget": [{"test": TEST, "runs": ["30", "31"]}], "retried": [test]}
    monkeypatch.setattr(lab_control, "flakes", lambda *_: [{"test": TEST, "run": "unit-new", "at": LATER}])
    calls: list[str] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        endpoint = command[2]
        calls.append(endpoint)
        if endpoint.endswith("/zip"):
            return subprocess.CompletedProcess(command, 0, _zip(artifact))
        if "artifacts?" in endpoint:
            value = "77"
        elif "/commits?" in endpoint:
            value = "fixed"
        elif endpoint.endswith("/pulls"):
            value = "2027-01-02T17:00:00Z"
        elif endpoint.endswith("/30"):
            value = (
                "2027-01-01T10:00:00Z"
                if command[-1] == ".created_at"
                else json.dumps({"created_at": "2027-01-01T10:00:00Z", "html_url": URL.replace("31", "30")})
            )
        elif endpoint.endswith("/31"):
            value = EARLIER if command[-1] == ".created_at" else json.dumps({"created_at": EARLIER, "html_url": URL})
        else:
            raise AssertionError(endpoint)
        return subprocess.CompletedProcess(command, 0, value)

    ledger, doc = writer(monkeypatch)
    config: Any = SimpleNamespace(repo="the-cloud-clockwork/agentihooks", lab_url="http://lab")
    store: Any = SimpleNamespace(redis=StoreDouble())
    flakes.refresh("proof", config, store, ledger, defects.REFRESH_MS, run=run)
    flakes.refresh("proof", config, store, ledger, 2 * defects.REFRESH_MS, run=run)
    return doc, calls


@pytest.mark.feature("flake-follow-up-names-its-runs")
def test_counted_mixed_attempts_survive_the_real_writer_and_item_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    doc, calls = mixed(monkeypatch)
    assert len(doc["followups"]) == 1
    item = doc["followups"][0]
    assert item["text"] == (
        "The test probe in the probe tests passed only on a retry in 2 dev runs within seven days. "
        "Proposed fix: make it pass on the first run."
    )
    assert item["runs"] == {
        "attempts": [
            {"source": "lab", "run": "unit-new", "url": "none", "at": LATER, "message": "none"},
            {"source": "actions", "run": "31", "url": URL, "at": EARLIER, "message": "Timeout after 60 seconds"},
        ],
        "omitted": 0,
    }
    assert len(calls) == 8
    assert sum(endpoint.endswith("/31") for endpoint in calls) == 1


@pytest.mark.feature("flake-follow-up-names-its-runs")
def test_an_old_item_without_evidence_keeps_its_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger, doc = writer(monkeypatch)
    ledger.followup("proof", "Repair a flaky test")
    item = doc["followups"][0]
    assert item == {"id": item["id"], "text": "Repair a flaky test", "comments": [], "done": False}


@pytest.mark.feature("flake-follow-up-names-its-runs")
def test_api_operation_validation_preserves_message_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger, doc = writer(monkeypatch)
    secret = "ghp_" + "X" * 36
    runs = evidence()
    runs["attempts"][0]["message"] = "Failure " + secret
    ledger.followup("proof", "Repair a flaky test", runs=runs)
    stored = doc["followups"][0]["runs"]["attempts"][0]["message"]
    assert secret not in stored and "[REDACTED:" in stored


@pytest.mark.feature("flake-follow-up-names-its-runs")
def test_evidence_keeps_ten_newest_masks_before_cutting_and_names_missing_values() -> None:
    from scripts.swarm_ledger.repository import flake_runs

    secret = "ghp_" + "X" * 36
    runs = [str(n) for n in range(1, 13)]
    test = {
        "runs": runs,
        "times": {run_id: f"2027-01-02T{int(run_id):02}:00:00Z" for run_id in runs},
        "reports": [{"run": "12", "errors": [secret + " x" * 150 + "\nsecond line"]}],
    }
    found = flakes.evidence(test, "the-cloud-clockwork/agentihooks")
    assert [row["run"] for row in found["attempts"]] == [str(n) for n in range(12, 2, -1)]
    assert found["omitted"] == 2
    first = found["attempts"][0]["message"]
    assert secret not in first and "[REDACTED:" in first
    assert len(first) == 200 and "second line" not in first
    assert found["attempts"][1]["message"] == "none"
    assert flake_runs.message(" \n ") == "none"
    missing = flakes.evidence({"runs": ["31"]}, "/local/repo")["attempts"][0]
    assert (missing["at"], missing["url"], missing["message"]) == ("none", "none", "none")


def evidence() -> dict[str, Any]:
    return {
        "attempts": [{"source": "actions", "run": "31", "url": URL, "at": EARLIER, "message": "none"}],
        "omitted": 0,
    }


@pytest.mark.feature("flake-follow-up-names-its-runs")
@pytest.mark.parametrize(
    "change",
    [
        {"by": "engineer@abcdef-0001"},
        {"by": "operator"},
        {"list": "questions"},
        {"runs": {"attempts": [], "omitted": 0}},
        {"runs": {"attempts": evidence()["attempts"] * 11, "omitted": 0}},
        {"runs": {"attempts": evidence()["attempts"], "omitted": -1}},
    ],
)
def test_evidence_is_bounded_and_only_the_swarm_can_add_it(change: dict[str, Any]) -> None:
    op = {
        "op": "add_item",
        "id": "f",
        "by": "swarm",
        "list": "followups",
        "text": "Repair a flaky test",
        "runs": evidence(),
        **change,
    }
    with pytest.raises(ValueError):
        ledger_agent_ops.check(op)


@pytest.mark.feature("flake-follow-up-names-its-runs")
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source", "other"),
        ("run", "../31"),
        ("url", "javascript:alert(1)"),
        ("url", URL.replace("31", "32")),
        ("at", "yesterday"),
        ("message", "x" * 201),
        ("extra", "value"),
    ],
)
def test_evidence_refuses_invalid_or_unrelated_row_values(field: str, value: str) -> None:
    runs = deepcopy(evidence())
    runs["attempts"][0][field] = value
    with pytest.raises(ValueError):
        ledger_agent_ops.check(
            {
                "op": "add_item",
                "id": "f",
                "by": "swarm",
                "list": "followups",
                "text": "Repair a flaky test",
                "runs": runs,
            }
        )


@pytest.mark.feature("flake-follow-up-names-its-runs")
def test_refused_evidence_is_not_suppressed_for_a_week(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger, _ = writer(monkeypatch)
    monkeypatch.setattr(ledger, "_call", lambda *_: (_ for _ in ()).throw(LedgerRefused("runs unsupported")))
    test = {"test": TEST, "runs": ["31", "32"]}
    monkeypatch.setattr(flakes, "dev_budget", lambda *_: {"over_budget": [test]})
    monkeypatch.setattr(flakes, "_since_fix", lambda *_: (test["runs"], []))
    store: Any = SimpleNamespace(redis=StoreDouble())
    config: Any = SimpleNamespace(repo="the-cloud-clockwork/agentihooks")
    assert flakes.refresh("proof", config, store, ledger, defects.REFRESH_MS) == []
    assert not store.redis.exists(defects.key("proof", "flaky", TEST))
