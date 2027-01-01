import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli, idle, run_wait, waits
from scripts.swarm.store import RedisStore
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_waits import ME, held, started, tick  # noqa: F401

RUN = "https://github.com/org/repo/actions/runs/123"
ENDPOINT = "repos/org/repo/actions/runs/123"
JOBS = f"{ENDPOINT}/jobs?per_page=100"


@pytest.fixture
def actions(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state = {
        "run": {"status": "in_progress", "conclusion": None},
        "jobs": {"jobs": []},
        "jobs_code": 0,
        "notes": [],
        "notes_code": 0,
        "code": 0,
        "stderr": b"",
        "asked": [],
    }

    def api(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert kwargs.pop("env")["GH_TELEMETRY"] == "disabled"
        state["asked"].append(args)
        assert len(state["asked"]) < 20, "the wait never moves past its finished runs"
        assert 0 < kwargs.pop("timeout") <= 20
        assert kwargs == {"capture_output": True, "cwd": Path.cwd()}
        if args == ["gh", "api", JOBS]:
            out = json.dumps(state["jobs"]).encode() if state["jobs_code"] == 0 else b""
            return subprocess.CompletedProcess(args, state["jobs_code"], out, b"HTTP 502: Bad Gateway")
        if args == ["gh", "api", NOTES]:
            out = json.dumps(state["notes"]).encode() if state["notes_code"] == 0 else b""
            return subprocess.CompletedProcess(args, state["notes_code"], out, b"HTTP 502: Bad Gateway")
        out = json.dumps(state["run"]).encode() if state["code"] == 0 else b""
        return subprocess.CompletedProcess(args, state["code"], out, state["stderr"])

    monkeypatch.setattr(subprocess, "run", api)
    return state


def hold_run(rig):
    idle.declare_wait(rig.store.redis, "sw", ME, 10_000_000, "", 1, on=waits.on("checks", RUN))


def test_a_checks_wait_accepts_an_actions_run_without_reading_a_pull_request_head(
    started,  # noqa: F811
    actions,
    monkeypatch,
    capsys,
):
    store, _ = started
    monkeypatch.setattr(cli.ledger_events, "head", lambda url: pytest.fail("a pull request head was read"))
    assert run("sw", "--as", ME, "wait", "--on", "checks", RUN, "--reason", "proof run") == 0
    assert held(store)["on"] == {"kind": "checks", "target": RUN}
    assert json.loads(capsys.readouterr().out)["on"] == {"kind": "checks", "target": RUN}


def test_checks_take_a_pull_request_or_a_run_and_merge_takes_only_a_pull_request():
    assert waits.target_problem("checks", RUN, "t1", {}, None) == ""
    assert waits.target_problem("checks", RUN + "/jobs/7", "t1", {}, None) == (
        f"wait on checks needs a pull request url or an Actions run url, not {RUN}/jobs/7"
    )
    assert waits.target_problem("merge", RUN, "t1", {}, None) == f"wait on merge needs a pull request url, not {RUN}"


@pytest.mark.feature("swarm-run-wait")
def test_a_mutation_wait_is_refused_with_the_kinds_list(started: Any, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    store, _ = started
    assert run("sw", "--as", ME, "wait", "--on", "mutation", RUN, "--reason", "preflight") == 1
    assert capsys.readouterr().err.endswith(
        "swarm: wait on one of: checks, merge, reply, task, intent, lab, time, install\n"
    )
    assert held(store) is None


def test_a_stored_mutation_wait_ends_with_the_kinds_list(tick: Any) -> None:  # noqa: F811
    on = {"kind": "mutation", "target": RUN, "task": "t1"}
    idle.declare_wait(tick.store.redis, "sw", ME, 10_000_000, "", 1, on=on)
    outcome = f"mutation {RUN}, now ended; wait on one of: checks, merge, reply, task, intent, lab, time, install"
    assert tick.end() == [f"ended the wait of {ME}: {outcome}"]
    assert idle.wait(tick.store.redis, "sw", ME) is None


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting"])
def test_a_run_still_going_keeps_the_wait(tick, actions, status):  # noqa: F811
    actions["run"] = {"status": status, "conclusion": None}
    hold_run(tick)
    assert tick.end() == []
    assert idle.wait(tick.store.redis, "sw", ME)["on"]["target"] == RUN
    assert actions["asked"] == [["gh", "api", ENDPOINT]]


@pytest.mark.parametrize(
    "conclusion, outcome",
    [
        ("success", f"checks on {RUN}, now green"),
        ("failure", f"checks on {RUN}, now red; the run concluded failure"),
        ("timed_out", f"checks on {RUN}, now red; the run concluded timed_out"),
        ("cancelled", f"checks on {RUN}, cancelled; dispatch the run again and wait on the new one"),
    ],
)
@pytest.mark.feature("swarm-run-wait")
def test_the_tick_ends_a_run_wait_with_its_conclusion(tick, actions, conclusion, outcome):  # noqa: F811
    actions["run"] = {"status": "completed", "conclusion": conclusion}
    hold_run(tick)
    assert tick.end() == [f"ended the wait of {ME}: {outcome}"]
    assert idle.wait(tick.store.redis, "sw", ME) is None
    assert tick.told() == [
        f"Your wait on {outcome} has ended. Pick task t1 back up: agentihooks swarm sw done, block, "
        "or wait on the next thing."
    ]


def test_a_missing_run_ends_the_wait_with_that_reason(tick, actions):  # noqa: F811
    actions["code"], actions["stderr"] = 1, b"gh: Not Found (HTTP 404)"
    hold_run(tick)
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, missing; GitHub has no such run"
    assert tick.end() == [f"ended the wait of {ME}: checks on {RUN}, missing; GitHub has no such run"]


TYPE_PROOF = {"status": "in_progress", "conclusion": None, "path": ".github/workflows/proofs.yml"}


NOTES = "repos/org/repo/check-runs/8/annotations?per_page=100"
NAMED = "scripts/a.py:7: planted-rule: Say why."
FINDINGS = [
    {"path": ".github", "annotation_level": "failure", "title": "", "message": "Process completed with exit code 1."},
    {"path": "scripts/a.py", "annotation_level": "warning", "title": "other", "message": "not a finding"},
    {"path": "scripts/a.py", "annotation_level": "failure", "title": "planted-rule", "message": NAMED},
]
RUNNING = {"status": "queued", "conclusion": None}
PASSED = {"status": "completed", "conclusion": "success"}
LOST = {"status": "completed", "conclusion": "failure", "steps": [{"name": "Set up job", "conclusion": "failure"}]}
HELD = {
    "status": "completed",
    "conclusion": "failure",
    "steps": [{"name": "Hold the landing on a new finding", "conclusion": "failure"}],
}


def _proof_jobs(
    status: str, conclusion: str | None, static: dict[str, Any] = PASSED, ended: str = ""
) -> dict[str, Any]:
    gate = {"name": "branch-type-gate", "status": status, "conclusion": conclusion, "completed_at": ended or None}
    dead_code = {"name": "branch-dead-code", "id": 7, **PASSED}
    return {"jobs": [dead_code, {"name": "branch-own-rules", "id": 8, "head_sha": "graded", **static}, gate]}


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize(
    ("conclusion", "static", "outcome"),
    [
        ("success", PASSED, "now green"),
        ("success", LOST, "now green"),
        (
            "success",
            HELD,
            f"now red; the run concluded failure; failed jobs: branch-own-rules failure; new findings: {NAMED}",
        ),
        ("failure", PASSED, "now red; the run concluded failure; failed jobs: branch-type-gate failure"),
        (
            "failure",
            HELD,
            "now red; the run concluded failure; failed jobs: branch-own-rules failure, branch-type-gate failure; "
            f"new findings: {NAMED}",
        ),
        ("cancelled", PASSED, "cancelled; dispatch the run again and wait on the new one"),
    ],
)
def test_a_wait_on_a_type_proof_reads_its_three_jobs_and_passes_over_a_broken_one(
    tick: Any,  # noqa: F811
    actions: dict[str, Any],
    ended: bool,
    conclusion: str,
    static: dict[str, Any],
    outcome: str,
) -> None:
    actions["run"] = {**TYPE_PROOF, "status": "completed", "conclusion": "failure"} if ended else TYPE_PROOF
    actions["jobs"], actions["notes"] = _proof_jobs("completed", conclusion, static), FINDINGS
    hold_run(tick)
    assert tick.end() == [f"ended the wait of {ME}: checks on {RUN}, {outcome}"]


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize(("after", "outcome"), [(299, ""), (301, f"checks on {RUN}, now green")])
def test_a_static_job_still_going_is_waited_for_five_minutes_past_the_type_gate(
    actions: dict[str, Any], monkeypatch: pytest.MonkeyPatch, after: int, outcome: str
) -> None:
    ended = datetime(2026, 12, 26, tzinfo=timezone.utc)
    monkeypatch.setattr(run_wait, "_now", lambda: ended.timestamp() + after)
    actions["run"] = TYPE_PROOF
    actions["jobs"] = _proof_jobs("completed", "success", RUNNING, "2026-12-26T00:00:00Z")
    assert run_wait.run_resolution(RUN) == outcome


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_finished_proof_is_judged_by_its_jobs_as_they_stand_now(actions: dict[str, Any]) -> None:
    actions["run"], actions["jobs"] = TYPE_PROOF, _proof_jobs("in_progress", None)
    assert run_wait.run_resolution(RUN) == ""

    run_wait.forget(RUN)
    actions["run"] = {**TYPE_PROOF, "status": "completed", "conclusion": "failure"}
    actions["jobs"] = _proof_jobs("completed", "success", LOST)
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now green"


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("code", [0, 1])
def test_a_held_proof_whose_findings_cannot_be_read_is_still_red(actions: dict[str, Any], code: int) -> None:
    actions["run"], actions["notes_code"] = TYPE_PROOF, code
    actions["jobs"] = _proof_jobs("completed", "success", HELD)
    assert run_wait.run_resolution(RUN).endswith("branch-own-rules failure; its findings could not be read")


@pytest.mark.feature("type-proof-names-static-findings")
def test_the_static_findings_of_a_proof_come_with_the_commit_they_were_found_in(actions: dict[str, Any]) -> None:
    actions["jobs"], actions["notes"] = _proof_jobs("completed", "success", HELD), FINDINGS
    assert run_wait.static_findings(RUN, "probe") == ("graded", [("scripts/a.py", NAMED)])

    actions["jobs"] = _proof_jobs("completed", "failure", LOST)
    assert run_wait.static_findings(RUN, "probe") == ("", [])
    assert run_wait.static_findings("https://example.com/1", "probe") == ("", [])

    actions["jobs"] = _proof_jobs("completed", "success", RUNNING)
    with pytest.raises(run_wait.Unfinished):
        run_wait.static_findings(RUN, "probe")


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_proof_with_a_skipped_type_gate_reads_as_its_run(actions: dict[str, Any]) -> None:
    actions["run"] = {**TYPE_PROOF, "status": "completed", "conclusion": "failure"}
    actions["jobs"] = _proof_jobs("completed", "skipped", LOST)
    red = "now red; the run concluded failure; failed jobs: branch-own-rules failure"
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, {red}"


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize(
    ("run_read", "jobs", "code"),
    [
        (TYPE_PROOF, _proof_jobs("in_progress", None), 0),
        (TYPE_PROOF, _proof_jobs("completed", "skipped"), 0),
        (TYPE_PROOF, {"jobs": []}, 0),
        (TYPE_PROOF, _proof_jobs("completed", "success"), 1),
        ({**TYPE_PROOF, "path": ".github/workflows/test.yml"}, _proof_jobs("completed", "success"), 0),
    ],
)
def test_a_wait_on_a_run_still_going_holds_without_a_finished_type_gate(
    tick: Any,  # noqa: F811
    actions: dict[str, Any],
    run_read: dict[str, Any],
    jobs: dict[str, Any],
    code: int,
) -> None:
    actions.update(run=run_read, jobs=jobs, jobs_code=code)
    hold_run(tick)
    assert tick.end() == []


BRANCH_CHECK = {
    "status": "in_progress",
    "conclusion": None,
    "path": ".github/workflows/test.yml",
    "event": "workflow_dispatch",
    "head_branch": "ci-1",
}
RED = {"status": "completed", "conclusion": "failure"}
NO_BASE = "No measured dev push Tests run for the base, and no ancestor has one, so no test shard starts."
SELECTION_NOTES = [
    {"path": ".github", "annotation_level": "failure", "title": "", "message": "Process completed with exit code 1."},
    {"path": ".github", "annotation_level": "warning", "title": "", "message": "a runner warning"},
    {"path": ".github", "annotation_level": "failure", "title": "", "message": NO_BASE},
]
SELECTION_RED = f"checks on {RUN}, now red; its test selection failed while other jobs still run"


def _branch_jobs(selection: dict[str, Any]) -> dict[str, Any]:
    return {"jobs": [{"name": "type-gate (3.12)", "id": 7, **RUNNING}, {"name": "select", "id": 8, **selection}]}


@pytest.mark.feature("run-wait-ends-with-red-selection")
@pytest.mark.parametrize("conclusion", ["failure", "timed_out"])
def test_a_wait_on_a_branch_check_ends_red_with_the_reason_of_its_selection(
    tick: Any,  # noqa: F811
    actions: dict[str, Any],
    conclusion: str,
) -> None:
    actions.update(run=BRANCH_CHECK, jobs=_branch_jobs({**RED, "conclusion": conclusion}), notes=SELECTION_NOTES)
    hold_run(tick)
    assert tick.end() == [f"ended the wait of {ME}: {SELECTION_RED}: {NO_BASE}"]
    assert idle.wait(tick.store.redis, "sw", ME) is None


@pytest.mark.feature("run-wait-ends-with-red-selection")
@pytest.mark.parametrize(("notes", "code"), [(SELECTION_NOTES, 1), (SELECTION_NOTES[:2], 0)])
def test_a_red_selection_whose_reason_cannot_be_read_is_still_red(
    actions: dict[str, Any], notes: list[dict[str, Any]], code: int
) -> None:
    actions.update(run=BRANCH_CHECK, jobs=_branch_jobs(RED), notes=notes, notes_code=code)
    assert run_wait.run_resolution(RUN) == f"{SELECTION_RED}; its reason could not be read"


@pytest.mark.feature("run-wait-ends-with-red-selection")
@pytest.mark.parametrize(
    ("run_read", "selection", "code"),
    [
        (BRANCH_CHECK, RUNNING, 0),
        (BRANCH_CHECK, PASSED, 0),
        (BRANCH_CHECK, {**RED, "conclusion": "cancelled"}, 0),
        (BRANCH_CHECK, RED, 1),
        ({**BRANCH_CHECK, "head_branch": "dev"}, RED, 0),
        ({**BRANCH_CHECK, "event": "push"}, RED, 0),
        ({**BRANCH_CHECK, "path": ".github/workflows/semgrep.yml"}, RED, 0),
    ],
)
def test_a_wait_holds_without_a_red_selection_of_a_branch_check(
    tick: Any,  # noqa: F811
    actions: dict[str, Any],
    run_read: dict[str, Any],
    selection: dict[str, Any],
    code: int,
) -> None:
    actions.update(run=run_read, jobs=_branch_jobs(selection), jobs_code=code, notes=SELECTION_NOTES)
    hold_run(tick)
    assert tick.end() == []


@pytest.mark.feature("run-wait-ends-with-red-selection")
@pytest.mark.parametrize("refused", [JOBS, NOTES])
def test_a_rate_limited_read_of_the_selection_keeps_the_wait(
    actions: dict[str, Any], monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    actions.update(run=BRANCH_CHECK, jobs=_branch_jobs(RED))

    def limited(endpoint: str, caller: str) -> Any:
        if endpoint == refused:
            raise run_wait.RateLimited(endpoint)
        return actions["jobs"] if endpoint == JOBS else actions["run"]

    monkeypatch.setattr(run_wait, "_api", limited)
    assert run_wait.run_resolution(RUN) == ""


@pytest.mark.feature("run-wait-ends-with-red-selection")
def test_a_finished_branch_check_ends_with_its_own_conclusion(actions: dict[str, Any]) -> None:
    actions.update(run={**BRANCH_CHECK, **PASSED}, jobs=_branch_jobs(PASSED))
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now green"

    actions.update(run={**BRANCH_CHECK, **RED}, jobs=_branch_jobs(RED))
    red = "now red; the run concluded failure; failed jobs: select failure"
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, {red}"


def test_an_unreachable_github_keeps_the_run_wait(tick, actions):  # noqa: F811
    actions["code"], actions["stderr"] = 1, b"HTTP 502: Bad Gateway"
    hold_run(tick)
    assert tick.end() == []
    assert idle.wait(tick.store.redis, "sw", ME)["on"]["target"] == RUN


def test_undecodable_gh_stderr_is_reported_with_replacement_characters(actions):
    actions["code"], actions["stderr"] = 1, b"HTTP \xff502"
    with pytest.raises(run_wait.Unreachable) as unreachable:
        run_wait._api(ENDPOINT, "waits.checks")
    assert str(unreachable.value) == f"gh api {ENDPOINT}: HTTP �502"


def test_utf8_json_is_parsed_without_process_locale_decoding(monkeypatch):
    body = json.dumps({"display_title": "café"}, ensure_ascii=False).encode()
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0, body, b""))
    assert run_wait._api(ENDPOINT, "waits.checks") == {"display_title": "café"}


@pytest.mark.feature("swarm-run-wait")
@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (subprocess.CalledProcessError(3, "gh"), "exited 3"),
        (OSError("no gh"), "no gh"),
        (subprocess.SubprocessError("no answer"), "no answer"),
    ],
    ids=["no stderr", "no command", "no answer"],
)
def test_a_failed_github_read_names_its_endpoint_and_cause(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, said: str
) -> None:
    def download(endpoint: str, deadline: object) -> bytes:
        raise failure

    monkeypatch.setattr(run_wait.stack, "login_source_control", lambda: SimpleNamespace(download=download))
    with pytest.raises(run_wait.Unreachable) as unreachable:
        run_wait._api(ENDPOINT, "waits.checks")
    assert str(unreachable.value) == f"gh api {ENDPOINT}: {said}"


