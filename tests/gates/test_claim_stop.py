import json
from typing import Any

import pytest

from scripts.gates import Call, Gate, Who
from scripts.gates.base import Decision
from scripts.gates.claim_stop import CHECKS_WAIT_MS, PLAIN, STREAK, ClaimStop, parked_by, refusal, ruling
from scripts.gates.progress import Progress
from scripts.gates.verdicts import Verdicts
from scripts.swarm import idle
from scripts.swarm.keyspace import ROOT as KEY_ROOT
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord, RedisStore

SLUG, ME = "demo", "engineer@100001-0001"
URL = "https://github.com/o/r/pull/7"
WHO = Who(name=ME, swarm=SLUG, lane="eng", task="t1")
STOP = Call("")
PENDING = PullRequest("OPEN", None, 1, False, False)
GREEN = PullRequest("OPEN", None, 1, False, True)
RED = PullRequest("OPEN", None, 1, True, True, ("tests (1)", "lint"))
MERGED = PullRequest("MERGED", 5, 1, False, True)
CLOSED = PullRequest("CLOSED", None, 1, False, True)


class FakeLedger:
    def __init__(self, task):
        self.rows = {task["id"]: task}
        self.comments, self.updates, self.reads = [], [], []

    def tasks(self, slug):
        raise AssertionError(f"read every task of {slug!r} on a Stop")

    def task(self, slug, task_id):
        assert slug == SLUG
        self.reads.append(task_id)
        return self.rows.get(task_id)

    def update_task(self, slug, task_id, fields, by="swarm", if_state=(), if_match=None):
        assert slug == SLUG
        row = self.rows[task_id]
        if if_state and row.get("state") not in if_state:
            return row
        if if_match and any(
            row.get(key, 0 if key == "claim_generation" else "") != value for key, value in if_match.items()
        ):
            return row
        self.updates.append((slug, task_id, fields, by))
        if "claimed_by" in fields and fields["claimed_by"] != row.get("claimed_by", ""):
            row["claim_generation"] = row.get("claim_generation", 0) + 1
        row.update(fields)
        return row

    def comment(self, slug, task_id, text, by):
        self.comments.append((slug, task_id, text, by))


@pytest.fixture
def rig(tmp_path):
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.put_agent(SLUG, AgentRecord(name=ME, lane="eng", task="t1", pane_id="p1", state="working"))
    store.claim(SLUG, "t1", ME, 600_000)
    task = {"id": "t1", "state": "claimed", "claimed_by": ME, "pr_url": ""}
    ledger = FakeLedger(task)
    pulls = {}
    clock = [1_000_000]
    gate = ClaimStop(
        connect=lambda: store, ledger=lambda: ledger, github=lambda url: pulls.get(url), now=lambda: clock[0]
    )

    def stop(who=WHO):
        return gate.decide(STOP, who, Verdicts(SLUG, gate.name, tmp_path))

    def rows():
        path = tmp_path / SLUG / "gates" / "log.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    rig = type("Rig", (), {})()
    rig.store, rig.ledger, rig.task, rig.pulls, rig.clock, rig.gate, rig.stop, rig.rows = (
        store,
        ledger,
        task,
        pulls,
        clock,
        gate,
        stop,
        rows,
    )
    return rig


def test_it_is_a_stop_gate_that_ships_enforcing():
    gate = ClaimStop()
    assert isinstance(gate, Gate)
    assert (gate.name, gate.default_mode, STREAK) == ("claim-stop", "enforce", 3)
    assert gate.matches(Call(""))
    assert not gate.matches(Call("Bash", {"command": "ls"}))


def test_ruling_follows_the_pull_request_then_the_wait():
    task = {"id": "t1", "pr_url": URL}
    assert ruling(task, MERGED, {"until": 1}) == ("merged", "")
    assert ruling(task, RED, {"until": 1}) == ("red", "")
    assert ruling(task, PENDING, None) == ("", URL)
    assert ruling(task, PullRequest("OPEN", None, 1, True, False), None) == ("", URL)
    assert ruling(task, GREEN, {"until": 1}) == ("", "")
    assert ruling(task, GREEN, None) == ("green", "")
    assert ruling(task, None, None) == ("", "")
    assert ruling({"id": "t1"}, None, None) == ("idle", "")
    assert ruling(task, CLOSED, None) == ("idle", "")
    assert ruling({"id": "t1"}, None, {"until": 1}) == ("", "")
    assert ruling(task, CLOSED, {"until": 1}) == ("", "")


@pytest.mark.parametrize("kind", ["task", "merge"])
def test_a_stop_on_red_checks_preserves_an_open_dependency_wait(rig, kind):
    rig.task["pr_url"], rig.pulls[URL] = URL, RED
    target = "repair" if kind == "task" else URL + "0"
    rig.ledger.rows["repair"] = {"id": "repair", "state": "pr"}
    rig.pulls[URL + "0"] = RED
    on = {"kind": kind, "target": target}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "shared repair", rig.clock[0], on=on)
    assert rig.stop() == Decision()
    assert rig.stop() == Decision()
    assert rig.stop() == Decision()
    assert rig.task["state"] == "claimed"
    assert idle.wait(rig.store.redis, SLUG, ME)["on"] == on
    if kind == "task":
        rig.ledger.rows["repair"]["state"] = "done"
    else:
        rig.pulls[target] = MERGED
    assert rig.stop().allowed
    rig.clock[0] += 60_000
    assert not rig.stop().allowed


