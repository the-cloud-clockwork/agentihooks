import json
import subprocess
from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import promotion_watch
from scripts.swarm.store import RedisStore
from scripts.swarm_ledger import ledger_comments, ledger_kinds
from tests.swarm import test_promotion_watch

watch: Any = promotion_watch
shared: Any = test_promotion_watch
GREEN, JOBS, PROMOTED, RED = shared.GREEN, shared.JOBS, shared.PROMOTED, shared.RED
SHA, SLUG, Ledger, filed, refresh = shared.SHA, shared.SLUG, shared.Ledger, shared.filed, shared.refresh
FIX, OTHER, OLDER = "1" * 40, "2" * 40, "3" * 40
FAILED_TEST = "tests/swarm/test_a.py::test_the_claim[one two]"
PATCH = "@@ -10,3 +10,4 @@ def test_the_claim(value):\n     a = 1\n+    assert a == value"
DECORATOR = (
    "@@ -1,6 +1,7 @@ import pytest\n @pytest.mark.unit\n @pytest.mark.parametrize(\n     'value',\n"
    "+    ['three'],\n )\n def test_the_claim(value):"
)
NEIGHBOUR_BEFORE = (
    "@@ -1,5 +1,6 @@ def test_before():\n     a = 1\n+    assert a\n \n \n def test_the_claim(value):\n     b = 1"
)
NEIGHBOUR_AFTER = "@@ -9,2 +9,6 @@ def test_the_claim(value):\n     a = 1\n+\n+\n+def test_new():\n+    pass"
NOW = 10_000_000
Files = dict[str, list[dict[str, Any]]]


def changed(name: str, patch: str = PATCH) -> dict[str, Any]:
    return {"filename": name, "patch": patch}


def github(
    commits: list[tuple[str, str]],
    files: Files | None = None,
    calls: list[str] | None = None,
    green: dict[str, Any] = GREEN,
) -> Callable[..., Any]:
    """Answer the reads of a green run: its jobs, the commits on dev newest first, and the files of each commit."""
    changes = files or {}

    def run(argv: list[str], **_kwargs: Any) -> Any:
        url = argv[2]
        if calls is not None:
            calls.append(url)
        body: list[dict[str, Any]]
        if "/jobs" in url:
            body = PROMOTED
        elif "/commits?" in url and "&path=" in url:
            path = url.split("&path=")[1].split("&")[0]
            body = [{"sha": sha} for sha, rows in changes.items() if any(row["filename"] == path for row in rows)]
        elif "/commits?" in url:
            body = [{"sha": sha, "message": message} for sha, message in commits]
        elif "/commits/" in url:
            body = changes.get(url.split("/commits/")[1].split("?")[0], [])
        else:
            body = [green]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


def red_run(argv: list[str], **_kwargs: Any) -> Any:
    body = JOBS if "/jobs" in argv[2] else [RED]
    return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")


def filed_fixer(
    store: RedisStore, job: str = "helm-kind", cause: str = "", **fields: Any
) -> tuple[Any, dict[str, Any]]:
    """The ledger with the one fixer the watch filed for a red run, its failed job renamed to ``job``."""
    ledger: Any = Ledger()
    refresh(store, ledger, red_run)
    added = ledger.added[0][1]
    text = added["description"].replace("in the job helm-kind at", f"in the job {job} at")
    text = text.replace(" Fix it on dev", f" Its cause: {cause}. Fix it on dev") if cause else text
    task = {**added, "id": added["task"], "state": "open", "description": text, **fields}
    ledger.tasks = [task]
    return ledger, task


def green(store: RedisStore, ledger: Any, run: Callable[..., Any], at: int = 2) -> list[str]:
    return refresh(store, ledger, run, NOW * at)


GATE = "SonarQube Quality Gate; Quality Gate has FAILED (ERROR). Detailed information can be found at: http://s/d"
LOST = "Hold every line the base ran; 3 lines the base ran are no longer run by any head test"


@pytest.mark.feature("promotion-fixer-closes-pinned")
@pytest.mark.parametrize(
    ("job", "cause", "why"),
    [
        ("lint", "Hold dead code in hooks and scripts; scripts/a.py:8: unused method", "the check that found it"),
        ("sonar", GATE, "the check that found it"),
        ("sonar hand off", GATE, "the check that found it"),
        ("type-gate-tree", "no runner with the label anton-oss took it in 69 minutes", "no runner took the job"),
    ],
)
def test_a_finding_of_a_standing_check_or_an_untaken_job_closes_without_a_test_and_says_why(
    store: RedisStore, job: str, cause: str, why: str
) -> None:
    ledger, task = filed_fixer(store, job, cause)
    calls: list[str] = []
    green(store, ledger, github([], calls=calls))
    assert task["state"] == "done"
    [(_, _, text, _)] = ledger.comments
    assert why in text and "without a new test" in text
    assert ledger_comments.problems(text, "comment") == []
    assert not [url for url in calls if "/commits" in url]