@pytest.mark.feature("swarm-run-wait")
def test_an_answer_that_is_not_json_names_its_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    source = SimpleNamespace(download=lambda endpoint, deadline: b"<html>")
    monkeypatch.setattr(run_wait.stack, "login_source_control", lambda: source)
    with pytest.raises(run_wait.Unreachable) as unreachable:
        run_wait._api(ENDPOINT, "waits.checks")
    assert str(unreachable.value) == f"gh api {ENDPOINT}: Expecting value: line 1 column 1 (char 0)"


def job(name, conclusion):
    return {"name": name, "status": "completed", "conclusion": conclusion}


@pytest.mark.feature("swarm-run-wait")
def test_a_red_run_names_its_failed_jobs_and_ends_the_wait(tick, actions):  # noqa: F811
    actions["run"] = {"status": "completed", "conclusion": "failure"}
    actions["jobs"] = {
        "jobs": [
            job("lint", "success"),
            job("unit (3.11)", "failure"),
            job("unit (3.12)", "timed_out"),
            job("mutation", "cancelled"),
            job("docs", "skipped"),
        ]
    }
    hold_run(tick)
    outcome = (
        f"checks on {RUN}, now red; the run concluded failure; "
        "failed jobs: unit (3.11) failure, unit (3.12) timed_out, mutation cancelled"
    )
    assert tick.end() == [f"ended the wait of {ME}: {outcome}"]
    assert idle.wait(tick.store.redis, "sw", ME) is None
    assert tick.told() == [
        f"Your wait on {outcome} has ended. Pick task t1 back up: agentihooks swarm sw done, block, "
        "or wait on the next thing."
    ]
    assert actions["asked"] == [["gh", "api", ENDPOINT], ["gh", "api", JOBS]]