@pytest.mark.parametrize(
    "on, expired",
    [
        ({"kind": "task", "target": "t1"}, False),
        ({"kind": "task", "target": "gone"}, False),
        ({"kind": "merge", "target": URL}, False),
        ({"kind": "reply", "target": "review"}, False),
        ({"kind": "task", "target": "repair"}, True),
    ],
)
def test_red_checks_pass_a_live_wait_and_refuse_an_expired_wait(rig, on, expired):
    rig.task["pr_url"], rig.pulls[URL] = URL, RED
    rig.ledger.rows["repair"] = {"id": "repair", "state": "pr"}
    until = rig.clock[0] - 1 if expired else rig.clock[0] + 60_000
    idle.declare_wait(rig.store.redis, SLUG, ME, until, "repair", rig.clock[0] - 120_000, on=on)
    assert rig.stop().allowed is not expired


def test_a_merged_task_stops_while_a_dependency_wait_is_live(rig):
    rig.task["pr_url"], rig.pulls[URL] = URL, MERGED
    rig.ledger.rows["repair"] = {"id": "repair", "state": "pr"}
    idle.declare_wait(
        rig.store.redis,
        SLUG,
        ME,
        rig.clock[0] + 60_000,
        "repair",
        rig.clock[0],
        on={"kind": "task", "target": "repair"},
    )
    assert rig.stop().allowed


@pytest.mark.parametrize("queued", [False, True])
def test_a_red_job_outside_a_passed_required_gate_rules_as_green_and_a_red_gate_as_red(queued):
    task = {"id": "t1", "pr_url": URL}
    pull = PullRequest("OPEN", None, 1, True, True, ("record pass",), gate_passed=True, queued=queued)
    assert ruling(task, pull, {"until": 1, "on": {"kind": "merge", "target": URL}}) == ("", "")
    assert ruling(task, pull, None) == ("green", "")
    gate_red = PullRequest("OPEN", None, 1, True, True, ("Gate — Required",), queued=queued)
    assert ruling(task, gate_red, {"until": 1, "on": {"kind": "merge", "target": URL}}) == ("red", "")


@pytest.mark.parametrize("queued", [False, True])
def test_a_stop_with_the_required_gate_green_and_another_job_red_passes_on_its_wait(rig, queued):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = PullRequest("OPEN", None, 1, True, True, ("record pass",), gate_passed=True, queued=queued)
    on = {"kind": "merge", "target": URL}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, f"merge of {URL}", rig.clock[0], on=on)
    assert rig.stop().allowed
    rig.pulls[URL] = PullRequest("OPEN", None, 1, True, True, ("Gate — Required",), queued=queued)
    assert rig.stop().allowed
    rig.clock[0] += 60_000
    decision = rig.stop()
    assert not decision.allowed
    assert decision.reason.startswith(f"checks failed on {URL}: Gate — Required. Fix")


def test_each_refusal_names_the_one_command_that_clears_it():
    task, block = {"id": "t1", "pr_url": URL}, f'agentihooks swarm {SLUG} block "<why>"'
    assert refusal("merged", SLUG, task, MERGED) == (
        f"your pull request {URL} merged: close the task now with agentihooks swarm {SLUG} done --pr {URL}"
    )
    assert refusal("red", SLUG, task, RED) == (
        f"checks failed on {URL}: tests (1), lint. Fix them and push, or block with {block}"
    )
    unnamed = PullRequest("OPEN", None, 1, True, True)
    assert refusal("red", SLUG, task, unnamed).startswith(f"checks failed on {URL}: a check. Fix")
    assert refusal("green", SLUG, task, GREEN) == (
        f"checks passed on {URL}: merge it, then run agentihooks swarm {SLUG} done --pr {URL}"
    )
    assert refusal("idle", SLUG, {"id": "t1"}, None) == (
        f"you hold task t1 with no open pull request and no wait. Name the wait: agentihooks swarm {SLUG} wait --on "
        "checks <pr or Actions run url> | reply <inbox item> | task <id>, or a bare wait of at most 60 minutes; or block with "
        f"{block}"
    )


@pytest.mark.parametrize("kind", ["ops", "tune", "troubleshoot", "research"])
def test_a_merged_noncode_task_passes_on_a_live_wait_and_owes_its_contract_without_one(kind):
    task = {"id": "t1", "pr_url": URL, "kind": kind}
    assert ruling(task, MERGED, {"until": 1, "reason": "measuring"}) == ("", "")
    assert ruling(task, MERGED, {"until": 1, "on": {"kind": "reply", "target": "m-1"}}) == ("", "")
    assert ruling(task, MERGED, {"until": 1, "on": {"kind": "task", "target": "t2"}}) == ("", "")
    assert ruling(task, MERGED, None) == ("contract", "")
    assert ruling(task, MERGED, {"until": 1, "on": {"kind": "checks", "target": URL}}) == ("contract", "")


@pytest.mark.parametrize("kind", [None, "code", "ci"])
def test_a_merged_code_or_ci_task_owes_done_whatever_it_waits_on(kind):
    task = {"id": "t1", "pr_url": URL, **({"kind": kind} if kind else {})}
    assert ruling(task, MERGED, {"until": 1, "reason": "measuring"}) == ("merged", "")
    assert ruling(task, MERGED, None) == ("merged", "")


