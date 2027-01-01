from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_prepush import type_proof
from scripts.swarm import landing, run_wait


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize("conclusion, expected", [("SUCCESS", "green"), ("FAILURE", "red"), (None, "unfinished")])
def test_a_type_child_cannot_hide_the_landing_aggregate(conclusion: str | None, expected: str) -> None:
    push = type_proof.Push(("owner", "repo"), "head", "tree", "branch", True)
    suite = {
        "branch": {"name": "branch"},
        "commit": {"tree": {"oid": "tree"}},
        "checkRuns": {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]},
        "landingChecks": {"nodes": [{"status": "COMPLETED" if conclusion else "QUEUED", "conclusion": conclusion}]},
    }
    runs = [{"url": "link", "checkSuite": suite}]
    assert type_proof.newest(runs, push, "landing") == (expected, "link")
    assert type_proof.newest(runs, push) == ("green", "link")


@pytest.mark.feature("landing-proof")
def test_a_separate_type_proof_never_satisfies_the_landing_requirement() -> None:
    push = type_proof.Push(("owner", "repo"), "head", "tree", "branch", True)
    suite = {
        "branch": {"name": "branch"},
        "commit": {"tree": {"oid": "tree"}},
        "checkRuns": {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]},
        "landingChecks": {"nodes": [{"status": "COMPLETED", "conclusion": "SKIPPED"}]},
    }
    runs = [{"url": "link", "checkSuite": suite}]
    assert type_proof.newest(runs, push, "landing") == ("no", "")
    assert type_proof.newest(runs, push) == ("green", "link")
    suite["commit"]["tree"]["oid"] = "earlier"
    suite["landingChecks"]["nodes"][0]["conclusion"] = "SUCCESS"
    assert type_proof.newest(runs, push, "landing") == ("earlier", "link")


@pytest.mark.feature("landing-proof")
def test_a_green_run_of_dev_with_the_same_tree_proves_no_branch() -> None:
    push = type_proof.Push(("owner", "repo"), "head", "tree", "branch", True)
    green = {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}

    def run(branch: str) -> dict[str, Any]:
        suite = {"branch": {"name": branch}, "commit": {"tree": {"oid": "tree"}}, "landingChecks": green}
        return {"url": branch, "checkSuite": suite}

    assert type_proof.newest([run("dev")], push, "landing") == ("no", "")
    assert type_proof.newest([run("dev"), run("branch")], push, "landing") == ("green", "branch")


@pytest.mark.feature("landing-proof")
def test_the_first_day_observes_before_the_fixed_deadline() -> None:
    deadline = type_proof.LANDING_REQUIRED_AT
    assert type_proof.landing_kind(deadline - timedelta(microseconds=1)) == "type-gate"
    assert type_proof.landing_kind(deadline) == "landing"
    assert type_proof.landing_kind(deadline + timedelta(days=1)) == "landing"


@pytest.mark.feature("landing-proof")
def test_observation_logs_missing_landing_proof_without_rejecting_green_type(monkeypatch: pytest.MonkeyPatch) -> None:
    push = type_proof.Push(("owner", "repo"), "head", "tree", "branch", True)
    suite = {
        "branch": {"name": "branch"},
        "commit": {"tree": {"oid": "tree"}},
        "checkRuns": {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]},
    }
    recorded: list[tuple[str, str]] = []
    monkeypatch.setattr(
        type_proof.merge_queue,
        "graphql",
        lambda *args, **kwargs: {"resource": {"runs": {"nodes": [{"url": "link", "checkSuite": suite}]}}},
    )
    monkeypatch.setattr(
        type_proof, "_keep", lambda push, state, link, proof="type-gate": recorded.append((proof, state))
    )
    monkeypatch.setattr(run_wait, "static_findings", lambda *args: ("", []))
    asked = type_proof.Asked(push)
    asked.reader.join(10)
    assert asked.found == [("green", "link")]
    assert asked.warning() == ""
    assert recorded == [("landing", "no")]


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize("required", [False, True])
@pytest.mark.parametrize("conclusion, expected", [("FAILURE", "red"), (None, "unfinished")])
def test_the_landing_gate_observes_failed_tests_before_requiring_the_aggregate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, required: bool, conclusion: str | None, expected: str
) -> None:
    suite = {
        "branch": {"name": "branch"},
        "commit": {"tree": {"oid": "tree"}},
        "checkRuns": {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]},
        "landingChecks": {
            "nodes": [{"status": "COMPLETED" if conclusion else "IN_PROGRESS", "conclusion": conclusion}]
        },
    }
    monkeypatch.setattr(type_proof, "LANDING_REQUIRED_AT", datetime.now(UTC) + timedelta(days=-1 if required else 1))
    monkeypatch.setattr(
        landing.publish,
        "git",
        lambda root, *words: "https://github.com/owner/repo.git" if words[0] == "remote" else "head tree",
    )
    monkeypatch.setattr(landing.ci_prepush, "_fragment_branch", lambda *args: "branch")
    monkeypatch.setattr(
        type_proof.merge_queue,
        "graphql",
        lambda *args, **kwargs: {"resource": {"runs": {"nodes": [{"url": "link", "checkSuite": suite}]}}},
    )
    monkeypatch.setattr(type_proof, "_keep", lambda *args: None)
    monkeypatch.setattr(run_wait, "static_findings", lambda *args: ("", []))
    asked = landing._asked(tmp_path)
    assert asked is not None
    asked.reader.join(10)
    assert asked.found == [(expected if required else "green", "link")]


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize(
    "state, conclusion", [("in_progress", None), ("completed", "failure"), ("completed", "success")]
)
def test_the_waiter_waits_for_the_landing_instead_of_its_type_child(
    monkeypatch: pytest.MonkeyPatch, state: str, conclusion: str | None
) -> None:
    run = {"status": state, "conclusion": conclusion}
    jobs = [
        {"name": "branch-type-gate", "status": "completed", "conclusion": "success"},
        {"name": "landing", "status": state, "conclusion": conclusion},
    ]
    answer: dict[str, Any] = {"jobs": jobs}
    monkeypatch.setattr(run_wait, "read", lambda *args: answer)
    monkeypatch.setattr(run_wait, "_api", lambda *args: answer)
    result, held = run_wait._proof_result("owner/repo", "123", "probe", run)
    assert result == run
    assert held == []


@pytest.mark.feature("landing-proof")
def test_the_waiter_recognizes_landing_before_github_lists_the_aggregate(monkeypatch: pytest.MonkeyPatch) -> None:
    run = {"display_title": "Landing proof of head", "status": "in_progress", "conclusion": None}
    jobs = [{"name": "branch-type-gate", "status": "completed", "conclusion": "success"}]
    monkeypatch.setattr(run_wait, "read", lambda *args: {"jobs": jobs})
    result, held = run_wait._proof_result("owner/repo", "123", "probe", run)
    assert result == run and held == []