def test_a_green_run_reads_no_jobs(tick, actions):  # noqa: F811
    actions["run"] = {"status": "completed", "conclusion": "success"}
    hold_run(tick)
    assert tick.end() == [f"ended the wait of {ME}: checks on {RUN}, now green"]
    assert actions["asked"] == [["gh", "api", ENDPOINT]]


def test_a_red_run_with_no_failed_job_names_only_its_conclusion(tick, actions):  # noqa: F811
    actions["run"] = {"status": "completed", "conclusion": "failure"}
    actions["jobs"] = {"jobs": [job("lint", "success"), job("docs", "skipped")]}
    hold_run(tick)
    assert tick.end() == [f"ended the wait of {ME}: checks on {RUN}, now red; the run concluded failure"]
    assert actions["asked"] == [["gh", "api", ENDPOINT], ["gh", "api", JOBS]]


def test_unreadable_jobs_still_end_a_red_run_wait_with_its_conclusion(tick, actions):  # noqa: F811
    actions["run"] = {"status": "completed", "conclusion": "failure"}
    actions["jobs_code"] = 1
    hold_run(tick)
    outcome = f"checks on {RUN}, now red; the run concluded failure; its jobs could not be read"
    assert tick.end() == [f"ended the wait of {ME}: {outcome}"]
    assert idle.wait(tick.store.redis, "sw", ME) is None