@pytest.mark.parametrize(
    "kind, proof",
    [
        ("ops", '--command "<command>" --output "<its output>"'),
        ("tune", '--command "<command>" --output "<its output>"'),
        (
            "troubleshoot",
            '--root-cause "<cause>" --evidence "<what shows it>" --fix <pr or commit url> | --filed "<follow up>"',
        ),
        ("research", "--finding <link>"),
    ],
)
def test_the_contract_refusal_names_the_proof_its_kind_closes_on(kind, proof):
    task, block = {"id": "t1", "pr_url": URL, "kind": kind}, f'agentihooks swarm {SLUG} block "<why>"'
    assert refusal("contract", SLUG, task, MERGED) == (
        f"your pull request {URL} merged, and {kind} task t1 closes on its proof contract: close it with agentihooks "
        f"swarm {SLUG} done {proof}. Name the wait: agentihooks swarm {SLUG} wait --on checks <pr or Actions run url> | reply "
        f"<inbox item> | task <id>, or a bare wait of at most 60 minutes; or block with {block}"
    )


def test_a_stop_with_no_pull_request_and_no_wait_is_blocked(rig):
    decision = rig.stop()
    assert not decision.allowed
    assert "you hold task t1 with no open pull request and no wait" in decision.reason
    assert decision.reason.endswith("(stop block 1 of 2; the next one blocks the task)")


def test_a_stop_after_the_merge_is_blocked(rig):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = MERGED
    decision = rig.stop()
    assert not decision.allowed and "merged: close the task now" in decision.reason


@pytest.mark.parametrize("on", [None, {"kind": "checks", "target": URL}])
def test_a_merged_task_stops_on_a_live_wait_until_it_expires(rig, on):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = MERGED
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "ledger recovery", rig.clock[0], on=on)
    assert rig.stop().allowed
    rig.clock[0] += 60_000
    assert not rig.stop().allowed


def test_a_recorded_ledger_outage_passes_until_recovery(rig):
    from unittest.mock import patch

    from scripts.swarm import outage

    assert not rig.stop().allowed
    assert not rig.stop().allowed
    outage.observe(SLUG, "ledger", ["ledger HTTP 502"], rig.clock[0])
    with patch.object(rig.gate, "_ledger", side_effect=AssertionError("ledger read during outage")):
        assert rig.stop().allowed
    outage.observe(SLUG, "ledger", [], rig.clock[0] + 1)
    assert not rig.stop().allowed
    assert not rig.stop().allowed


def test_another_swarms_ledger_outage_does_not_release_the_claim(rig):
    from scripts.swarm import outage

    outage.observe("other-swarm", "ledger", ["ledger HTTP 502"], rig.clock[0])
    assert not rig.stop().allowed


def test_a_nonledger_outage_does_not_release_the_claim(rig):
    from scripts.swarm import outage

    outage.observe(SLUG, "provider", ["provider unavailable"], rig.clock[0])
    assert not rig.stop().allowed


@pytest.mark.parametrize("generation", [None, 4])
@pytest.mark.parametrize("offset", [1, 60_000])
def test_future_verification_stop_passes_and_releases_its_claim(rig, offset, generation):
    rig.task.update(
        state="pr",
        pr_url=URL,
        kind="ops",
        awaiting="verify",
        contract={"after": "yes", "after_at": str(rig.clock[0] + offset)},
    )
    rig.pulls[URL] = MERGED
    if generation is not None:
        rig.task["claim_generation"] = generation
    other = AgentRecord(name="other", lane="eng", task="t2", state="working")
    rig.store.put_agent(SLUG, other)
    assert rig.stop().allowed
    assert rig.store.claimant(SLUG, "t1") is None
    assert next(a for a in rig.store.agents(SLUG) if a.name == "other") == other
    assert next(a for a in rig.store.agents(SLUG) if a.name == ME).state == "finished"
    assert rig.task["awaiting"] == "verify"
    assert rig.task["state"] == "open"
    assert rig.task["claimed_by"] == ""
    assert rig.task["claim_generation"] == (generation or 0) + 1
    assert rig.rows() == []


@pytest.mark.parametrize("kind", ["ops", "code"])
@pytest.mark.parametrize("after_at", ["", "999999", "1000000"])
def test_due_or_unscheduled_verification_stop_still_owes_contract(rig, after_at, kind):
    rig.task.update(
        state="pr",
        pr_url=URL,
        kind=kind,
        awaiting="verify",
        contract={"after": "yes", "after_at": after_at},
    )
    rig.pulls[URL] = MERGED
    decision = rig.stop()
    assert not decision.allowed
    assert "contract" in decision.reason
    assert rig.store.claimant(SLUG, "t1") == ME


