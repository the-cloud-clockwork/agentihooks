from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from scripts.ci_lab import github_gate, scheduler
from scripts.ci_lab.grade_state import Flags, State
from scripts.ci_lab.units import Priority

HEAD = "a" * 40
OTHER = "b" * 40
ROOT = Path(__file__).resolve().parents[2]


class API:
    def __init__(self, runs: Sequence[Mapping[str, Any]], jobs: Sequence[Mapping[str, Any]]) -> None:
        self.runs = runs
        self.jobs = jobs
        self.paths: list[str] = []

    def json(self, path: str) -> dict[str, Any]:
        self.paths.append(path)
        if "/jobs?" in path:
            return {"total_count": len(self.jobs), "jobs": list(self.jobs)}
        return {"workflow_runs": list(self.runs)}


def run(head: str = HEAD, status: str = "completed", number: int = 12) -> dict[str, Any]:
    return {
        "id": number,
        "event": "workflow_dispatch",
        "head_branch": "dev",
        "head_sha": OTHER,
        "display_title": f"Tests of {head} since {OTHER}",
        "status": status,
        "html_url": f"https://github.com/org/repo/actions/runs/{number}",
    }


def job(name: str, conclusion: str | None = "success", status: str = "completed") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion}


@pytest.mark.feature("lab-required-github-results")
def test_every_delegated_need_is_read_including_new_jobs() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    delivery = yaml.safe_load((ROOT / "delivery.yaml").read_text())
    names = github_gate.expected({"test.yml": workflow}, delivery["lab"]["authoritative"])
    assert len(names) == 23
    assert {"install-smoke", "ledger-load"} <= set(names)
    needs = workflow["jobs"]["gate-required"]["needs"]
    assert set(needs) == set(names) | set(delivery["lab"]["authoritative"]) | {"unit-lost", "unit-rerun"}
    needs.append("new-needed-job")
    assert "new-needed-job" in github_gate.expected({"test.yml": workflow}, delivery["lab"]["authoritative"])


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", "neutral", None])
@pytest.mark.feature("lab-required-github-results")
def test_an_unsuccessful_needed_job_is_red_and_named(result: str | None) -> None:
    api = API([run()], [job("install-smoke", result)])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("install-smoke",))
    assert results["install-smoke"] != "success"
    assert github_gate.conclusion(results) == "failure"
    assert "install-smoke" in github_gate.text(results)