@pytest.mark.feature("promotion-fixer-closes-pinned")
@pytest.mark.parametrize(
    ("job", "cause"),
    [
        ("coverage-ratchet", LOST),
        ("sonar", "Wait for the coverage merge; Missing coverage for shard 4"),
        ("sonar", f"{GATE}; Missing coverage for shard 4"),
        ("sonar", "SonarQube Quality Gate; The action 'SonarQube Quality Gate' has timed out after 5 minutes"),
        ("sonar", ""),
        ("type-gate", "scripts/a.py has 2 type errors, more than the 0 the base allows"),
        ("lint-actions", "The master persona did not compile"),
        ("shard-check", ""),
    ],
)
def test_lost_coverage_and_every_other_kind_stay_open_without_a_test(store: RedisStore, job: str, cause: str) -> None:
    ledger, task = filed_fixer(store, job, cause)
    green(store, ledger, github([(SHA, "The red one")]))
    assert task["state"] == "open"
    assert "stays open" in ledger.comments[0][2]


@pytest.mark.feature("promotion-fixer-carries-contract")
def test_a_filed_fixer_carries_the_regression_flag(store: RedisStore) -> None:
    ledger: Any = Ledger()
    refresh(store, ledger, red_run)
    assert len(ledger.added) == 2
    for _, fields, _ in ledger.added:
        assert fields["contract"] == {"regression": "yes"}
        assert "names this task and adds or changes a test" in fields["description"]
        ledger_kinds.check(fields)


@pytest.mark.feature("promotion-fixer-closes-pinned")
@pytest.mark.parametrize("state", ["open", "blocked"])
def test_a_green_run_leaves_a_fixer_whose_commit_added_no_test_open_and_names_the_test(
    store: RedisStore, state: str
) -> None:
    ledger, task = filed_fixer(store, state=state)
    commits = [(OTHER, "Other work"), (FIX, f"Repair the chart; task {task['id']}"), (SHA, "The red one")]
    files = {FIX: [changed("scripts/chart.py")], OTHER: [changed("tests/swarm/test_b.py")]}
    actions = green(store, ledger, github(commits, files))
    assert ledger.updates == [] and task["state"] == state
    [(_, commented, text, by)] = ledger.comments
    assert (commented, by) == (task["id"], "swarm")
    assert "stays open" in text and "a test for helm-kind" in text
    assert ledger_comments.problems(text, "comment") == []
    assert filed(store)[task["id"]].startswith("helm-kind")
    assert [alert["state"] for alert in ledger.alerts] == ["done"]
    assert f"left {task['id']} open, no test pins it" in actions
    assert store_seen(store) == "901"


def store_seen(store: Any) -> str:
    return store.redis.get(watch.key(SLUG, "seen"))


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_a_red_run_on_the_cause_of_a_fixer_left_open_files_no_second_one(store: RedisStore) -> None:
    ledger, task = filed_fixer(store)
    green(store, ledger, github([(SHA, "The red one")]))
    again = {**RED, "id": 902, "html_url": "https://github.com/o/r/actions/runs/902"}

    def run(argv: list[str], **_kwargs: Any) -> Any:
        body = JOBS if "/jobs" in argv[2] else [again]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    before = len(ledger.added)
    green(store, ledger, run, 3)
    assert "Promotion red: helm-kind" not in [fields["title"] for _, fields, _ in ledger.added[before:]]


@pytest.mark.feature("promotion-fixer-closes-pinned")
@pytest.mark.parametrize("named", ["task promo-900-0", "refs #77"])
def test_a_green_run_closes_a_fixer_whose_commit_changed_a_test(store: RedisStore, named: str) -> None:
    ledger, task = filed_fixer(store, issue_url="https://github.com/o/r/issues/77")
    commits = [(FIX, f"Repair the chart; {named}"), (SHA, "The red one")]
    actions = green(store, ledger, github(commits, {FIX: [changed("tests/swarm/test_b.py")]}))
    assert task["state"] == "done"
    assert [text for _, _, text, _ in ledger.comments] == [f"{watch.CLEARED} {GREEN['html_url']}"]
    assert actions[0] == "closed promo-900-0, dev gate run 901 passed"
    assert filed(store) == {}


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_a_test_changed_before_the_red_run_pins_nothing(store: RedisStore) -> None:
    ledger, task = filed_fixer(store)
    commits = [(OTHER, "Other work"), (SHA, "The red one"), (OLDER, f"task {task['id']}")]
    green(store, ledger, github(commits, {OLDER: [changed("tests/swarm/test_b.py")]}))
    assert task["state"] == "open"