@pytest.mark.parametrize(
    "changed",
    [
        {"state": "done"},
        {"claimed_by": "successor"},
        {"pr_url": "https://github.com/o/r/pull/8"},
        {"awaiting": "merge"},
        {"claim_generation": 2},
    ],
)
def test_verification_release_preserves_a_changed_task(rig, monkeypatch, changed):
    rig.task.update(
        state="pr",
        pr_url=URL,
        kind="ops",
        awaiting="verify",
        claim_generation=1,
        contract={"after": "yes", "after_at": "1000001"},
    )
    rig.pulls[URL] = MERGED
    update = rig.ledger.update_task

    def race(slug, task_id, fields, **kwargs):
        rig.task.update(changed)
        return update(slug, task_id, fields, **kwargs)

    monkeypatch.setattr(rig.ledger, "update_task", race)
    decision = rig.stop()
    if "pr_url" not in changed and "awaiting" not in changed:
        assert not decision.allowed
    assert rig.store.claimant(SLUG, "t1") == ME
    assert rig.store.agents(SLUG)[0].state == "working"
    assert rig.ledger.updates == []
    assert all(rig.task[key] == value for key, value in changed.items())


def test_a_future_contract_without_verification_still_owes_its_proof(rig):
    rig.task.update(state="pr", pr_url=URL, kind="code", contract={"after": "yes", "after_at": "1000001"})
    rig.pulls[URL] = MERGED
    decision = rig.stop()
    assert not decision.allowed and "contract" in decision.reason
    assert '--command "<command>" --output "<its output>"' in decision.reason
    assert rig.store.claimant(SLUG, "t1") == ME


@pytest.mark.parametrize(
    "reply",
    [
        {"state": "pr", "claimed_by": "", "claim_generation": 2},
        {"state": "open", "claimed_by": "successor", "claim_generation": 2},
        {"state": "open", "claimed_by": "", "claim_generation": 1},
        {"state": "open", "claimed_by": ""},
    ],
)
def test_an_unconfirmed_verification_release_keeps_the_owner(rig, monkeypatch, reply):
    rig.task.update(
        state="pr",
        pr_url=URL,
        kind="ops",
        awaiting="verify",
        claim_generation=1,
        contract={"after": "yes", "after_at": "1000001"},
    )
    rig.pulls[URL] = MERGED
    monkeypatch.setattr(rig.ledger, "update_task", lambda *args, **kwargs: reply)
    assert not rig.stop().allowed
    assert rig.store.claimant(SLUG, "t1") == ME
    assert rig.store.agents(SLUG)[0].state == "working"


def test_verification_release_accepts_a_legacy_missing_pull_field(rig):
    rig.task.update(state="pr", kind="ops", awaiting="verify", contract={"after_at": "1000001"})
    del rig.task["pr_url"]
    assert rig.stop().allowed
    assert rig.task["state"] == "open"
    assert rig.store.claimant(SLUG, "t1") is None


def test_a_merged_first_half_clears_the_active_pull_request_and_the_second_half_stops_on_a_wait(rig):
    rig.task.update(state="pr", pr_url=URL, split=["1-10", "11-20"], split_pulls=[URL])
    rig.pulls[URL] = MERGED
    assert "you hold task t1 with no open pull request and no wait" in rig.stop().reason
    assert rig.ledger.updates == [(SLUG, "t1", {"pr_url": "", "state": "claimed"}, "swarm")]
    assert (rig.task["split"], rig.task["split_pulls"]) == (["1-10", "11-20"], [URL])
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "second half", rig.clock[0])
    assert rig.stop().allowed
    rig.clock[0] += 60_000
    second = URL + "1"
    rig.task.update(state="pr", pr_url=second, split_pulls=[URL, second])
    rig.pulls[second] = PENDING
    assert rig.stop().allowed
    assert len(rig.ledger.updates) == 1


def test_the_half_reset_writes_only_a_task_still_in_pr(rig):
    rig.task.update(state="claimed", pr_url=URL, split=["1-10", "11-20"], split_pulls=[URL])
    rig.pulls[URL] = MERGED
    assert "you hold task t1 with no open pull request and no wait" in rig.stop().reason
    assert (rig.ledger.updates, rig.task["pr_url"]) == ([], URL)


def test_the_second_half_stops_on_its_own_pull_request_and_its_merge_owes_done(rig):
    second = URL + "1"
    rig.task.update(state="pr", pr_url=second, split=["1-10", "11-20"], split_pulls=[URL, second])
    rig.pulls[URL], rig.pulls[second] = MERGED, PENDING
    assert rig.stop().allowed
    rig.pulls[second] = MERGED
    assert rig.stop().allowed
    rig.clock[0] += CHECKS_WAIT_MS
    decision = rig.stop()
    assert not decision.allowed and f"{second} merged: close the task now" in decision.reason
    assert rig.ledger.updates == []


def test_a_tune_task_with_a_merged_fix_stops_on_its_measurement_wait_until_the_wait_ends(rig):
    rig.task.update(state="pr", pr_url=URL, kind="tune")
    rig.pulls[URL] = MERGED
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "after measurement", rig.clock[0])
    assert rig.stop().allowed
    rig.clock[0] += 60_000
    decision = rig.stop()
    assert not decision.allowed
    assert decision.reason.startswith(f"your pull request {URL} merged, and tune task t1 closes on its proof contract")


def test_a_tune_task_stops_on_live_checks_wait_and_owes_contract_after_expiry(rig):
    rig.task.update(state="pr", pr_url=URL, kind="tune")
    rig.pulls[URL] = PENDING
    assert rig.stop().allowed
    rig.pulls[URL] = MERGED
    assert rig.stop().allowed
    rig.clock[0] += CHECKS_WAIT_MS
    for _ in range(STREAK - 1):
        assert not rig.stop().allowed
    assert rig.stop().allowed
    assert rig.ledger.rows["t1"]["state"] == "blocked"
    assert rig.ledger.comments[0][2].endswith(f"while {PLAIN['contract']}.")