@pytest.mark.parametrize(
    "answer",
    [{"message": "no jobs"}, [], {"jobs": ["unit"]}, {"jobs": [{"conclusion": "failure"}]}],
    ids=["no jobs key", "not an object", "job not an object", "job without a name"],
)
def test_a_malformed_jobs_answer_still_ends_a_red_run_wait(tick, actions, answer):  # noqa: F811
    actions["run"] = {"status": "completed", "conclusion": "timed_out"}
    actions["jobs"] = answer
    hold_run(tick)
    outcome = f"checks on {RUN}, now red; the run concluded timed_out; its jobs could not be read"
    assert tick.end() == [f"ended the wait of {ME}: {outcome}"]
    assert idle.wait(tick.store.redis, "sw", ME) is None


def test_the_wait_timer_ends_a_run_wait_while_the_tick_snapshot_is_blocked(
    env: tuple[RedisStore, Any, Any],  # noqa: F811
    actions: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from scripts.inbox.store import InboxStore
    from scripts.swarm import snapshot
    from scripts.swarm.store import AgentRecord
    from tests.swarm.test_delivery import FakeHerdr

    store, ledger, runtime = env
    run("sw", "create", "--repo", "/repo")
    entered, release = Event(), Event()

    def slow_snapshot(*args):
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(snapshot, "auto", slow_snapshot)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(cli.run_tick, store, "sw", ledger, runtime, FakeHerdr({}))
        try:
            assert entered.wait(30)
            store.put_agent("sw", AgentRecord(name=ME, lane="eng", task="t1", seat="eng-1@sw"))
            idle.declare_wait(store.redis, "sw", ME, 10_000_000, "", 1, on={"kind": "checks", "target": RUN})
            actions["run"] = {"status": "completed", "conclusion": "success"}
            assert cli.main(["waits"]) == 0
            assert not future.done()
            assert idle.wait(store.redis, "sw", ME) is None
            inbox = InboxStore(store.redis)
            notices = [item.text for item in inbox.inbox("eng-1@sw")]
            assert notices == [
                f"Your wait on checks on {RUN}, now green has ended. Pick task t1 back up: "
                "agentihooks swarm sw done, block, or wait on the next thing."
            ]
            assert cli.main(["waits"]) == 0
            assert [item.text for item in inbox.inbox("eng-1@sw")] == notices
        finally:
            release.set()
        future.result()


def test_the_wait_pass_leaves_a_foreign_controllers_wait_untouched(tick, monkeypatch):  # noqa: F811
    from scripts.swarm import lease

    hold_run(tick)
    before = idle.wait(tick.store.redis, "sw", ME)
    lease.acquire(tick.store, "sw", "another-controller")
    monkeypatch.setattr(cli, "LedgerClient", lambda: pytest.fail("foreign ledger was read"))
    assert cli.run_waits(tick.store, "sw") == []
    assert idle.wait(tick.store.redis, "sw", ME) == before
    assert tick.told() == []


@pytest.mark.parametrize("authority", [None, "trusted-tick-fixture"])
def test_the_wait_pass_reads_a_remote_ledger_only_with_tick_authority(tick, monkeypatch, authority):  # noqa: F811
    from scripts.swarm import lease
    from scripts.swarm_ledger import authority_context

    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT", raising=False)
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setenv("SWARM_URL", "https://hosted.example")
    hold_run(tick)
    before = idle.wait(tick.store.redis, "sw", ME)
    acquired, read = [], []
    monkeypatch.setattr(
        lease, "acquire", lambda _store, slug, owner: acquired.append(slug) or lease.Lease(owner, 1, 10**15)
    )

    def client():
        read.append(True)
        raise RuntimeError("remote ledger read")

    monkeypatch.setattr(cli, "LedgerClient", client)
    with authority_context.bound(authority):
        if authority:
            with pytest.raises(RuntimeError, match="remote ledger read"):
                cli.run_waits(tick.store, "sw")
        else:
            assert cli.run_waits(tick.store, "sw") == []
    assert acquired == (["sw"] if authority else [])
    assert read == ([True] if authority else [])
    assert idle.wait(tick.store.redis, "sw", ME) == before
    assert tick.told() == []


def test_another_sessions_hosted_swarm_leaves_this_wait_pass_local(tick, monkeypatch):  # noqa: F811
    from scripts.swarm import lease
    from scripts.swarm_ledger import authority_context

    monkeypatch.delenv("AGENTIHOOKS_DEPLOYMENT", raising=False)
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setenv("SWARM_URL", "https://hosted.example")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "other")
    acquired = []
    monkeypatch.setattr(lease, "acquire", lambda _store, slug, owner: acquired.append(slug))
    with authority_context.bound(None):
        assert cli.run_waits(tick.store, "sw") == []
    assert acquired == ["sw"]