@pytest.mark.feature("promotion-fixer-closes-pinned")
@pytest.mark.parametrize(
    ("row", "closes"),
    [
        (changed("tests/swarm/test_a.py"), True),
        (changed("tests/swarm/test_a.py", "@@ -1 +1,2 @@ def test_another():\n+    pass"), False),
        (changed("tests/swarm/test_a.py", "@@ -1,2 +1,2 @@\n-def test_the_claim(value):\n+def test_new():"), False),
        (changed("tests/swarm/test_a.py", DECORATOR), True),
        (changed("tests/swarm/test_a.py", NEIGHBOUR_BEFORE), False),
        (changed("tests/swarm/test_a.py", NEIGHBOUR_AFTER), False),
        ({"filename": "tests/swarm/test_a.py"}, False),
        (changed("tests/swarm/test_b.py"), False),
    ],
)
def test_a_commit_of_another_task_pins_a_failed_unit_test_only_by_changing_that_test(
    store: RedisStore, row: dict[str, Any], closes: bool
) -> None:
    ledger, task = filed_fixer(store, f"unit test {FAILED_TEST}")
    green(store, ledger, github([(OTHER, "Other work"), (SHA, "The red one")], {OTHER: [row]}))
    assert (task["state"] == "done") is closes
    if not closes:
        [(_, _, text, _)] = ledger.comments
        assert "https://github.com/o/r/blob/dev/tests/swarm/test_a.py#test_the_claim" in text
        assert ledger_comments.problems(text, "comment") == []


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_a_fixer_filed_before_the_contract_closes_without_a_test_and_reads_no_commit(store: RedisStore) -> None:
    ledger, task = filed_fixer(store, contract={})
    calls: list[str] = []
    green(store, ledger, github([], calls=calls))
    assert task["state"] == "done"
    assert not [url for url in calls if "/commits" in url]


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_a_failed_read_closes_no_fixer_and_the_run_is_judged_again_at_most_three_passes(
    store: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, task = filed_fixer(store)
    announced: list[int] = []

    def announce(_mail: Any, _config: Any, run_id: int, _url: str) -> list[str]:
        announced.append(run_id)
        return []

    monkeypatch.setattr(watch.release_wait, "announce", announce)
    answer = github([(FIX, f"task {task['id']}"), (SHA, "The red one")], {FIX: [changed("tests/swarm/test_b.py")]})

    def broken(argv: list[str], **kwargs: Any) -> Any:
        if "/commits" in argv[2]:
            raise subprocess.CalledProcessError(1, argv, stderr="gh: rate limited")
        return answer(argv, **kwargs)

    for at in (2, 3):
        green(store, ledger, broken, at)
        assert (task["state"], ledger.comments, store_seen(store)) == ("open", [], "900")
        assert list(filed(store)) == [task["id"]]
        assert announced == [901] * (at - 1)
    assert "gh: rate limited" in capsys.readouterr().err
    green(store, ledger, broken, 4)
    assert (task["state"], store_seen(store)) == ("open", "901")


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_a_run_read_after_a_failed_pass_closes_its_pinned_fixer(store: RedisStore) -> None:
    ledger, task = filed_fixer(store)
    answer = github([(FIX, f"task {task['id']}"), (SHA, "The red one")], {FIX: [changed("tests/swarm/test_b.py")]})

    def broken(argv: list[str], **kwargs: Any) -> Any:
        if "/commits" in argv[2]:
            raise subprocess.TimeoutExpired(argv, 60)
        return answer(argv, **kwargs)

    green(store, ledger, broken)
    green(store, ledger, answer, 3)
    assert (task["state"], store_seen(store)) == ("done", "901")


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_the_commits_are_read_once_for_all_fixers_and_no_further_than_the_bound(store: RedisStore) -> None:
    ledger, task = filed_fixer(store)
    ledger.tasks.append({**task, "id": "promo-900-1"})
    calls: list[str] = []
    page = [(f"{n:040x}", "Other work") for n in range(100)]
    green(store, ledger, github(page, calls=calls))
    assert len([url for url in calls if "/commits?" in url]) == 10


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_two_failed_tests_of_one_file_read_its_commits_once(store: RedisStore) -> None:
    ledger, task = filed_fixer(store, f"unit test {FAILED_TEST}")
    ledger.tasks.append({**task, "id": "promo-900-1"})
    calls: list[str] = []
    green(store, ledger, github([(OTHER, "Other work"), (SHA, "The red one")], calls=calls))
    assert len([url for url in calls if "&path=" in url]) == 1


@pytest.mark.feature("promotion-fixer-closes-pinned")
def test_a_red_run_then_green_runs_close_the_fixer_only_once_a_test_landed(store: RedisStore) -> None:
    ledger, task = filed_fixer(store)
    fix = (FIX, f"Repair the chart; task {task['id']}")
    green(store, ledger, github([fix, (SHA, "The red one")], {FIX: [changed("scripts/chart.py")]}))
    assert task["state"] == "open"
    commits = [(OTHER, f"Pin the chart; task {task['id']}"), fix, (SHA, "The red one")]
    files = {FIX: [changed("scripts/chart.py")], OTHER: [changed("tests/swarm/test_b.py")]}
    green(store, ledger, github(commits, files, green={**GREEN, "id": 903}), 3)
    assert task["state"] == "done"
    assert filed(store) == {}