def test_a_stop_on_pending_checks_passes_and_records_a_checked_wait(rig):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = PENDING
    assert rig.stop().allowed
    held = idle.wait(rig.store.redis, SLUG, ME)
    assert held["on"] == {"kind": "checks", "target": URL}
    assert held["at"] == rig.clock[0] and held["until"] > rig.clock[0]
    assert held["reason"] == f"checks on {URL}"


@pytest.mark.parametrize(
    "on",
    [
        {"kind": "reply", "target": "a1b2c3"},
        {"kind": "task", "target": "t9"},
        {"kind": "checks", "target": "https://github.com/o/r/actions/runs/123"},
    ],
)
def test_a_stop_on_pending_checks_keeps_a_live_reply_task_or_run_wait_and_its_reason(rig, on):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = PENDING
    until = rig.clock[0] + 60_000
    idle.declare_wait(rig.store.redis, SLUG, ME, until, "the reviewer's answer", rig.clock[0] - 1, on=on)
    rig.clock[0] += 1_000
    assert rig.stop().allowed
    held = idle.wait(rig.store.redis, SLUG, ME)
    assert (held["on"], held["reason"], held["until"]) == (on, "the reviewer's answer", until)


def test_a_stop_on_pending_checks_replaces_an_expired_reply_wait_with_the_checks_wait(rig):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = PENDING
    on = {"kind": "reply", "target": "a1b2c3"}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "the reviewer's answer", rig.clock[0], on=on)
    rig.clock[0] += 60_000
    assert rig.stop().allowed
    held = idle.wait(rig.store.redis, SLUG, ME)
    assert held["on"] == {"kind": "checks", "target": URL}
    assert held["reason"] == f"checks on {URL}"


def test_a_stop_on_pending_checks_turns_a_live_bare_wait_into_the_checks_wait(rig):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = PENDING
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "reviewers", rig.clock[0])
    assert rig.stop().allowed
    assert idle.wait(rig.store.redis, SLUG, ME)["on"] == {"kind": "checks", "target": URL}


@pytest.mark.feature("claim-stop-keeps-merge-wait")
def test_a_stop_on_pending_checks_keeps_a_live_merge_wait_on_the_queued_pull_request(rig: Any) -> None:
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = PullRequest("OPEN", None, 1, False, False, queued=True)
    on = {"kind": "merge", "target": URL}
    until = rig.clock[0] + 60 * 60_000
    idle.declare_wait(rig.store.redis, SLUG, ME, until, f"merge of {URL}", rig.clock[0] - 1, on=on)
    rig.clock[0] += 1_000
    assert rig.stop().allowed
    held = idle.wait(rig.store.redis, SLUG, ME)
    assert held is not None
    assert (held["on"], held["reason"], held["until"]) == (on, f"merge of {URL}", until)
    rig.pulls[URL] = PullRequest("OPEN", None, 1, False, True, queued=True)
    rig.clock[0] += 1_000
    assert rig.stop().allowed
    held = idle.wait(rig.store.redis, SLUG, ME)
    assert held is not None and held["on"] == on


def test_a_live_checks_wait_on_another_pull_request_reads_that_pull_request(rig, tmp_path):
    other = "https://github.com/o/r/pull/8"
    rig.task.update(state="pr", pr_url=URL)
    asked = []

    def view(url):
        if url is None:
            raise TypeError("expected string or bytes-like object, got 'NoneType'")
        asked.append(url)
        return PENDING

    gate = ClaimStop(connect=lambda: rig.store, ledger=lambda: rig.ledger, github=view, now=lambda: rig.clock[0])
    on = {"kind": "checks", "target": other}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "the other half", rig.clock[0], on=on)
    assert gate.decide(STOP, WHO, Verdicts(SLUG, gate.name, tmp_path)).allowed
    assert asked == [URL, other]


def test_a_live_wait_lets_the_stop_through_and_an_expired_one_does_not(rig):
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "reviewers", rig.clock[0])
    assert rig.stop().allowed
    rig.clock[0] += 60_000
    assert not rig.stop().allowed


def test_the_third_block_in_a_row_blocks_the_task_and_lets_the_stop_through(rig):
    assert not rig.stop().allowed
    second = rig.stop()
    assert not second.allowed and second.reason.endswith("(stop block 2 of 2; the next one blocks the task)")
    assert rig.stop().allowed
    assert rig.ledger.rows["t1"]["state"] == "blocked"
    assert rig.ledger.updates == [(SLUG, "t1", {"state": "blocked"}, ME)]
    (slug, task_id, text, by) = rig.ledger.comments[0]
    assert (slug, task_id, by) == (SLUG, "t1", ME)
    assert text == (
        "Blocked by the stop gate: the agent stopped 3 times while it held the task with no pull request and no wait."
    )
    assert rig.store.claimant(SLUG, "t1") is None
    assert [(a.state, a.pane_id) for a in rig.store.agents(SLUG)] == [("finished", "p1")]
    assert [(r["gate"], r["kind"], r["agent"], r["tool"]) for r in rig.rows()] == [("claim-stop", "blocked", ME, "")]
    assert rig.store.redis.get(f"{KEY_ROOT}:swarm:{SLUG}:stop-blocks:{ME}") is None


