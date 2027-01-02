import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli, merge_queue, ready
from scripts.swarm.store import SwarmError
from tests.store_double import StoreDouble
from tests.swarm.test_ready import AGENT, GREEN, HEAD, MERGED, NOW, QUEUED, RED, URL
from tests.swarm.test_ready import env as env
from tests.swarm.test_ready import merging as merging
from tests.swarm.test_ready import release as hand_over
from tests.swarm.test_ready import released as released
from tests.swarm.test_ready import tmp_path as tmp_path

pytestmark = pytest.mark.unit
SEAT = "slave@sw"
SLAVE = "slave@a1b2c3-0002"
OTHER_SLAVE = "slave@a1b2c3-0003"
MASTER = "master@a1b2c3-0004"
DRAFT = replace(GREEN, draft=True)
RELEASE = {"seat": SEAT, "by": SLAVE, "at": NOW, "url": URL}
HELD = f"{URL} is held for the word of {SEAT}"


def kept(merging: SimpleNamespace) -> dict[str, Any]:
    """The ready record of the released task."""
    found: Any = ready.record(merging.store, "sw", "t1")
    return found


def drafted_run(merging: SimpleNamespace, now: int = NOW) -> tuple[list[str], list[tuple[str, bool]]]:
    """One whole pass whose draft changes land on the pull request it reads."""
    changes: list[tuple[str, bool]] = []

    def draft(url: str, wanted: bool) -> None:
        changes.append((url, wanted))
        merging.pulls[url] = replace(merging.pulls[url], draft=wanted)

    run = ready.Pass(
        merging.store, "sw", merging.ledger, merging.pulls.get, merging.pulls.get, now, merging.queue, draft=draft
    )
    return ready.merge_pass(run, merging.rows), changes


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_whole_pass_leaves_a_held_green_task_alone_and_names_the_seat(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    merging.rows["t1"]["merge_hold"] = SEAT
    merging.pulls[URL] = DRAFT
    for minute in range(0, 90, 30):
        assert merging.run(NOW + minute * 60_000) == []
    assert merging.queued == []
    assert (merging.rows["t1"]["state"], merging.rows["t1"]["awaiting"]) == ("pr", "merge")
    held = f"sw: merge pass holds task t1 {URL}: it is held for the word of {SEAT}"
    assert capsys.readouterr().err.count(held) == 3


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_released_task_is_marked_ready_and_queued_by_the_same_pass(merging: SimpleNamespace) -> None:
    merging.rows["t1"].update(merge_hold="", merge_release=RELEASE)
    merging.pulls[URL] = DRAFT
    actions, changes = drafted_run(merging)
    assert changes == [(URL, False)]
    assert actions == [f"marked {URL} ready for review for task t1", f"queued {URL} for task t1"]
    assert merging.queued == [("queue", URL)]


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_release_marks_its_pull_request_ready_once_and_no_other(merging: SimpleNamespace) -> None:
    merging.rows["t1"].update(merge_hold="", merge_release=RELEASE)
    merging.pulls[URL] = replace(DRAFT, resolved=False)
    assert drafted_run(merging)[1] == [(URL, False)]
    merging.pulls[URL] = replace(DRAFT, resolved=False)
    assert drafted_run(merging)[1] == []
    merging.rows["t1"]["merge_release"] = {**RELEASE, "at": NOW + 1, "url": f"{URL}0"}
    assert drafted_run(merging)[1] == []


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_held_task_whose_stale_red_reads_green_afresh_queues_nothing(merging: SimpleNamespace) -> None:
    merging.rows["t1"]["merge_hold"] = SEAT
    merging.pulls[URL] = DRAFT
    stale = {URL: replace(RED, draft=True)}
    run = ready.Pass(merging.store, "sw", merging.ledger, stale.get, merging.pulls.get, NOW, merging.queue)
    assert ready.merge_pass(run, merging.rows) == []
    assert merging.queued == []


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_task_without_the_field_is_queued_as_before(merging: SimpleNamespace) -> None:
    merging.pulls[URL] = GREEN
    actions, changes = drafted_run(merging)
    assert (actions, changes) == ([f"queued {URL} for task t1"], [])


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_held_pull_request_marked_ready_goes_back_into_draft(merging: SimpleNamespace) -> None:
    merging.rows["t1"]["merge_hold"] = SEAT
    merging.pulls[URL] = GREEN
    assert drafted_run(merging) == ([f"put {URL} of held task t1 back into draft"], [(URL, True)])
    assert drafted_run(merging) == ([], [])
    assert merging.queued == []


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize("state", ["claimed", "pr"])
def test_a_held_pull_request_goes_back_into_draft_before_its_seat_hands_over(
    merging: SimpleNamespace, state: str
) -> None:
    merging.rows["t1"].update(merge_hold=SEAT, state=state, awaiting="")
    merging.pulls[URL] = GREEN
    assert drafted_run(merging)[1] == [(URL, True)]


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_held_pull_request_inside_the_queue_leaves_it(merging: SimpleNamespace) -> None:
    merging.rows["t1"]["merge_hold"] = SEAT
    merging.pulls[URL] = QUEUED
    found = kept(merging)
    ready.save(
        merging.store, "sw", "t1", {**found, "on": {"kind": "merge", "target": URL, "queued": True}, "queued_at": NOW}
    )
    _, changes = drafted_run(merging)
    assert merging.queued == [("dequeue", URL)]
    assert changes == [(URL, True)]
    assert kept(merging)["on"] == {"kind": "checks", "target": URL, "head": HEAD}


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_held_pull_request_with_red_checks_still_reopens(merging: SimpleNamespace) -> None:
    merging.rows["t1"]["merge_hold"] = SEAT
    merging.pulls[URL] = replace(RED, draft=True)
    assert merging.run() == [f"task t1 reopened, {URL} has red checks"]


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_held_pull_request_that_merged_anyway_still_closes_its_task(merging: SimpleNamespace) -> None:
    merging.rows["t1"]["merge_hold"] = SEAT
    merging.pulls[URL] = MERGED
    assert merging.run()[0] == f"task t1 done, {URL} merged"


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_refused_draft_change_is_told_and_the_hold_stands(merging: SimpleNamespace) -> None:
    def refuse(url: str, wanted: bool) -> None:
        raise SwarmError("GitHub said no")

    merging.rows["t1"]["merge_hold"] = SEAT
    merging.pulls[URL] = GREEN
    run = ready.Pass(
        merging.store, "sw", merging.ledger, merging.pulls.get, merging.pulls.get, NOW, merging.queue, draft=refuse
    )
    assert ready.merge_pass(run, merging.rows) == [
        f"could not put {URL} of held task t1 back into draft: GitHub said no"
    ]
    assert merging.queued == []
    merging.rows["t1"].update(merge_hold="", merge_release=RELEASE)
    merging.pulls[URL] = DRAFT
    assert ready.merge_pass(run, merging.rows) == [f"could not mark {URL} ready for review for task t1: GitHub said no"]
    assert merging.queued == []


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_ready_hands_over_a_held_draft(released: tuple[Any, ...]) -> None:
    store, ledger, shell, doc = released
    ledger.rows["t1"]["merge_hold"] = SEAT
    shell.port.draft = True
    assert hand_over(doc) == 0
    assert ledger.rows["t1"]["awaiting"] == "merge"
    assert ready.record(store, "sw", "t1") is not None


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from scripts.swarm.store import RedisStore

    row: dict[str, Any] = {"id": "t1", "state": "pr", "pr_url": URL, "merge_hold": SEAT, "claimed_by": AGENT}
    writes: list[tuple[dict[str, Any], str]] = []

    def update_task(slug: str, task_id: str, fields: dict[str, Any], by: str = "swarm", **_: Any) -> dict[str, Any]:
        writes.append((fields, by))
        row.update(fields)
        return dict(row)

    agents = [
        SimpleNamespace(name=name, lane=lane, seat=seat, task="t1", state="working")
        for name, lane, seat in (
            (AGENT, "eng", "eng-1@sw"),
            (SLAVE, "slave", SEAT),
            (OTHER_SLAVE, "slave", "slave-2@sw"),
            (MASTER, "master", "master@sw"),
        )
    ]
    metadata = RedisStore(StoreDouble())
    store = SimpleNamespace(
        names=SimpleNamespace(swarm_slug=lambda slug: slug, resolve=lambda name: name),
        agents=lambda slug: agents,
        slugs=lambda: ["sw"],
        redis=metadata.redis,
        key=metadata.key,
        config=lambda slug: SimpleNamespace(merge_groups=0, lab_url=""),
    )
    ledger = SimpleNamespace(
        task=lambda slug, task_id: row,
        tasks=lambda slug: [row],
        tasks_targeting=lambda slug, url: [row] if url == URL else [],
        update_task=update_task,
    )
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(cli, "LedgerClient", lambda: ledger)
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    monkeypatch.setattr(merge_queue, "operate", lambda *_, **__: pytest.fail("a held pull request reached GitHub"))
    monkeypatch.setattr(merge_queue, "prioritize", lambda *_, **__: pytest.fail("a held pull request was moved ahead"))
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)

    def typed(name: str, *words: str) -> int:
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
        return cli.main(["sw", "merge", *words])

    return SimpleNamespace(row=row, writes=writes, typed=typed)


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(
    ("name", "action"), [(AGENT, "queue"), (MASTER, "queue"), (SLAVE, "queue"), (MASTER, "priority")]
)
def test_the_queue_commands_refuse_a_held_pull_request_in_one_line(
    swarm: SimpleNamespace, capsys: pytest.CaptureFixture[str], name: str, action: str
) -> None:
    assert swarm.typed(name, action, URL) == 1
    refusal = capsys.readouterr().err
    assert refusal.startswith(f"swarm: {HELD}") and refusal.count("\n") == 1


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize("name", [AGENT, OTHER_SLAVE])
def test_a_wrong_seat_releases_nothing(swarm: SimpleNamespace, capsys: pytest.CaptureFixture[str], name: str) -> None:
    assert swarm.typed(name, "release", URL) == 1
    assert capsys.readouterr().err == f"swarm: only {SEAT}, a master or the operator releases {URL}\n"
    assert swarm.writes == [] and swarm.row["merge_hold"] == SEAT


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(("name", "by"), [(SLAVE, SLAVE), (MASTER, MASTER), ("operator", "operator")])
def test_the_seat_a_master_or_the_operator_releases_and_the_task_keeps_who_and_when(
    swarm: SimpleNamespace, capsys: pytest.CaptureFixture[str], name: str, by: str
) -> None:
    assert swarm.typed(name, "release", URL) == 0
    release = {"seat": SEAT, "by": by, "at": NOW, "url": URL}
    assert swarm.writes == [({"merge_hold": "", "merge_release": release}, "swarm" if by == "operator" else by)]
    assert json.loads(capsys.readouterr().out) == {"released": ["t1"], **release}


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_release_of_a_pull_request_nobody_holds_is_refused(
    swarm: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    swarm.row["merge_hold"] = ""
    assert swarm.typed(SLAVE, "release", URL) == 1
    assert capsys.readouterr().err == f"swarm: no task holds {URL} for the word of a seat\n"


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(
    ("wanted", "mutation"), [(True, "convertPullRequestToDraft"), (False, "markPullRequestReadyForReview")]
)
def test_the_draft_change_asks_github_for_this_pull_request(
    monkeypatch: pytest.MonkeyPatch, wanted: bool, mutation: str
) -> None:
    from scripts.swarm import merge_release

    asked: list[tuple[str, dict[str, str]]] = []

    def graphql(query: str, variables: dict[str, str]) -> dict[str, Any]:
        asked.append((query, variables))
        return {"resource": {"id": "PR_one"}}

    monkeypatch.setattr(merge_queue, "graphql", graphql)
    merge_release.set_draft(URL, wanted)
    assert asked[0][1] == {"url": URL}
    assert mutation in asked[1][0] and asked[1][1] == {"id": "PR_one"}


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_the_registered_check_passes_and_fails_once_the_pass_ignores_the_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import held_merge_needs_word
    from scripts.swarm_ledger import merge_hold

    assert held_merge_needs_word.holds()
    monkeypatch.setattr(merge_hold, "seat", lambda row: "")
    assert not held_merge_needs_word.holds()


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(
    ("now", "allowed"),
    [
        (1798901542000, False),
        (1798901640000, True),
        (1798901880000, True),
        (1798902180000, True),
        (1798902181000, False),
    ],
)
def test_a_release_window_is_checked_at_the_merge_clock(now: int, allowed: bool) -> None:
    from scripts.swarm import merge_release

    row = {
        "merge_hold": "",
        "merge_release": {**RELEASE, "earliest": "2027-01-02T14:54:00Z", "latest": "2027-01-02T15:03:00Z"},
        "pr_url": URL,
    }
    if allowed:
        merge_release.refuse([row], URL, now)
    else:
        with pytest.raises(SwarmError) as caught:
            merge_release.refuse([row], URL, now)
        assert "2027-01-02T14:54:00Z" in str(caught.value)
        assert "2027-01-02T15:03:00Z" in str(caught.value)


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(("now", "allowed"), [(1798901542000, False), (1798901880000, True), (1798902181000, False)])
def test_the_automatic_merge_pass_respects_a_released_window(
    merging: SimpleNamespace, capsys: pytest.CaptureFixture[str], now: int, allowed: bool
) -> None:
    merging.rows["t1"].update(
        merge_hold="", merge_release={**RELEASE, "earliest": "2027-01-02T14:54:00Z", "latest": "2027-01-02T15:03:00Z"}
    )
    merging.pulls[URL] = DRAFT
    drafted_run(merging, now)
    assert bool(merging.queued) is allowed
    if not allowed:
        refusal = capsys.readouterr().err
        assert "2027-01-02T14:54:00Z" in refusal and "2027-01-02T15:03:00Z" in refusal


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_an_expired_release_window_still_reopens_red_checks(merging: SimpleNamespace) -> None:
    merging.rows["t1"].update(
        merge_hold="", merge_release={**RELEASE, "earliest": "2027-01-02T14:54:00Z", "latest": "2027-01-02T15:03:00Z"}
    )
    merging.pulls[URL] = replace(RED, draft=True)
    actions, _ = drafted_run(merging, 1798902181000)
    assert actions == [f"task t1 reopened, {URL} has red checks"]
    assert merging.queued == []


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize("action", ["queue", "priority"])
@pytest.mark.parametrize("now", [1798901542000, 1798902181000])
def test_the_merge_commands_refuse_outside_the_written_window(
    swarm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], action: str, now: int
) -> None:
    assert (
        swarm.typed(SLAVE, "release", URL, "--earliest", "2027-01-02T14:54:00Z", "--latest", "2027-01-02T15:03:00Z")
        == 0
    )
    monkeypatch.setattr(cli, "now_ms", lambda: now)
    assert swarm.typed(MASTER, action, URL) == 1
    refusal = capsys.readouterr().err
    assert "2027-01-02T14:54:00Z" in refusal and "2027-01-02T15:03:00Z" in refusal


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_release_command_keeps_its_utc_window(swarm: SimpleNamespace) -> None:
    assert (
        swarm.typed(SLAVE, "release", URL, "--earliest", "2027-01-02T14:54:00Z", "--latest", "2027-01-02T15:03:00Z")
        == 0
    )
    assert swarm.row["merge_release"]["earliest"] == "2027-01-02T14:54:00Z"
    assert swarm.row["merge_release"]["latest"] == "2027-01-02T15:03:00Z"


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_legacy_releases_and_unrelated_pull_requests_ignore_a_window() -> None:
    from scripts.swarm import merge_release

    merge_release.refuse([{"merge_release": RELEASE, "pr_url": URL}], URL, 0)
    merge_release.refuse(
        [
            {
                "merge_release": {**RELEASE, "earliest": "2027-01-02T14:54:00Z", "latest": "2027-01-02T15:03:00Z"},
                "pr_url": URL,
            }
        ],
        URL + "0",
        0,
    )


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_the_fresh_check_detects_a_guard_ignoring_the_release_window(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import held_merge_needs_word
    from scripts.swarm_ledger import merge_hold

    assert held_merge_needs_word.holds()
    monkeypatch.setattr(merge_hold, "window_refusal", lambda *args: "")
    assert not held_merge_needs_word.holds()