@pytest.mark.feature("lab-required-github-results")
def test_missing_jobs_are_red_instead_of_borrowing_another_heads_success() -> None:
    api = API([run(OTHER, number=13), run()], [job("install-smoke")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("install-smoke", "ledger-load"))
    assert results["ledger-load"] == "missing"
    assert github_gate.conclusion(results) == "failure"
    assert "ledger-load: missing" in github_gate.text(results)
    assert any("runs/12/jobs?" in path for path in api.paths)
    assert not any("runs/13/jobs?" in path for path in api.paths)


@pytest.mark.feature("lab-required-github-results")
def test_a_different_heads_gate_cannot_satisfy_the_verdict() -> None:
    api = API([run(OTHER)], [job("install-smoke")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("install-smoke",))
    assert results["install-smoke"] == "missing"
    assert github_gate.conclusion(results) == "failure"


@pytest.mark.feature("lab-required-github-results")
def test_all_matrix_legs_and_reusable_children_contribute_to_the_parent_result() -> None:
    api = API([run()], [job("unit (3.12, 1)"), job("unit (3.12, 2)", "failure"), job("ledger-load / load")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("unit", "ledger-load"))
    assert results["unit"] == "failure"
    assert results["ledger-load"] == "success"
    protected = run()
    protected["referenced_workflows"] = [
        {
            "path": "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main",
            "ref": "refs/heads/main",
        }
    ]
    api = API([protected], [job("install-smoke / admission"), job("install-smoke / execute_job", "skipped")])
    reader = github_gate.Reader(lambda _repo: api)
    assert github_gate.conclusion(reader("org/repo", HEAD, ("install-smoke",))) == "failure"
    api.jobs = [job("install-smoke / admission"), job("install-smoke / execute_job")]
    assert github_gate.conclusion(reader("org/repo", HEAD, ("install-smoke",))) == "success"
    api.jobs = [job("unit (3.12, 1)"), job("unit (3.12, 2)", "skipped")]
    assert github_gate.conclusion(reader("org/repo", HEAD, ("unit",))) == "failure"


@pytest.mark.feature("lab-required-github-results")
def test_an_unfinished_run_holds_missing_or_running_jobs_pending() -> None:
    api = API([run(status="in_progress")], [job("unit (3.12, 1)", None, "in_progress")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("unit", "install-smoke"))
    assert github_gate.conclusion(results) is None
    api.runs = [run(status="completed")]
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("unit", "install-smoke"))
    assert github_gate.conclusion(results) == "failure"


@pytest.mark.feature("lab-required-github-results")
def test_a_complete_successful_run_is_green_and_names_its_evidence() -> None:
    api = API([run()], [job("install-smoke"), job("ledger-load / load"), job("ledger-load / compare", "skipped")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("install-smoke", "ledger-load"))
    assert github_gate.conclusion(results) == "success"
    assert "actions/runs/12" in github_gate.text(results)


@pytest.mark.parametrize("count", [30, 87])
@pytest.mark.feature("lab-required-github-results")
def test_the_jobs_of_the_gate_run_are_read_in_pages_of_thirty_to_the_last_one(count: int) -> None:
    listed = [job(f"other-{number}") for number in range(count - 1)] + [job("install-smoke")]
    asked: list[tuple[int, int]] = []

    class Paged(API):
        def json(self, path: str) -> dict[str, Any]:
            if "/jobs?" not in path:
                return super().json(path)
            query = parse_qs(urlsplit(path).query)
            size, page = int(query["per_page"][0]), int(query["page"][0])
            asked.append((size, page))
            return {"total_count": count, "jobs": listed[(page - 1) * size : page * size]}

    api = Paged([run()], listed)
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("install-smoke",))
    assert results["install-smoke"] == "success"
    assert asked == [(30, page) for page in range(1, count // 30 + 2)]


@pytest.mark.feature("lab-required-github-results")
def test_a_chart_proof_the_gate_run_found_not_due_is_green_as_in_its_own_gate() -> None:
    api = API([run()], [job("install-smoke"), job("kind-due"), job("helm-kind", "skipped")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("install-smoke", "kind-due", "helm-kind"))
    assert results["helm-kind"] == "skipped"
    assert github_gate.conclusion(results) == "success"
    assert "helm-kind: skipped" in github_gate.text(results)


@pytest.mark.parametrize("due", ["failure", "cancelled", "skipped", None])
@pytest.mark.feature("lab-required-github-results")
def test_a_skipped_chart_proof_is_red_unless_the_gate_run_found_it_not_due(due: str | None) -> None:
    api = API([run()], [job("kind-due", due), job("helm-kind", "skipped")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("kind-due", "helm-kind"))
    assert github_gate.conclusion(results) == "failure"
    assert github_gate.conclusion({"helm-kind": "skipped"}) == "failure"
    assert github_gate.conclusion({"kind-due": "success", "install-smoke": "skipped"}) == "failure"


@pytest.mark.feature("lab-required-github-results")
@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped"])
@pytest.mark.parametrize("protected", [False, True])
def test_the_full_gate_sonar_display_name_keeps_its_result(result: str, protected: bool) -> None:
    gate = run()
    jobs = [job("sonar hand off", result)]
    if protected:
        gate["referenced_workflows"] = [
            {
                "path": "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main",
                "ref": "refs/heads/main",
            }
        ]
        jobs = [job("sonar hand off / admission"), job("sonar hand off / execute_job_sonar", result)]
    api = API([gate], jobs)
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("sonar",))
    assert github_gate.conclusion(results) == ("success" if result == "success" else "failure")
    if result != "skipped" or not protected:
        assert results["sonar"] == result


@pytest.mark.feature("lab-required-github-results")
def test_an_unrelated_sonar_display_name_cannot_satisfy_the_gate() -> None:
    api = API([run()], [job("sonar hand offset")])
    results = github_gate.Reader(lambda _repo: api)("org/repo", HEAD, ("sonar",))
    assert results["sonar"] == "missing"


@pytest.mark.parametrize(
    "result, expected", [("failure", "failure"), ("skipped", "failure"), ("pending", None), ("success", "success")]
)
@pytest.mark.feature("lab-required-github-results")
def test_the_required_verdict_includes_external_results_without_holding_individual_checks(
    result: str,
    expected: str | None,
) -> None:
    state = State(
        "run",
        "https://github.com/org/repo",
        HEAD,
        OTHER,
        int(Priority.PROMOTION),
        "dev",
        "tree",
        "grader",
        Flags(),
        {},
        [],
    )
    state.outputs[github_gate.OUTPUT] = {"install-smoke": result}
    targets = scheduler._checks(state)
    assert targets[scheduler.REQUIRED][1] == expected
    assert targets[scheduler.REQUIRED][0] == ("in_progress" if expected is None else "completed")