@pytest.mark.parametrize("scope", ["session", "agent", "task"])
def test_a_lift_clears_prior_stops_and_expiry_requires_three_new_stops(rig, tmp_path, monkeypatch, scope):
    from scripts.gates import lift

    clock = [1_790_000_000.0]
    monkeypatch.setattr(lift.time, "time", lambda: clock[0])
    state = Verdicts(SLUG, rig.gate.name, tmp_path)
    call = Call("", session="stopping-session")
    assert not rig.gate.decide(call, WHO, state).allowed
    assert not rig.gate.decide(call, WHO, state).allowed
    paths = {
        "session": lift.lift_path(SLUG, call.session, rig.gate.name, tmp_path),
        "agent": lift.agent_lift_path(SLUG, ME, rig.gate.name, tmp_path),
        "task": lift.task_lift_path(SLUG, WHO.task, rig.gate.name, tmp_path),
    }
    path = paths[scope]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": clock[0]}))

    for _ in range(4):
        assert rig.gate.decide(call, WHO, state).allowed
        assert rig.task["state"] == "claimed"
        assert rig.store.claimant(SLUG, WHO.task) == ME
    assert rig.ledger.updates == []
    assert rig.rows() == []

    clock[0] += lift.LIFT_SECONDS
    first = rig.gate.decide(call, WHO, state)
    assert not first.allowed and "stop block 1 of 2" in first.reason
    assert not rig.gate.decide(call, WHO, state).allowed
    assert rig.gate.decide(call, WHO, state).allowed
    assert rig.task["state"] == "blocked"


@pytest.mark.parametrize("invalid", ["expired", "moved-head"])
def test_an_invalid_task_lift_cannot_fall_back_to_its_fresh_agent_lift(rig, tmp_path, monkeypatch, invalid):
    from scripts.gates import intent, lift

    now = 1_790_000_000.0
    monkeypatch.setattr(lift.time, "time", lambda: now)
    monkeypatch.setattr(intent, "pr_head", lambda url: "new-head")
    state = Verdicts(SLUG, rig.gate.name, tmp_path)
    lift.lift_agent(WHO, rig.gate.name, tmp_path, now=now)
    record = {"at": now - lift.LIFT_SECONDS}
    if invalid == "moved-head":
        record = {"at": now, "url": URL, "head": "old-head"}
    lift.task_lift_path(SLUG, WHO.task, rig.gate.name, tmp_path).write_text(json.dumps(record))

    first = rig.gate.decide(STOP, WHO, state)
    assert not first.allowed and "stop block 1 of 2" in first.reason
    assert not rig.gate.decide(STOP, WHO, state).allowed
    assert rig.gate.decide(STOP, WHO, state).allowed
    assert rig.task["state"] == "blocked"


@pytest.mark.parametrize("owed", sorted(PLAIN))
def test_each_plain_cause_is_a_short_ledger_line(owed):
    words = PLAIN[owed].split()
    assert 8 <= len(words) <= 14 and "-" not in PLAIN[owed] and "/" not in PLAIN[owed]


@pytest.mark.parametrize("pull, owed", [(MERGED, "merged"), (RED, "red"), (GREEN, "green")])
def test_the_block_note_names_what_was_owed(rig, pull, owed):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = pull
    for _ in range(STREAK):
        rig.stop()
    assert rig.ledger.rows["t1"]["state"] == "blocked"
    assert rig.ledger.comments[0][2].endswith(f"while {PLAIN[owed]}.")
    assert rig.rows()[0]["reason"] == refusal(owed, SLUG, rig.task, pull)


def test_an_outcome_between_blocks_starts_the_count_again(rig):
    assert not rig.stop().allowed
    assert not rig.stop().allowed
    rig.clock[0] += 1
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", rig.clock[0])
    rig.clock[0] += 1
    again = rig.stop()
    assert not again.allowed and again.reason.endswith("(stop block 1 of 2; the next one blocks the task)")


def test_a_stop_that_passes_starts_the_count_again(rig):
    assert not rig.stop().allowed
    assert not rig.stop().allowed
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "reviewers", rig.clock[0])
    assert rig.stop().allowed
    idle.end_wait(rig.store.redis, SLUG, ME, rig.clock[0])
    again = rig.stop()
    assert not again.allowed and again.reason.endswith("(stop block 1 of 2; the next one blocks the task)")


@pytest.mark.parametrize(
    "who",
    [
        Who(name=ME, swarm="", lane="eng", task="t1"),
        Who(name=ME, swarm=SLUG, lane="eng", task=""),
        Who(name="master@100001-0001", swarm=SLUG, lane="master", task="t1"),
        Who(name="planner@100001-0001", swarm=SLUG, lane="plan", task="t1"),
    ],
)
def test_only_a_pinned_worker_with_a_task_is_gated(rig, who):
    def unread(slug):
        raise AssertionError(f"read the ledger of {slug!r} for an agent the gate skips")

    rig.ledger.task = lambda slug, task_id: unread(slug)
    assert rig.stop(who).allowed