@pytest.mark.parametrize("held", ["none", "bare", "finished"])
def test_the_wait_pass_skips_ledger_reads_without_active_checked_waits(tick, monkeypatch, held):  # noqa: F811
    if held != "none":
        hold_run(tick)
    if held == "bare":
        idle.declare_wait(tick.store.redis, "sw", ME, 10_000_000, "a short break", 1)
    if held == "finished":
        from dataclasses import replace

        tick.store.put_agent("sw", replace(tick.store.agents("sw")[0], state="finished"))
    monkeypatch.setattr(cli, "LedgerClient", lambda: pytest.fail("idle ledger was read"))
    assert cli.run_waits(tick.store, "sw") == []
    assert tick.told() == []


def test_the_wait_command_checks_other_swarms_despite_a_failure_or_slow_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace
    from threading import Event
    from types import SimpleNamespace

    slow, checked = Event(), Event()

    def check(store: object, slug: str) -> list[str]:
        if slug == "broken":
            raise RuntimeError("unavailable")
        if slug == "slow":
            slow.set()
            assert checked.wait(5)
        else:
            assert slow.wait(5)
            checked.set()
        return ["wait checked"]

    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "")
    monkeypatch.setattr(cli.timer, "guard", lambda binary: True)
    monkeypatch.setattr(cli, "run_waits", check)
    cli.cmd_waits(SimpleNamespace(slugs=lambda: ["broken", "slow", "fast"]), Namespace())
    output = capsys.readouterr()
    assert set(output.out.splitlines()) == {"slow: wait checked", "fast: wait checked"}
    assert output.err.splitlines() == ["broken: RuntimeError: unavailable"]


def test_the_wait_command_runs_the_pass_of_every_swarm_at_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace
    from threading import Barrier
    from types import SimpleNamespace

    slugs = [f"sw{index}" for index in range(30)]
    together = Barrier(len(slugs), timeout=5)

    def meet(store: object, slug: str) -> list[str]:
        together.wait()
        return []

    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "")
    monkeypatch.setattr(cli.timer, "guard", lambda binary: True)
    monkeypatch.setattr(cli, "run_waits", meet)
    cli.cmd_waits(SimpleNamespace(slugs=lambda: slugs), Namespace())
    assert capsys.readouterr() == ("", "")


def test_the_wait_command_accepts_an_empty_swarm_list(monkeypatch, capsys):
    from argparse import Namespace
    from types import SimpleNamespace

    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "")
    cli.cmd_waits(SimpleNamespace(slugs=lambda: []), Namespace())
    assert capsys.readouterr() == ("", "")


def test_every_wait_pass_guards_the_scheduled_tick(monkeypatch, capsys):
    from argparse import Namespace
    from types import SimpleNamespace

    guarded = []
    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "")
    monkeypatch.setattr(cli.timer, "entry_point", lambda: "/installed/bin/agentihooks")
    monkeypatch.setattr(cli.timer, "guard", lambda binary: guarded.append(binary) or True)
    cli.cmd_waits(SimpleNamespace(slugs=lambda: []), Namespace())
    cli.cmd_waits(SimpleNamespace(slugs=lambda: []), Namespace())
    assert guarded == ["/installed/bin/agentihooks"] * 2
    assert capsys.readouterr() == ("", "")


def test_a_failed_tick_guard_is_logged_and_the_wait_pass_goes_on(monkeypatch, capsys):
    from argparse import Namespace
    from types import SimpleNamespace

    def broken(binary):
        raise OSError("no systemctl")

    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "")
    monkeypatch.setattr(cli.timer, "guard", broken)
    monkeypatch.setattr(cli, "run_waits", lambda store, slug: ["wait checked"])
    cli.cmd_waits(SimpleNamespace(slugs=lambda: ["sw"]), Namespace())
    output = capsys.readouterr()
    assert output.out == "sw: wait checked\n"
    assert output.err == "the scheduled swarm tick guard failed: OSError: no systemctl\n"


def test_a_guard_that_cannot_enable_the_tick_timer_warns(monkeypatch, capsys):
    from argparse import Namespace
    from types import SimpleNamespace

    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "")
    monkeypatch.setattr(cli.timer, "guard", lambda binary: False)
    cli.cmd_waits(SimpleNamespace(slugs=lambda: []), Namespace())
    assert capsys.readouterr() == (
        "",
        "warning: the scheduled swarm tick guard could not enable the swarm tick timer\n",
    )


def test_the_wait_command_refuses_a_run_outside_the_install(monkeypatch):
    from argparse import Namespace

    from scripts.swarm.store import SwarmError

    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "outside the installed checkout")
    with pytest.raises(SwarmError, match="the wait pass refused to run: outside the installed checkout"):
        cli.cmd_waits(None, Namespace())