def test_a_stop_reads_only_its_own_task(rig):
    rig.ledger.rows["other"] = {"id": "other", "state": "open"}
    rig.stop()
    assert rig.ledger.reads == ["t1"]


def test_a_wait_on_a_task_reads_only_that_dependency(rig):
    rig.ledger.rows["d0"] = {"id": "d0", "state": "claimed"}
    idle.declare_wait(
        rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "task d0", rig.clock[0], on={"kind": "task", "target": "d0"}
    )
    assert rig.stop().allowed
    assert rig.ledger.reads == ["t1", "d0"]


@pytest.mark.parametrize("on", [{"kind": "task"}, {"kind": "merge", "target": "d0"}])
def test_a_wait_naming_no_task_reads_no_dependency(rig, on):
    rig.ledger.rows["d0"] = {"id": "d0", "state": "claimed"}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, "waiting", rig.clock[0], on=on)
    rig.stop()
    assert rig.ledger.reads == ["t1"]


def test_a_ci_worker_is_gated(rig):
    ci = "ci@100001-0001"
    rig.task.update(claimed_by=ci)
    assert not rig.stop(Who(name=ci, swarm=SLUG, lane="ci", task="t1")).allowed


@pytest.mark.parametrize(
    "fields", [{"state": "open"}, {"state": "done"}, {"state": "blocked"}, {"claimed_by": "engineer@100001-0002"}]
)
def test_a_task_not_held_in_claimed_or_pr_lets_the_stop_through(rig, fields):
    rig.task.update(fields)
    assert rig.stop().allowed


def test_a_task_missing_from_the_ledger_lets_the_stop_through(rig):
    assert rig.stop(Who(name=ME, swarm=SLUG, lane="eng", task="t9")).allowed


def _finish(rig, name=ME):
    rig.store.put_agent(SLUG, AgentRecord(name=name, lane="eng", task="t1", pane_id="p1", state="finished"))


@pytest.mark.parametrize("dependency", ["claimed", "done"])
def test_a_task_its_claimant_parked_and_handed_off_lets_the_stop_through(rig, dependency):
    rig.ledger.rows["d0"] = {"id": "d0", "state": dependency}
    rig.task.update(parked_on=["d0"])
    _finish(rig)
    rig.store.put_agent(SLUG, AgentRecord(name="engineer@100001-0002", lane="eng", task="t2", state="working"))
    assert rig.stop() == Decision()
    assert rig.store.redis.get(rig.store.key(SLUG, "stop-blocks", ME)) is None


def test_a_working_successor_on_a_parked_task_owes_its_stop(rig):
    rig.ledger.rows["d0"] = {"id": "d0", "state": "done"}
    rig.task.update(parked_on=["d0"])
    decision = rig.stop()
    assert not decision.allowed and "you hold task t1 with no open pull request and no wait" in decision.reason


def test_a_handed_off_claimant_with_nothing_parked_owes_its_stop(rig):
    _finish(rig)
    assert not rig.stop().allowed


@pytest.mark.parametrize("successor_claimed", [False, True])
def test_an_accepted_handoff_releases_only_its_predecessors_stop(rig: Any, successor_claimed: bool) -> None:
    from scripts.gates.claim_stop import Streak
    from scripts.handoff import transfers

    assert not rig.stop().allowed
    assert not rig.stop().allowed
    predecessor = next(agent for agent in rig.store.agents(SLUG) if agent.name == ME)
    transfer = transfers.record(rig.store, SLUG, predecessor, "context", "Accepted handoff", rig.clock[0])
    _finish(rig)
    successor = AgentRecord(name="engineer@100001-0002", lane="eng", task="t1", state="working")
    rig.store.put_agent(SLUG, successor)
    rig.store.clear_handoff(SLUG, "t1")
    if successor_claimed:
        rig.task["claimed_by"] = successor.name
        rig.store.release(SLUG, "t1", ME)
        rig.store.claim(SLUG, "t1", successor.name, 600_000)
    before = dict(rig.task)
    owner = rig.store.claimant(SLUG, "t1")

    for _ in range(3):
        assert rig.stop() == Decision()
        assert rig.task == before
        assert rig.store.claimant(SLUG, "t1") == owner
        assert rig.store.redis.get(Streak(rig.store, SLUG, ME).key) is None
        assert transfers.get(rig.store, SLUG, transfer["id"]) == transfer
        assert successor in rig.store.agents(SLUG)
    assert rig.ledger.updates == []
    assert rig.ledger.comments == []
    assert rig.rows() == []
    if successor_claimed:
        assert not rig.stop(Who(name=successor.name, swarm=SLUG, lane="eng", task="t1")).allowed


@pytest.mark.parametrize("mismatch", ["predecessor", "task", "handoff", "working"])
def test_an_unaccepted_or_unrelated_transfer_does_not_release_stop(rig: Any, mismatch: str) -> None:
    from dataclasses import replace

    from scripts.handoff import transfers

    predecessor = next(agent for agent in rig.store.agents(SLUG) if agent.name == ME)
    if mismatch == "predecessor":
        predecessor = replace(predecessor, name="engineer@100001-0002")
    if mismatch == "task":
        predecessor = replace(predecessor, task="t2")
    text = "" if mismatch == "handoff" else "Accepted handoff"
    transfers.record(rig.store, SLUG, predecessor, "context", text, rig.clock[0])
    if mismatch != "working":
        _finish(rig)
    assert not rig.stop().allowed
    assert rig.task["state"] == "claimed"