def test_the_wait_pass_rechecks_ownership_after_reading_github(tick, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from scripts.swarm import fencing, lease
    from scripts.swarm.store import SwarmError

    hold_run(tick)
    before = idle.wait(tick.store.redis, "sw", ME)

    def changed_owner(*args):
        fencing.write(tick.store, "sw", lambda doc: doc.update(lease=None))
        lease.acquire(tick.store, "sw", "another-controller")
        return lambda url: None

    monkeypatch.setattr(cli.ledger_events, "tick_view", changed_owner)
    ledger = SimpleNamespace(state=lambda slug: {"tasks": []})
    with pytest.raises(SwarmError):
        cli.run_waits(tick.store, "sw", ledger)
    assert idle.wait(tick.store.redis, "sw", ME) == before
    assert tick.told() == []


def test_the_wait_pass_confirms_a_merge_wait_with_an_uncached_github_read(tick, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from tests.swarm.test_waits import LISTED, UNLISTED, URL

    tick.hold("merge", URL)
    monkeypatch.setattr(cli.ledger_events, "tick_view", lambda *args: {URL: UNLISTED}.get)
    monkeypatch.setattr(cli.ledger_events, "view", {URL: LISTED}.get)
    ledger = SimpleNamespace(state=lambda slug: {"tasks": []})
    assert cli.run_waits(tick.store, "sw", ledger) == []
    assert idle.wait(tick.store.redis, "sw", ME)["on"] == {"kind": "merge", "target": URL, "queued": True}
    assert tick.told() == []


def test_the_wait_pass_resolves_against_current_ledger_tasks(tick):  # noqa: F811
    from types import SimpleNamespace

    tick.hold("task", "t2")
    documents = {"sw": {"tasks": [{"id": "t2", "state": "done"}]}}
    ledger = SimpleNamespace(state=documents.__getitem__)
    assert cli.run_waits(tick.store, "sw", ledger) == [f"ended the wait of {ME}: task t2, now done"]
    assert idle.wait(tick.store.redis, "sw", ME) is None
    assert len(tick.told()) == 1


def test_the_wait_pass_resolves_waits_beside_an_open_red_check_notice(tick, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from tests.swarm.test_waits import URL

    tick.hold("task", "t2")
    notice = tick.inbox.send("swarm", "eng-1@sw", "A previous pull request has failed checks")
    tick.store.redis.hset(tick.store.key("sw", "red-notices"), notice.id, URL)
    monkeypatch.setattr(cli.ledger_events, "views", lambda urls, cache=None, ttl=None: {})
    documents = {"sw": {"tasks": [{"id": "t2", "state": "done"}]}}
    assert cli.run_waits(tick.store, "sw", SimpleNamespace(state=documents.__getitem__)) == [
        f"ended the wait of {ME}: task t2, now done"
    ]
    assert idle.wait(tick.store.redis, "sw", ME) is None
    assert tick.inbox.get(notice.id).state == "pending"
    assert tick.told() == [
        "A previous pull request has failed checks",
        "Your wait on task t2, now done has ended. Pick task t1 back up: "
        "agentihooks swarm sw done, block, or wait on the next thing.",
    ]


@pytest.mark.feature("run-wait-ends-on-suite-event")
def test_a_held_run_wait_learns_the_check_suite_of_its_run(actions: dict[str, Any]) -> None:
    held: dict[str, Any] = {"kind": "checks", "target": RUN}
    assert run_wait.run_resolution(RUN, held) == ""
    assert "suite" not in held
    actions["run"] = {"status": "completed", "conclusion": "success", "check_suite_id": 9}
    run_wait.forget(RUN)
    assert run_wait.run_resolution(RUN, held) == f"checks on {RUN}, now green"
    assert held["suite"] == "9"


@pytest.mark.feature("run-wait-suite-from-declaration")
def test_a_new_run_wait_carries_the_check_suite_of_its_run(
    started: Any,  # noqa: F811
    actions: dict[str, Any],
) -> None:
    store, _ = started
    actions["run"]["check_suite_id"] = 9
    assert run("sw", "--as", ME, "wait", "--on", "checks", RUN) == 0
    stored: Any = held(store)
    assert stored["on"] == {"kind": "checks", "target": RUN, "suite": "9"}


@pytest.mark.feature("run-wait-suite-from-declaration")
def test_a_run_that_cannot_be_read_is_still_waited_on_without_its_suite(
    started: Any,  # noqa: F811
    actions: dict[str, Any],
) -> None:
    store, _ = started
    actions["code"], actions["stderr"] = 1, b"HTTP 502: Bad Gateway"
    assert run("sw", "--as", ME, "wait", "--on", "checks", RUN) == 0
    stored: Any = held(store)
    assert stored["on"] == {"kind": "checks", "target": RUN}


SECOND = "https://github.com/org/repo/actions/runs/456"
THIRD = "https://github.com/org/repo/actions/runs/789"


@pytest.fixture
def several(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The state GitHub holds of each run by number, read past the run cache, and the numbers asked for."""
    state: dict[str, Any] = {"asked": [], "green": set()}

    def read(repo: str, number: str, caller: str) -> dict[str, Any]:
        state["asked"].append(number)
        assert len(state["asked"]) < 20, "the wait never moves past its finished runs"
        done = number in state["green"]
        ended = {"status": "completed", "conclusion": "success"} if done else {"status": "in_progress"}
        return {**ended, "check_suite_id": int(number) + 1}

    monkeypatch.setattr(run_wait, "_run", read)
    return state


@pytest.mark.feature("run-wait-several-runs")
def test_a_wait_on_several_runs_moves_on_and_ends_once_each_has_finished(several: dict[str, Any]) -> None:
    held: dict[str, Any] = {"kind": "checks", "target": RUN, "next": [SECOND, THIRD]}
    several["green"] = {"456"}
    assert run_wait.runs_resolution(held) == ""
    assert held == {"kind": "checks", "target": RUN, "next": [SECOND, THIRD], "suite": "124"}
    several["green"] = {"123", "456"}
    assert run_wait.runs_resolution(held) == ""
    done = [f"checks on {RUN}, now green", f"checks on {SECOND}, now green"]
    assert held == {"kind": "checks", "target": THIRD, "next": [], "suite": "790", "finished": done}
    several["green"] = {"789"}
    several["asked"].clear()
    assert run_wait.runs_resolution(held) == "; ".join([*done, f"checks on {THIRD}, now green"])
    assert several["asked"] == ["789"]


@pytest.mark.feature("run-wait-several-runs")
def test_a_run_that_cannot_be_read_never_carries_the_suite_of_the_run_before_it(
    several: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    read = run_wait._run

    def unreadable(repo: str, number: str, caller: str) -> dict[str, Any]:
        if number == "456":
            raise run_wait.Unreachable("HTTP 502")
        return read(repo, number, caller)

    monkeypatch.setattr(run_wait, "_run", unreadable)
    several["green"] = {"123"}
    held: dict[str, Any] = {"kind": "checks", "target": RUN, "next": [SECOND]}
    assert run_wait.runs_resolution(held) == ""
    assert held["target"] == SECOND
    assert "suite" not in held


@pytest.mark.feature("run-wait-several-runs")
def test_a_wait_moves_past_a_finished_run_that_names_no_suite(actions: dict[str, Any]) -> None:
    actions["run"] = {"status": "completed", "conclusion": "success"}
    held: dict[str, Any] = {"kind": "checks", "target": RUN, "next": [SECOND]}
    assert run_wait.targets(held) == [RUN, SECOND]
    assert run_wait.runs_resolution(held) == f"checks on {RUN}, now green; checks on {SECOND}, now green"
    assert run_wait.targets({"kind": "checks", "target": RUN}) == [RUN]


@pytest.fixture
def callers(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Each GitHub read of a red run with 101 failed jobs on two pages, by endpoint and caller."""
    asked: list[tuple[str, str]] = []

    def api(endpoint: str, caller: str) -> dict[str, Any]:
        asked.append((endpoint, caller))
        pages = {JOBS: range(100), f"{JOBS}&page=2": range(100, 101)}
        if endpoint in pages:
            return {"jobs": [job(f"unit {number}", "failure") for number in pages[endpoint]]}
        return {"status": "completed", "conclusion": "failure"}

    monkeypatch.setattr(run_wait, "_api", api)
    return asked


@pytest.mark.feature("swarm-run-wait")
def test_a_red_run_names_the_failed_jobs_of_every_page_read_as_the_waits_caller(
    callers: list[tuple[str, str]],
) -> None:
    failed = ", ".join(f"unit {number} failure" for number in range(101))
    outcome = f"checks on {RUN}, now red; the run concluded failure; failed jobs: {failed}"
    assert run_wait.runs_resolution({"kind": "checks", "target": RUN}) == outcome
    assert callers == [(endpoint, "waits.checks") for endpoint in (ENDPOINT, JOBS, f"{JOBS}&page=2")]


@pytest.mark.feature("run-wait-suite-from-declaration")
def test_a_declaration_reads_its_runs_under_its_own_caller_name(callers: list[tuple[str, str]]) -> None:
    run_wait.learn_suite({"kind": "checks", "target": RUN})
    assert callers == [(endpoint, "wait.declared") for endpoint in (ENDPOINT, JOBS, f"{JOBS}&page=2")]


@pytest.mark.feature("run-wait-several-runs")
def test_one_wait_is_declared_over_several_runs_naming_each_once(
    started: Any,  # noqa: F811
    actions: dict[str, Any],
) -> None:
    store, _ = started
    names = ["--on", "checks", RUN, "--on", "checks", SECOND, "--on", "checks", RUN]
    assert run("sw", "--as", ME, "wait", *names) == 0
    stored: Any = held(store)
    assert stored["on"] == {"kind": "checks", "target": RUN, "next": [SECOND]}


def _declare_two(number: str) -> int:
    """Declare one wait over the first run and the run ``number`` with the swarm command."""
    second = f"https://github.com/org/repo/actions/runs/{number}"
    return run("sw", "--as", ME, "wait", "--on", "checks", RUN, "--on", "checks", second)


@pytest.mark.feature("run-wait-declared-past-finished-runs")
def test_a_wait_declared_after_its_first_run_finished_carries_the_suite_of_the_run_still_going(
    started: Any,  # noqa: F811
    several: dict[str, Any],
) -> None:
    store, _ = started
    several["green"] = {"123"}
    assert _declare_two("456") == 0
    stored: Any = held(store)
    done = [f"checks on {RUN}, now green"]
    assert stored["on"] == {"kind": "checks", "target": SECOND, "next": [], "suite": "457", "finished": done}
    assert several["asked"] == ["123", "456"]


@pytest.mark.feature("run-wait-declared-past-finished-runs")
def test_a_wait_declared_after_every_run_finished_ends_at_the_next_pass_with_each_outcome(
    tick: Any,  # noqa: F811
    several: dict[str, Any],
) -> None:
    several["green"] = {"123", "456"}
    on = waits.on_all([["checks", RUN], ["checks", SECOND]], "t1")
    run_wait.learn_suite(on)
    idle.declare_wait(tick.store.redis, "sw", ME, 10_000_000, "", 1, on=on)
    assert tick.end() == [f"ended the wait of {ME}: checks on {RUN}, now green; checks on {SECOND}, now green"]


@pytest.mark.feature("run-wait-declared-past-finished-runs")
def test_a_declaration_asks_github_past_the_cached_running_read(
    started: Any,  # noqa: F811
    actions: dict[str, Any],
) -> None:
    store, _ = started
    assert run_wait.run_resolution(RUN) == ""
    actions["run"] = {"status": "completed", "conclusion": "success", "check_suite_id": 9}
    assert _declare_two("456") == 0
    stored: Any = held(store)
    assert stored["on"]["finished"] == [f"checks on {RUN}, now green"]
    assert stored["on"]["target"] == SECOND


@pytest.mark.feature("run-wait-several-runs")
@pytest.mark.parametrize(
    "other",
    [
        ("checks", "https://github.com/org/repo/pull/7"),
        ("task", "t2"),
        ("merge", SECOND),
        ("checks", f"{SECOND}/jobs/7"),
    ],
    ids=["pull-request", "task", "merge", "job"],
)
@pytest.mark.parametrize("first", [True, False])
def test_a_wait_over_several_targets_takes_only_runs(
    started: Any,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    other: tuple[str, str],
    first: bool,
) -> None:
    store, _ = started
    pairs = [other, ("checks", RUN)] if first else [("checks", RUN), other]
    assert run("sw", "--as", ME, "wait", *(word for pair in pairs for word in ("--on", *pair))) == 1
    assert (
        "one wait covers several targets only when each is a checks wait on an Actions run" in capsys.readouterr().err
    )
    assert held(store) is None


@pytest.mark.feature("run-wait-several-runs")
def test_the_wait_pass_tells_the_holder_of_several_runs_once_with_every_outcome(
    tick: Any,  # noqa: F811
    several: dict[str, Any],
) -> None:
    on = waits.on_all([["checks", RUN], ["checks", SECOND]], "t1")
    idle.declare_wait(tick.store.redis, "sw", ME, 10_000_000, "", 1, on=on)
    several["green"] = {"123"}
    assert tick.end() == []
    several["green"] = {"123", "456"}
    assert tick.end() == [f"ended the wait of {ME}: checks on {RUN}, now green; checks on {SECOND}, now green"]