def test_only_the_stopping_agents_own_record_releases_a_parked_task(rig):
    rig.task.update(parked_on=["d0"])
    _finish(rig, "engineer@100001-0002")
    assert not rig.stop().allowed


def test_parked_by_reads_the_parked_list_and_the_callers_record(rig):
    _finish(rig)
    assert parked_by(rig.store, WHO, {"parked_on": ["d0"]})
    assert not parked_by(rig.store, WHO, {"depends_on": ["d0"]})
    assert not parked_by(rig.store, WHO, {"parked_on": []})
    assert not parked_by(rig.store, Who(name=ME, swarm="other", lane="eng", task="t1"), {"parked_on": ["d0"]})


def test_a_pull_request_github_cannot_read_lets_the_stop_through(rig):
    rig.task.update(state="pr", pr_url=URL)
    assert rig.stop().allowed
    assert idle.wait(rig.store.redis, SLUG, ME) is None


def test_the_third_block_with_no_agent_record_still_blocks_the_task(rig):
    rig.store.drop_agent(SLUG, ME)
    rig.stop()
    rig.stop()
    assert rig.stop().allowed
    assert rig.ledger.rows["t1"]["state"] == "blocked"
    assert rig.store.claimant(SLUG, "t1") is None
    assert [(a.name, a.lane, a.task, a.state) for a in rig.store.agents(SLUG)] == [(ME, "eng", "t1", "finished")]


def test_an_outcome_before_the_first_block_leaves_the_count_running(rig):
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", rig.clock[0] - 5)
    assert not rig.stop().allowed
    second = rig.stop()
    assert second.reason.endswith("(stop block 2 of 2; the next one blocks the task)")
    held = json.loads(rig.store.redis.get(f"{KEY_ROOT}:swarm:{SLUG}:stop-blocks:{ME}"))
    assert held == {"count": 2, "at": rig.clock[0]}


def test_an_outcome_at_the_moment_of_a_block_belongs_before_it(rig):
    assert not rig.stop().allowed
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", rig.clock[0])
    assert rig.stop().reason.endswith("(stop block 2 of 2; the next one blocks the task)")


def test_the_real_clock_reads_milliseconds():
    import time

    assert abs(ClaimStop().now() - time.time() * 1000) < 5_000


def test_the_gate_entry_runs_it_by_name():
    from scripts.gates.entry import GATES

    assert isinstance(GATES["claim-stop"], ClaimStop)


def test_a_live_checks_wait_on_another_pull_request_passes_until_expiry(rig):
    other = URL + "1"
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL], rig.pulls[other] = RED, PENDING
    on = {"kind": "checks", "target": other}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, f"checks on {other}", rig.clock[0], on=on)
    assert rig.stop().allowed
    assert idle.wait(rig.store.redis, SLUG, ME)["on"] == on
    rig.pulls[other] = GREEN
    assert rig.stop().allowed
    rig.pulls[other] = RED
    assert rig.stop().allowed
    rig.pulls[other] = MERGED
    assert rig.stop().allowed
    assert idle.wait(rig.store.redis, SLUG, ME)["on"] == on
    rig.clock[0] += 60_000
    assert rig.stop().reason.startswith(f"checks failed on {URL}: tests (1), lint. Fix")


def test_a_live_checks_wait_on_a_run_lets_a_red_pull_request_stop(rig):
    run = "https://github.com/o/r/actions/runs/123"
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = RED
    on = {"kind": "checks", "target": run}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, f"checks on {run}", rig.clock[0], on=on)
    assert rig.stop().allowed
    assert rig.stop().allowed
    assert rig.stop().allowed
    assert rig.task["state"] == "pr"


def test_a_checks_wait_on_the_task_pull_request_passes_until_it_expires(rig):
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL] = PENDING
    on = {"kind": "checks", "target": URL}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, f"checks on {URL}", rig.clock[0], on=on)
    assert rig.stop().allowed
    assert idle.wait(rig.store.redis, SLUG, ME)["until"] == rig.clock[0] + CHECKS_WAIT_MS
    rig.pulls[URL] = RED
    assert rig.stop().allowed
    rig.clock[0] += CHECKS_WAIT_MS
    assert rig.stop().reason.startswith(f"checks failed on {URL}: tests (1), lint. Fix")


def test_a_merged_task_stops_while_a_live_checks_wait_names_another_pull_request(rig):
    other = URL + "1"
    rig.task.update(state="pr", pr_url=URL)
    rig.pulls[URL], rig.pulls[other] = MERGED, PENDING
    on = {"kind": "checks", "target": other}
    idle.declare_wait(rig.store.redis, SLUG, ME, rig.clock[0] + 60_000, f"checks on {other}", rig.clock[0], on=on)
    assert rig.stop().allowed


@pytest.mark.feature("reviewer-worker-gates")
@pytest.mark.parametrize("lane", ["eng", "ci", "review"])
def test_worker_lanes_cannot_stop_with_an_unfinished_claim(
    rig: Any, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    monkeypatch.setattr("scripts.gates.claim_stop.lane_of", lambda name: lane)
    assert not rig.stop(Who(name=WHO.name, swarm=SLUG, lane=lane, task="t1")).allowed
