import json
import os
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
import yaml

from scripts import ci_jobs
from scripts.inbox.store import InboxStore
from scripts.swarm import fixer_pin, promotion_owner, promotion_watch, release_wait
from scripts.swarm.ledger_client import LedgerClient, LedgerRefused
from scripts.swarm.ledger_events import Mail
from scripts.swarm.store import PREFIX, RedisStore, SwarmConfig
from scripts.tick.steps import budgets

RUNS = (
    "repos/{owner}/{repo}/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&status=failure&per_page=20"
)
GREEN_RUNS = (
    "repos/{owner}/{repo}/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&status=success&per_page=20"
)
NEWER_RUNS = "repos/{owner}/{repo}/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"
JOBS_JQ = ".jobs[] | {id, name, conclusion, check_run_url, steps} | @json"
SHA = "c0ffee" + "0" * 34
RED = {"id": 900, "conclusion": "failure", "head_sha": SHA, "html_url": "https://github.com/o/r/actions/runs/900"}
GREEN = {
    "id": 901,
    "conclusion": "success",
    "head_sha": "f" * 40,
    "html_url": "https://github.com/o/r/actions/runs/901",
}
JOBS = [
    {"name": "lint", "conclusion": "success"},
    {"name": "unit (3.11, 1)", "conclusion": "failure"},
    {"name": "helm-kind", "conclusion": "timed_out"},
    {"name": "coverage-ratchet", "conclusion": "cancelled"},
    {"name": "Gate — Required", "conclusion": "failure"},
]
NOT_DUPLICATE = (
    "The promotion watch files one task per failed dev job and run, and holds a job's cause while its task is open."
)
NOW = 10_000_000
MAX_ALERT = 2000
SLUG = "sw"


class Ledger:
    def __init__(self, tasks=(), alerts=()):
        self.tasks, self.alerts = [dict(t) for t in tasks], [dict(a) for a in alerts]
        self.added, self.updates, self.comments, self.raised, self.closed = [], [], [], [], []
        self.writes = 0

    def doc(self):
        return {"tasks": self.tasks, "alerts": self.alerts}

    def add_task(self, slug, fields, by):
        self.added.append((slug, fields, by))
        self.tasks.append({"id": fields["task"], "title": fields["title"], "state": "open"})

    def update_task(self, slug, task_id, fields, by=None, if_state=()):
        self.writes += 1
        self.updates.append((slug, task_id, fields, by, if_state))
        task = next(t for t in self.tasks if t["id"] == task_id)
        if task["state"] in if_state:
            task.update(fields)
        return dict(task)

    def comment(self, slug, task_id, text, by):
        self.writes += 1
        self.comments.append((slug, task_id, text, by))

    def finish_tasks(
        self, slug: str, texts: dict[str, str], fields: dict[str, Any], by: str, if_state: tuple[str, ...]
    ) -> set[str]:
        writes = self.writes
        rows = {task_id: self.update_task(slug, task_id, dict(fields), by, if_state) for task_id in texts}
        done = {task_id for task_id, row in rows.items() if row["state"] == "done"}
        self.writes = writes + 1
        self.comment_tasks(slug, {task_id: text for task_id, text in texts.items() if task_id in done}, by)
        return done

    def comment_tasks(self, slug: str, texts: dict[str, str], by: str) -> None:
        writes = self.writes
        for task_id, text in texts.items():
            self.comment(slug, task_id, text, by)
        self.writes = writes + bool(texts)

    def raise_alert(self, slug, source, text):
        assert len(text) <= MAX_ALERT
        if any(a["source"] == source and a["state"] != "done" for a in self.alerts):
            return
        self.raised.append((slug, source, text))
        self.alerts.append({"id": f"al-{len(self.alerts)}", "source": source, "text": text, "state": "open"})

    def close_alert(self, slug, alert_id, outcome):
        self.closed.append((slug, alert_id, outcome))
        next(a for a in self.alerts if a["id"] == alert_id)["state"] = "done"


PROMOTED = [{"name": "promote", "conclusion": "success"}]
RELEASE_IDS = 1_000_000


def release_rows(runs: list[dict[str, Any]], conclusion: str | None, status: str = "completed") -> list[dict[str, Any]]:
    """The release runs GitHub lists for the gate runs, each named after its gate."""
    return [
        {
            "id": RELEASE_IDS + row["id"],
            "status": status,
            "conclusion": conclusion,
            "html_url": f"https://github.com/o/r/actions/runs/{RELEASE_IDS + row['id']}",
            "head_sha": "c" * 40,
            "display_title": f"Release of {'c' * 40} from gate {row['id']}",
        }
        for row in runs
    ]


def gh(runs, jobs=PROMOTED, calls=None):
    """GitHub over gate runs and their jobs; a job named promote is the job of the release run of each gate."""
    released = [job for job in jobs if job["name"] == "promote" and job["conclusion"] != "skipped"]
    releases = release_rows(runs, released[0]["conclusion"]) if released else []

    def run(argv, **kwargs):
        if calls is not None:
            calls.append((argv, kwargs))
        body = runs
        if "/promote.yml/" in argv[2]:
            body = releases
        elif "/jobs" in argv[2]:
            number = int(argv[2].split("/runs/")[1].split("/")[0])
            body = released if number >= RELEASE_IDS else [job for job in jobs if job not in released]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


def named() -> dict[str, str]:
    """The environment that points a gh read at the repository by its name."""
    return {**os.environ, "GH_REPO": "o/r"}


def refresh(store, ledger, run, now=NOW):
    config = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    with patch.object(release_wait, "lookup", return_value=([], "")):
        return promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), now, run)


def filed(store):
    return store.redis.hgetall(promotion_watch.key(SLUG, "jobs"))


GATE_FAILED = "Quality Gate has FAILED (ERROR)."


def sonar_run(message, extra_jobs=(), extra_steps=()):
    sonar = {
        "name": "sonar",
        "conclusion": "failure",
        "check_run_url": "https://api.github.com/repos/o/r/check-runs/123",
        "steps": [
            {"name": "SonarQube Scan", "conclusion": "success"},
            {"name": "SonarQube Quality Gate", "conclusion": "failure"},
            *extra_steps,
        ],
    }
    found = [sonar, {"name": "Gate — Required", "conclusion": "failure"}, *extra_jobs]

    def run(argv, **kwargs):
        assert kwargs["env"] == named() and "cwd" not in kwargs
        if "/annotations" in argv[2]:
            assert argv == [
                "gh",
                "api",
                "https://api.github.com/repos/o/r/check-runs/123/annotations?per_page=100",
                "--paginate",
                "--jq",
                ".[] | {annotation_level, message} | @json",
                "--include",
            ]
            body = [
                {"annotation_level": "warning", "message": "Node.js 20 actions are deprecated."},
                {"annotation_level": "failure", "message": "Process completed with exit code 1."},
                {"annotation_level": "failure", "message": message},
            ]
        elif "/jobs" in argv[2]:
            assert argv == [
                "gh",
                "api",
                "repos/{owner}/{repo}/actions/runs/900/jobs?per_page=50",
                "--paginate",
                "--jq",
                JOBS_JQ,
                "--include",
            ]
            body = found
        else:
            body = [RED]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


def test_every_step_the_watch_names_is_a_step_of_the_tests_workflow() -> None:
    workflow = yaml.safe_load((Path(__file__).parents[2] / ".github/workflows/test.yml").read_text())
    listed = {step.get("name") for job in workflow["jobs"].values() for step in job.get("steps") or []}
    named = {name: step for name, step in vars(promotion_watch).items() if name.endswith("_STEP")}
    assert named.pop("SETUP_STEP") == "Set up job"
    assert {"TEST_STEP", "QUALITY_GATE_STEP"} <= set(named)
    assert {name: step for name, step in named.items() if step not in listed} == {}


@pytest.mark.parametrize(
    "message",
    ["fatal: unable to access origin", "", GATE_FAILED, "Process completed with exit code 1."],
)
def test_a_real_sonar_failure_still_files_a_fixer(store: RedisStore, message: str) -> None:
    ledger = Ledger()
    actions = refresh(store, ledger, sonar_run(message))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: sonar"]
    assert len(ledger.raised) == 1
    assert actions[-2:] == [
        "raised the promotion alert for dev gate run 900",
        "told the master about the new promotion causes of dev gate run 900",
    ]
    assert filed(store)["promo-900-0"].startswith("sonar: SonarQube Quality Gate")


def test_a_failed_sonar_job_files_its_fixer_beside_another_failed_job(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, sonar_run(GATE_FAILED, [{"name": "coverage-ratchet", "conclusion": "failure"}]))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        "Promotion red: coverage-ratchet",
        "Promotion red: sonar",
    ]
    assert len(ledger.raised) == 1


def test_a_sonar_job_with_two_failed_steps_files_one_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(
        store,
        ledger,
        sonar_run(
            GATE_FAILED,
            extra_steps=[
                {"name": "Post checkout", "conclusion": "failure"},
            ],
        ),
    )
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: sonar"]
    assert len(ledger.raised) == 1


def test_keys_sit_under_the_swarm_prefix():
    assert promotion_watch.key(SLUG, "seen") == f"{PREFIX}:sw:promotion:seen"


def test_failed_jobs_names_failed_and_timed_out_jobs_and_leaves_out_the_gate_when_another_job_failed():
    assert promotion_watch.failed_jobs(JOBS) == ["helm-kind", "unit (3.11, 1)"]


def test_failed_jobs_keeps_the_gate_when_it_failed_alone():
    jobs = [{"name": "lint", "conclusion": "success"}, {"name": "Gate — Required", "conclusion": "failure"}]
    assert promotion_watch.failed_jobs(jobs) == ["Gate — Required"]


def test_jobs_reads_every_job_of_the_run():
    calls = []
    assert promotion_watch.jobs("/repo", 900, gh([], JOBS, calls)) == JOBS
    assert calls == [
        (
            [
                "gh",
                "api",
                "repos/{owner}/{repo}/actions/runs/900/jobs?per_page=50",
                "--paginate",
                "--jq",
                JOBS_JQ,
                "--include",
            ],
            {"cwd": "/repo", "capture_output": True, "text": True, "check": True, "timeout": 60},
        )
    ]


def test_title_names_the_job_without_dashes():
    assert promotion_watch.title("helm-kind") == "Promotion red: helm-kind"
    assert promotion_watch.title("Gate — Required") == "Promotion red: Gate Required"
    assert promotion_watch.title("ledger-load / load") == "Promotion red: ledger-load load"
    assert promotion_watch.title("queue_retry") == "Promotion red: queue retry"


def test_a_job_name_the_ledger_would_refuse_gets_a_plain_title():
    assert promotion_watch.title("check docs.md") == "Promotion red: a dev job"


def test_the_watch_reads_the_newest_finished_dev_push_run(store):
    calls = []
    refresh(store, Ledger(), gh([GREEN], calls=calls))
    assert calls[0][0] == ["gh", "api", RUNS, "--jq", promotion_watch.dev_red.JQ]


def test_the_watch_of_a_registered_swarm_uses_the_pass_document_without_a_ledger_read(store):
    class Unread(Ledger):
        def state(self, slug):
            pytest.fail("the promotion refresh read the ledger again")

    store.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
    ledger = Unread()
    refresh(store, ledger, gh([RED], JOBS))
    assert [fields["task"] for _, fields, _ in ledger.added]


def test_a_red_run_files_one_urgent_ci_task_per_failed_job_with_run_and_sha(store):
    calls, ledger = [], Ledger()
    actions = refresh(store, ledger, gh([RED], JOBS, calls))
    kwargs = {"env": named(), "capture_output": True, "text": True, "check": True, "timeout": 60}
    assert calls == [
        (["gh", "api", RUNS, "--jq", promotion_watch.dev_red.JQ], kwargs),
        (["gh", "api", GREEN_RUNS, "--jq", promotion_watch.dev_red.JQ], kwargs),
        (
            [
                "gh",
                "api",
                "repos/{owner}/{repo}/actions/runs/900/jobs?per_page=50",
                "--paginate",
                "--jq",
                JOBS_JQ,
                "--include",
            ],
            kwargs,
        ),
        (["gh", "api", NEWER_RUNS, "--jq", promotion_watch.NEWER_JQ], kwargs),
    ]
    assert {(slug, by) for slug, _, by in ledger.added} == {(SLUG, "swarm")}
    assert [fields for _, fields, _ in ledger.added] == [
        {
            "task": "promo-900-0",
            "title": "Promotion red: helm-kind",
            "lane": "ci",
            "kind": "ci",
            "rank": "urgent",
            "description": (
                f"The dev gate run 900 of Tests failed in the job helm-kind at commit {SHA}: "
                "https://github.com/o/r/actions/runs/900. Fix it on dev in a commit that names this task "
                "and adds or changes a test for it; the swarm closes this task when a later dev gate run passes."
            ),
            "not_duplicate": NOT_DUPLICATE,
            "contract": {"regression": "yes"},
        },
        {
            "task": "promo-900-1",
            "title": "Promotion red: unit (3.11, 1)",
            "lane": "ci",
            "kind": "ci",
            "rank": "urgent",
            "description": (
                f"The dev gate run 900 of Tests failed in the job unit (3.11, 1) at commit {SHA}: "
                "https://github.com/o/r/actions/runs/900. Fix it on dev in a commit that names this task "
                "and adds or changes a test for it; the swarm closes this task when a later dev gate run passes."
            ),
            "not_duplicate": NOT_DUPLICATE,
            "contract": {"regression": "yes"},
        },
    ]
    assert {by for _, _, by in ledger.added} == {"swarm"}
    assert ledger.raised == [
        (
            SLUG,
            "promotion",
            f"Dev promotion is red: gate run 900 at commit {SHA} failed in helm-kind, unit (3.11, 1). "
            "https://github.com/o/r/actions/runs/900",
        )
    ]
    assert actions == [
        "filed promo-900-0 for the failed dev job helm-kind",
        "filed promo-900-1 for the failed dev job unit (3.11, 1)",
        "raised the promotion alert for dev gate run 900",
        "told the master about the new promotion causes of dev gate run 900",
    ]
    assert filed(store) == {"promo-900-0": "helm-kind: ", "promo-900-1": "unit (3.11, 1): "}
    assert master_items(store) == [
        "Dev gate run 900 of Tests failed on new causes, so the swarm filed promo-900-0, promo-900-1 in the ci lane "
        "and raised a promotion alert: https://github.com/o/r/actions/runs/900"
    ]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "900"


NEWER = {"id": 902, "head_sha": "a" * 40}


def history(newer, jobs_by_run, compare="ahead", calls=None):
    def run(argv, **kwargs):
        endpoint = argv[2]
        if calls is not None:
            calls.append((argv, kwargs))
        if "/compare/" in endpoint:
            body = [{"status": compare if isinstance(compare, str) else compare[endpoint.rsplit("...", 1)[1]]}]
        elif "/jobs" in endpoint:
            body = jobs_by_run[int(endpoint.split("/runs/")[1].split("/")[0])]
        elif endpoint == NEWER_RUNS:
            body = newer
        else:
            body = [RED]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


PASSED = [{"name": "helm-kind", "conclusion": "success"}, {"name": "unit (3.11, 1)", "conclusion": "success"}]


@pytest.mark.parametrize("newer", [[NEWER, RED], [RED, NEWER]])
def test_an_older_red_run_files_nothing_for_checks_a_newer_run_containing_its_head_already_passed(store, newer):
    calls, ledger = [], Ledger()
    actions = refresh(store, ledger, history(newer, {900: JOBS, 902: PASSED}, calls=calls))
    kwargs = {"env": named(), "capture_output": True, "text": True, "check": True, "timeout": 60}
    compare = f"repos/{{owner}}/{{repo}}/compare/{SHA}...{NEWER['head_sha']}"
    assert (["gh", "api", compare, "--jq", "{status} | @json"], kwargs) in calls
    jobs = "repos/{owner}/{repo}/actions/runs/902/jobs?per_page=50"
    assert (["gh", "api", jobs, "--paginate", "--jq", JOBS_JQ, "--include"], kwargs) in calls
    assert ledger.added == []
    assert ledger.raised == []
    assert master_items(store) == []
    assert actions == ["dev gate run 900 failed only on checks a newer dev gate run already passed"]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "900"


OTHER = {"id": 903, "head_sha": "b" * 40}


def test_a_newer_run_off_the_red_head_does_not_stop_the_scan_of_older_ones(store):
    ledger = Ledger()
    compare = {OTHER["head_sha"]: "diverged", NEWER["head_sha"]: "ahead"}
    refresh(store, ledger, history([OTHER, NEWER], {900: JOBS, 902: PASSED, 903: PASSED}, compare))
    assert ledger.added == []
    assert ledger.raised == []


def test_checks_passed_across_several_newer_runs_add_up(store):
    ledger = Ledger()
    runs = {900: JOBS, 902: [PASSED[1]], 903: [PASSED[0]]}
    refresh(store, ledger, history([OTHER, NEWER], runs))
    assert ledger.added == []
    assert ledger.raised == []


def test_older_newer_runs_are_not_read_once_every_failed_check_passed(store):
    calls = []
    refresh(store, Ledger(), history([OTHER, NEWER], {900: JOBS, 902: PASSED, 903: PASSED}, calls=calls))
    assert not any("/runs/902/" in argv[2] for argv, _ in calls)


@pytest.mark.feature("gate-readers-know-reservation")
def test_skipped_first_attempts_neither_hide_a_newer_gate_nor_are_read(store: RedisStore) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    ledger: Any = Ledger()
    held = [{"id": 1000 + number, "conclusion": "skipped", "head_sha": f"{number:040x}"} for number in range(90, 0, -1)]
    refresh(store, ledger, history([*held, NEWER], {900: JOBS, 902: PASSED}, calls=calls))
    assert ledger.added == [] and ledger.raised == []
    assert len([argv for argv, _ in calls if "/compare/" in argv[2]]) == 1
    assert [argv[2].split("/runs/")[1].split("/")[0] for argv, _ in calls if "/jobs" in argv[2]] == ["900", "902"]


def test_a_run_with_nothing_to_hold_reads_no_newer_runs(store: RedisStore) -> None:
    calls, inner = [], gh([RED], [{"name": "lint", "conclusion": "cancelled"}])

    def run(argv, **kwargs):
        calls.append(argv[argv.index("--jq") + 1])
        return inner(argv, **kwargs)

    refresh(store, Ledger(), run)
    assert calls and promotion_watch.NEWER_JQ not in calls


def test_an_older_red_run_still_files_the_checks_no_newer_run_passed(store):
    ledger = Ledger()
    newer_jobs = [{"name": "helm-kind", "conclusion": "success"}, {"name": "unit (3.11, 1)", "conclusion": "failure"}]
    refresh(store, ledger, history([NEWER], {900: JOBS, 902: newer_jobs}))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: unit (3.11, 1)"]
    assert len(ledger.raised) == 1


def test_a_red_run_on_the_newest_head_still_files_every_failed_check(store):
    ledger = Ledger()
    refresh(store, ledger, history([RED], {900: JOBS}))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        "Promotion red: helm-kind",
        "Promotion red: unit (3.11, 1)",
    ]
    assert len(ledger.raised) == 1


@pytest.mark.parametrize("status", ["behind", "diverged"])
def test_a_newer_run_whose_head_does_not_contain_the_red_head_does_not_hold_its_checks(store, status):
    ledger = Ledger()
    refresh(store, ledger, history([NEWER], {900: JOBS, 902: PASSED}, compare=status))
    assert len(ledger.added) == 2
    assert len(ledger.raised) == 1


def test_a_failed_compare_read_still_files_every_failed_check(store):
    ledger, read = Ledger(), history([NEWER], {900: JOBS, 902: PASSED})

    def run(argv, **kwargs):
        if "/compare/" in argv[2]:
            raise subprocess.CalledProcessError(1, argv)
        return read(argv, **kwargs)

    refresh(store, ledger, run)
    assert len(ledger.added) == 2
    assert len(ledger.raised) == 1


def test_a_newer_run_on_the_same_head_holds_the_checks_it_passed_without_a_compare(store):
    calls, ledger = [], Ledger()
    refresh(store, ledger, history([{"id": 902, "head_sha": SHA}], {900: JOBS, 902: PASSED}, calls=calls))
    assert ledger.added == []
    assert ledger.raised == []
    assert not any("/compare/" in argv[2] for argv, _ in calls)


def test_a_job_with_an_open_promotion_task_is_not_filed_again_and_done_ones_are_forgotten(store):
    store.redis.hset(
        promotion_watch.key(SLUG, "jobs"),
        mapping={"promo-800-0": "helm-kind", "promo-700-0": "unit (3.11, 1)", "promo-600-0": "lint"},
    )
    tasks = [
        {"id": "promo-800-0", "title": "Promotion red: helm-kind", "state": "claimed"},
        {"id": "promo-700-0", "title": "Promotion red: unit (3.11, 1)", "state": "done"},
    ]
    alert = {"id": "al-3", "source": "promotion", "text": "older", "state": "claimed"}
    ledger = Ledger(tasks, [alert])
    actions = refresh(store, ledger, gh([RED], JOBS))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-1"]
    assert len(ledger.raised) == 1
    assert actions == [
        "filed promo-900-1 for the failed dev job unit (3.11, 1)",
        "raised the promotion alert for dev gate run 900",
        "told the master about the new promotion causes of dev gate run 900",
    ]
    assert filed(store) == {"promo-800-0": "helm-kind", "promo-900-1": "unit (3.11, 1): "}


def test_jobs_that_share_a_title_each_get_a_task(store):
    jobs = [{"name": "queue_retry", "conclusion": "failure"}, {"name": "queue retry", "conclusion": "failure"}]
    ledger = Ledger()
    refresh(store, ledger, gh([RED], jobs))
    assert [(fields["task"], fields["title"]) for _, fields, _ in ledger.added] == [
        ("promo-900-0", "Promotion red: queue retry"),
        ("promo-900-1", "Promotion red: queue retry"),
    ]


def test_a_red_run_with_no_failed_job_raises_the_alert_alone(store):
    ledger = Ledger()
    actions = refresh(store, ledger, gh([RED], [{"name": "lint", "conclusion": "cancelled"}]))
    assert ledger.added == []
    assert ledger.raised == [
        (
            SLUG,
            "promotion",
            f"Dev promotion is red: gate run 900 at commit {SHA} failed. https://github.com/o/r/actions/runs/900",
        )
    ]
    assert actions == ["raised the promotion alert for dev gate run 900"]


def test_a_run_retried_after_a_partial_write_files_only_the_jobs_it_missed(store):
    ledger = Ledger([{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "done"}])
    actions = refresh(store, ledger, gh([RED], JOBS))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-1"]
    assert actions == [
        "filed promo-900-1 for the failed dev job unit (3.11, 1)",
        "raised the promotion alert for dev gate run 900",
        "told the master about the new promotion causes of dev gate run 900",
    ]


def test_a_run_already_handled_is_not_read_for_jobs_again(store):
    store.redis.set(promotion_watch.key(SLUG, "seen"), 900)
    calls, ledger = [], Ledger()
    assert refresh(store, ledger, gh([RED], JOBS, calls)) == []
    assert [argv for argv, _ in calls if "/jobs" in argv[2]] == [] and ledger.added == [] and ledger.raised == []


def test_a_run_read_again_after_the_master_closed_its_alert_raises_no_fresh_alert(store):
    ledger = Ledger()
    refresh(store, ledger, gh([RED], JOBS))
    ledger.close_alert(SLUG, ledger.alerts[0]["id"], "judged")
    store.redis.delete(promotion_watch.key(SLUG, "seen"))
    store.redis.hdel(promotion_watch.promotion_owner.key("/repo"), "seen")
    assert refresh(store, ledger, gh([RED], JOBS), NOW * 2) == []
    assert len(ledger.raised) == 1


def test_a_closed_alert_for_another_run_does_not_hold_a_run_whose_number_extends_it(store):
    alert = {"id": "al-0", "source": "promotion", "state": "done", "text": "Dev promotion is red: gate run 9000 at x"}
    ledger = Ledger(alerts=[alert])
    refresh(store, ledger, gh([RED], [{"name": "lint", "conclusion": "cancelled"}]))
    assert len(ledger.raised) == 1


def test_a_job_newly_failing_on_a_run_whose_alert_was_closed_raises_an_alert_naming_it(store):
    alert = {
        "id": "al-0",
        "source": "promotion",
        "state": "done",
        "text": f"Dev promotion is red: gate run 900 at commit {SHA} failed in helm-kind. url",
    }
    ledger = Ledger([{"id": "promo-800-0", "title": "Promotion red: helm-kind", "state": "open"}], [alert])
    store.redis.hset(promotion_watch.key(SLUG, "jobs"), "promo-800-0", "helm-kind")
    refresh(store, ledger, gh([RED], JOBS))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-1"]
    assert len(ledger.raised) == 1 and "unit (3.11, 1)" in ledger.raised[0][2]


def test_a_closed_alert_naming_only_the_new_job_still_holds_the_run_beside_a_held_job(store):
    alert = {
        "id": "al-0",
        "source": "promotion",
        "state": "done",
        "text": f"Dev promotion is red: gate run 900 at commit {SHA} failed in unit (3.11, 1). url",
    }
    tasks = [
        {"id": "promo-800-0", "title": "Promotion red: helm-kind", "state": "open"},
        {"id": "promo-900-1", "title": "Promotion red: unit", "state": "open"},
    ]
    ledger = Ledger(tasks, [alert])
    store.redis.hset(promotion_watch.key(SLUG, "jobs"), mapping={"promo-800-0": "helm-kind", "promo-900-1": "unit"})
    assert refresh(store, ledger, gh([RED], JOBS)) == []
    assert ledger.raised == []


def test_an_alert_from_another_source_naming_the_run_does_not_hold_it(store):
    alert = {"id": "al-0", "source": "release", "state": "done", "text": "Release: push run 900 at x"}
    ledger = Ledger(alerts=[alert])
    refresh(store, ledger, gh([RED], [{"name": "lint", "conclusion": "cancelled"}]))
    assert len(ledger.raised) == 1


def test_a_former_owner_closed_alert_for_the_run_holds_it_too(store, monkeypatch):
    text = f"Dev promotion is red: gate run 900 at commit {SHA} failed. url"
    former = Ledger(alerts=[{"id": "al-0", "source": "promotion", "text": text, "state": "done"}])
    ledger = Ledger()
    ledger.state = lambda slug: former.doc()
    monkeypatch.setattr(promotion_watch.promotion_owner, "history", lambda repo, redis: {SLUG, "former"})
    refresh(store, ledger, gh([RED], [{"name": "lint", "conclusion": "cancelled"}]))
    assert ledger.raised == []


@pytest.mark.parametrize("slug", ["proof-323133-cxc9-1", "proof-ed3ec8-t12-3"])
def test_a_proof_swarm_never_reads_promotion_runs_or_files_fixers(store, slug):
    calls, ledger = [], Ledger()
    config = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    actions = promotion_watch.refresh(slug, config, store, ledger, ledger.doc(), NOW, gh([RED], JOBS, calls))
    assert (actions, calls, ledger.added, ledger.raised) == ([], [], [], [])
    assert store.redis.keys("*") == []


def test_a_slug_that_only_resembles_a_proof_swarm_still_files_fixers(store):
    calls, ledger = [], Ledger()
    config = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    promotion_watch.refresh("proof-323133-cxc9", config, store, ledger, ledger.doc(), NOW, gh([RED], JOBS, calls))
    assert calls and ledger.added


def test_the_watch_reads_at_most_once_per_refresh_window(store):
    calls = []
    refresh(store, Ledger(), gh([GREEN], calls=calls))
    refresh(store, Ledger(), gh([GREEN], calls=calls), NOW + promotion_watch.REFRESH_MS - 1)
    assert len([argv for argv, _ in calls if argv[2] == RUNS]) == 1
    refresh(store, Ledger(), gh([GREEN], calls=calls), NOW + promotion_watch.REFRESH_MS)
    assert len([argv for argv, _ in calls if argv[2] == RUNS]) == 2


def test_a_green_run_closes_open_and_blocked_promotion_tasks_and_the_alert(store):
    tasks = [
        {"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"},
        {"id": "promo-900-1", "title": "Promotion red: unit (3.11, 1)", "state": "blocked"},
        {"id": "promo-800-0", "title": "Promotion red: lint", "state": "claimed"},
        {"id": "promo-700-0", "title": "Promotion red: lint", "state": "done"},
        {"id": "t9", "title": "Other work", "state": "open"},
    ]
    alerts = [
        {"id": "al-1", "source": "promotion", "text": "red", "state": "open"},
        {"id": "al-2", "source": "size", "text": "big", "state": "open"},
        {"id": "al-0", "source": "promotion", "text": "older", "state": "done"},
    ]
    store.redis.set(promotion_watch.key(SLUG, "seen"), 900)
    ledger = Ledger(tasks, alerts)
    actions = refresh(store, ledger, gh([GREEN]))
    assert ledger.updates == [
        (SLUG, "promo-900-0", {"state": "done", "awaiting": ""}, "swarm", ("open", "blocked")),
        (SLUG, "promo-900-1", {"state": "done", "awaiting": ""}, "swarm", ("open", "blocked")),
    ]
    cleared = f"A later dev gate run of Tests passed, so the swarm closed this promotion task. {GREEN['html_url']}"
    assert ledger.comments == [(SLUG, "promo-900-0", cleared, "swarm"), (SLUG, "promo-900-1", cleared, "swarm")]
    assert ledger.closed == [(SLUG, "al-1", "Dev gate run 901 of Tests passed.")]
    assert ledger.added == [] and ledger.raised == []
    assert actions == [
        "closed promo-900-0, dev gate run 901 passed",
        "closed promo-900-1, dev gate run 901 passed",
        "cleared the promotion alert, dev gate run 901 passed",
    ]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "901"


@pytest.mark.feature("mutation-beside-release")
@pytest.mark.parametrize(("other", "closes"), [("success", True), ("cancelled", False)])
def test_a_run_red_by_mutation_alone_files_nothing_and_closes_what_a_green_one_closes(
    store: Any, other: str, closes: bool
) -> None:
    ledger = Ledger([{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"}])
    jobs = [
        {"name": "mutation-shard (3)", "conclusion": "failure"},
        {"name": "mutation", "conclusion": "cancelled"},
        {"name": "lint", "conclusion": other},
        *PROMOTED,
    ]
    refresh(store, ledger, gh([{**GREEN, "conclusion": "failure"}], jobs))
    assert ledger.added == []
    assert (ledger.tasks[0]["state"] == "done") is closes


@pytest.mark.feature("mutation-beside-release")
@pytest.mark.parametrize(("other", "closes"), [("success", True), ("failure", False)])
def test_a_run_that_promoted_with_its_gate_summary_red_by_mutation_alone_closes_older_fixers(
    store: Any, other: str, closes: bool
) -> None:
    ledger = Ledger([{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"}])
    jobs = [
        {"name": "mutation-stats (2)", "conclusion": "failure"},
        {"name": "Gate — Required", "conclusion": "failure"},
        {"name": "lint", "conclusion": other},
        *PROMOTED,
    ]
    refresh(store, ledger, gh([{**GREEN, "conclusion": "failure"}], jobs))
    assert [fields["title"] for _, fields, _ in ledger.added] == ([] if closes else ["Promotion red: lint"])
    assert (ledger.tasks[0]["state"] == "done") is closes
    assert bool(ledger.raised) is not closes


@pytest.mark.feature("mutation-beside-release")
def test_a_mutation_job_no_runner_took_never_counts_as_waiting() -> None:
    job = {"status": "queued", "created_at": "2026-12-24T10:00:00Z"}
    now = promotion_watch.iso_ms("2026-12-24T12:00:00Z")
    assert promotion_watch._job_wait_ms({**job, "name": "mutation-shard (3)"}, now) == 0
    assert promotion_watch._job_wait_ms({**job, "name": "unit (3.12, 3)"}, now) == 2 * promotion_watch.UNTAKEN_MS


@pytest.mark.parametrize(
    "promote",
    [
        [{"name": "promote", "conclusion": "skipped"}],
        [{"name": "promote", "conclusion": "cancelled"}],
        [],
    ],
)
def test_a_green_run_whose_promote_did_not_succeed_keeps_the_promotion_red_open(store, promote):
    tasks = [{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"}]
    alerts = [{"id": "al-1", "source": "promotion", "text": "red", "state": "open"}]
    store.redis.set(promotion_watch.key(SLUG, "seen"), 900)
    store.redis.hset(promotion_watch.key(SLUG, "jobs"), "promo-900-0", "helm-kind")
    ledger = Ledger(tasks, alerts)
    actions = refresh(store, ledger, gh([GREEN], [{"name": "lint", "conclusion": "success"}, *promote]))
    assert ledger.updates == [] and ledger.comments == [] and ledger.closed == []
    assert actions == ["dev gate run 901 passed but its promote job did not succeed, so the promotion red stays open"]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "901"
    assert filed(store) == {"promo-900-0": "helm-kind"}
    refresh(store, ledger, gh([{**GREEN, "id": 902}]), NOW * 2)
    assert ledger.tasks[0]["state"] == "done" and ledger.alerts[0]["state"] == "done"
    assert filed(store) == {}


@pytest.mark.feature("release-run-of-its-own")
def test_a_red_release_of_a_green_gate_raises_the_alert_and_files_its_task(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, gh([GREEN], [{"name": "promote", "conclusion": "failure"}]))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: promote"]
    assert f"/actions/runs/{RELEASE_IDS + 901}" in ledger.added[0][1]["description"]
    assert [source for _, source, _ in ledger.raised] == ["promotion"]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "901"


@pytest.mark.feature("release-run-of-its-own")
@pytest.mark.parametrize("status", ["queued", "pending", "in_progress"])
def test_a_gate_whose_release_still_runs_is_read_again_later(store: RedisStore, status: str) -> None:
    ledger = Ledger([{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"}])
    settled = gh([GREEN])

    def still_open(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "/promote.yml/" in argv[2]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(release_rows([GREEN], None, status)[0]), "")
        return settled(argv, **kwargs)

    assert refresh(store, ledger, still_open) == []
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) is None
    assert ledger.tasks[0]["state"] == "open" and ledger.raised == []
    refresh(store, ledger, settled, NOW * 2)
    assert ledger.tasks[0]["state"] == "done"


@pytest.mark.feature("release-run-of-its-own")
def test_a_release_that_ends_red_after_a_newer_gate_was_judged_files_its_task_once(store: RedisStore) -> None:
    ledger = Ledger()
    red_gate = {**RED, "id": 902}
    release = release_rows([GREEN], None, "in_progress")[0]

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        body: list[dict[str, Any]] = [red_gate]
        if "/promote.yml/" in argv[2]:
            body = [release]
        elif f"/runs/{release['id']}/jobs" in argv[2]:
            body = [{"name": "promote", "conclusion": "failure"}]
        elif "/jobs" in argv[2]:
            body = [{"name": "lint", "conclusion": "failure"}]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    refresh(store, ledger, run)
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: lint"]
    assert refresh(store, ledger, run, NOW * 2) == []
    release.update(status="completed", conclusion="failure")
    refresh(store, ledger, run, NOW * 3)
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: lint", "Promotion red: promote"]
    assert refresh(store, ledger, run, NOW * 4) == []
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "902"


def test_only_the_promote_job_and_its_called_jobs_decide_whether_a_green_run_clears(store):
    ledger = Ledger([{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"}])
    refresh(store, ledger, gh([GREEN], [*PROMOTED, {"name": "promote smoke", "conclusion": "skipped"}]))
    assert ledger.tasks[0]["state"] == "done"


def test_a_task_claimed_before_the_close_lands_is_not_reported_closed(store):
    ledger = Ledger([{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"}])
    ledger.update_task = lambda slug, task_id, fields, by="swarm", if_state=(): {"id": task_id, "state": "claimed"}
    assert refresh(store, ledger, gh([GREEN])) == []
    assert ledger.comments == []


WRITE_S = 0.82


def red_tasks(count: int, state: str = "open") -> list[dict[str, Any]]:
    return [{"id": f"promo-800-{n}", "title": "Promotion red: helm-kind", "state": state} for n in range(count)]


@pytest.mark.feature("promotion-close-in-batches")
def test_a_green_run_over_a_hundred_open_red_tasks_ends_each_pass_in_the_step_budget(store: RedisStore) -> None:
    ledger: Any = Ledger(red_tasks(120))
    done: list[int] = []
    for at in range(1, 4):
        before = ledger.writes
        refresh(store, ledger, gh([GREEN]), NOW * at)
        assert (ledger.writes - before) * WRITE_S <= budgets.floor_of("promotion refresh")
        done.append(sum(task["state"] == "done" for task in ledger.tasks))
    assert done == [50, 100, 120]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "901"
    names = [f"promo-800-{n}" for n in range(120)]
    assert [task_id for _, task_id, *_ in ledger.updates] == names
    text = f"A later dev gate run of Tests passed, so the swarm closed this promotion task. {GREEN['html_url']}"
    assert ledger.comments == [(SLUG, name, text, "swarm") for name in names]


@pytest.mark.feature("promotion-close-in-batches")
def test_a_run_is_handled_only_once_no_red_task_waits_and_says_how_many_do(store: RedisStore) -> None:
    ledger: Any = Ledger(red_tasks(51))
    actions = refresh(store, ledger, gh([GREEN]))
    assert actions[-1] == "1 promotion tasks wait for the next pass, dev gate run 901 passed"
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) is None
    assert refresh(store, ledger, gh([GREEN]), NOW * 2) == ["closed promo-800-50, dev gate run 901 passed"]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "901"
    assert store.redis.exists(promotion_watch.key(SLUG, "closing")) == 0


@pytest.mark.feature("promotion-close-in-batches")
def test_a_waiting_red_task_keeps_its_cause_held_until_it_closes(store: RedisStore) -> None:
    causes = {f"promo-800-{n}": f"cause {n}" for n in range(51)}
    store.redis.hset(promotion_watch.key(SLUG, "jobs"), mapping=causes)
    ledger: Any = Ledger(red_tasks(51))
    refresh(store, ledger, gh([GREEN]))
    assert filed(store) == {"promo-800-50": "cause 50"}
    refresh(store, ledger, gh([GREEN]), NOW * 2)
    assert filed(store) == {}


@pytest.mark.feature("promotion-close-in-batches")
def test_tasks_the_ledger_keeps_blocked_never_hold_the_ones_behind_them(store: RedisStore) -> None:
    ledger: Any = Ledger([*red_tasks(50, "blocked"), {"id": "promo-900-0", "title": "Red", "state": "open"}])
    land = ledger.update_task

    def kept(slug: str, task_id: str, fields: dict[str, Any], by: str, if_state: tuple[str, ...]) -> dict[str, Any]:
        if task_id.startswith("promo-800-"):
            return {"id": task_id, "state": "blocked"}
        return land(slug, task_id, fields, by, if_state)

    ledger.update_task = kept
    for at in (1, 2):
        refresh(store, ledger, gh([GREEN]), NOW * at)
    assert ledger.tasks[-1]["state"] == "done"
    assert [task_id for _, task_id, *_ in ledger.comments] == ["promo-900-0"]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "901"


@pytest.mark.feature("promotion-close-in-batches")
def test_the_room_of_a_pass_is_shared_with_the_ledger_of_a_former_owner(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger: Any = Ledger(red_tasks(30))
    former = [{**task, "id": f"promo-700-{n}"} for n, task in enumerate(red_tasks(30))]
    ledger.tasks += former
    watch: Any = promotion_watch
    monkeypatch.setattr(watch.promotion_owner, "history", lambda *_args: {SLUG, "former"})
    monkeypatch.setattr(watch, "pass_state", lambda _ledger, _slug: {"tasks": ledger.tasks[30:]})
    monkeypatch.setattr(release_wait, "lookup", lambda _config: ([], ""))
    config = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    closed: list[int] = []
    for at in (1, 2):
        own = {"tasks": ledger.tasks[:30]}
        watch.refresh(SLUG, config, store, ledger, own, NOW * at, gh([GREEN]))
        closed.append(sum(task["state"] == "done" for task in ledger.tasks))
    assert closed == [50, 60]
    assert [slug for slug, *_ in ledger.updates] == [SLUG] * 30 + ["former"] * 30


@pytest.mark.feature("promotion-close-in-batches")
def test_a_pass_that_leaves_tasks_waiting_comments_an_unpinned_fixer_once_at_the_end(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    unpinned = {"id": "promo-700-0", "title": "Promotion red: lint", "state": "open"}
    ledger: Any = Ledger([unpinned, *red_tasks(51)])

    def judge(_pins: Any, task: dict[str, Any]) -> fixer_pin.Verdict:
        return fixer_pin.Verdict(task["id"] != "promo-700-0", "" if task["id"] != "promo-700-0" else "No test.")

    monkeypatch.setattr(fixer_pin.Pins, "judge", judge)
    first = refresh(store, ledger, gh([GREEN]))
    assert "promo-700-0" not in [task_id for _, task_id, *_ in ledger.comments]
    last = refresh(store, ledger, gh([GREEN]), NOW * 2)
    assert [row for row in ledger.comments if row[1] == "promo-700-0"] == [(SLUG, "promo-700-0", "No test.", "swarm")]
    left = "left promo-700-0 open, no test pins it"
    assert left not in first and left in last
    assert ledger.tasks[0]["state"] == "open"


def test_a_green_run_releases_the_cause_of_a_fixer_the_ledger_kept_blocked(store):
    ledger = Ledger()
    refresh(store, ledger, smoke_run("Build the image", []))
    ledger.tasks[0]["state"] = "blocked"
    ledger.update_task = lambda slug, task_id, fields, by="swarm", if_state=(): {"id": task_id, "state": "blocked"}
    refresh(store, ledger, gh([GREEN]), NOW * 2)
    assert filed(store) == {}
    refresh(store, ledger, smoke_run("Build the image", [], 902), NOW * 3)
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-0", "promo-902-0"]


@pytest.mark.parametrize("state", ["claimed", "pr"])
def test_a_fixer_someone_works_through_a_green_run_still_holds_its_job(store, state):
    ledger = Ledger()
    refresh(store, ledger, smoke_run("Build the image", []))
    ledger.tasks[0]["state"] = state
    refresh(store, ledger, gh([GREEN]), NOW * 2)
    assert filed(store) == {"promo-900-0": "swarm-image / smoke: Build the image"}
    refresh(store, ledger, smoke_run("Build the image", [], 902), NOW * 3)
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-0"]


def test_a_failed_read_skips_the_pass_and_leaves_the_run_unhandled(store, capsys):
    def broken(argv, **kwargs):
        raise subprocess.CalledProcessError(1, argv, stderr="gh: rate limited")

    assert refresh(store, Ledger(), broken) == []
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) is None
    assert capsys.readouterr().err == "promotion watch skipped, reading dev gate runs failed: gh: rate limited\n"


@pytest.mark.feature("repository-name-one-place")
def test_a_swarm_that_names_no_github_repository_is_said_so_and_never_read_by_its_folder(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[Any] = []
    ledger: Any = Ledger()
    config: Any = SimpleNamespace(repo="/repo", repo_origin="")
    actions = promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), NOW, gh([RED], JOBS, calls))
    assert (actions, calls, ledger.added, ledger.raised) == ([], [], [], [])
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) is None
    said = "promotion watch skipped, reading dev gate runs failed: /repo names no GitHub repository\n"
    assert capsys.readouterr().err == said


def test_a_ledger_refusal_leaves_the_run_unhandled_for_the_next_pass(store):
    ledger = Ledger()

    def refuse(slug, fields, by):
        raise LedgerRefused("refused")

    ledger.add_task = refuse
    with pytest.raises(LedgerRefused):
        refresh(store, ledger, gh([RED], JOBS))
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) is None


def test_the_tick_hands_the_watch_its_ledger_state_and_clock(store, monkeypatch):
    from scripts.swarm import tick
    from tests.swarm.test_tick import FakeLedger, FakeRuntime

    store.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
    seen = []
    monkeypatch.setattr(promotion_watch, "refresh", lambda *args: seen.append(args) or ["watched"])
    ledger = FakeLedger([{"id": "a"}])
    actions = tick.tick(SLUG, store, ledger, FakeRuntime(), now_ms=4_321)
    [(slug, config, got_store, got_ledger, doc, now)] = seen
    assert (slug, config.slug, got_store, got_ledger, [t["id"] for t in doc["tasks"]], now) == (
        SLUG,
        SLUG,
        store,
        ledger,
        ["a"],
        4_321,
    )
    assert "watched" in actions


def test_a_ledger_without_task_or_alert_lists_still_files_and_closes(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release_wait, "lookup", lambda _config: ([], ""))
    config: Any = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    ledgers: list[Any] = [Ledger(), Ledger()]
    red = promotion_watch.refresh(SLUG, config, store, ledgers[0], {}, NOW, gh([RED], JOBS))
    assert red[-2] == "raised the promotion alert for dev gate run 900"
    green = promotion_watch.refresh(SLUG, config, store, ledgers[1], {}, NOW * 2, gh([GREEN]))
    assert green == []
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "901"


def test_the_first_window_reads_once_the_refresh_interval_has_passed_since_zero(store):
    calls = []
    refresh(store, Ledger(), gh([GREEN], calls=calls), promotion_watch.REFRESH_MS)
    assert len([argv for argv, _ in calls if argv[2] == RUNS]) == 1


def test_a_run_numbered_one_is_handled_on_a_fresh_watch(store):
    ledger = Ledger()
    refresh(store, ledger, gh([{**RED, "id": 1}], JOBS))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-1-0", "promo-1-1"]


def test_a_read_error_without_stderr_names_the_error(store, capsys):
    def missing(argv, **kwargs):
        raise FileNotFoundError("gh is not installed")

    assert refresh(store, Ledger(), missing) == []
    assert capsys.readouterr().err == "promotion watch skipped, reading dev gate runs failed: gh is not installed\n"


def test_the_ledger_client_raises_and_closes_alerts_as_the_swarm(monkeypatch):
    sent = []
    monkeypatch.setattr(LedgerClient, "_call", lambda self, slug, ops=None: sent.append((slug, ops)))
    client = LedgerClient()
    client.raise_alert(SLUG, "promotion", "Dev promotion is red")
    client.close_alert(SLUG, "al-1", "Dev passed")
    assert [(slug, [{k: v for k, v in op.items() if k != "id"} for op in ops]) for slug, ops in sent] == [
        (SLUG, [{"op": "alert_raise", "by": "swarm", "source": "promotion", "text": "Dev promotion is red"}]),
        (SLUG, [{"op": "alert_close", "by": "swarm", "target": "al-1", "outcome": "Dev passed"}]),
    ]
    assert [ops[0]["id"].split("-")[0] for _, ops in sent] == ["alert_raise", "alert_close"]


SMOKE_URL = "https://api.github.com/repos/o/r/check-runs/77"


def smoke_run(step, messages, run_id=900):
    smoke = {
        "name": "swarm-image / smoke",
        "conclusion": "failure",
        "check_run_url": SMOKE_URL,
        "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": step, "conclusion": "failure"}],
    }
    found = [smoke, {"name": "Gate — Required", "conclusion": "failure"}]
    red = {**RED, "id": run_id, "html_url": f"https://github.com/o/r/actions/runs/{run_id}"}

    def run(argv, **kwargs):
        if "/annotations" in argv[2]:
            body = [
                {"annotation_level": "warning", "message": "Node.js 20 is deprecated."},
                {"annotation_level": "failure", "message": "Process completed with exit code 1."},
                *({"annotation_level": "failure", "message": m} for m in messages),
            ]
        elif "/jobs" in argv[2]:
            body = found
        else:
            body = [red]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


def master_items(store):
    inbox = InboxStore(store.redis)
    return [item.text for item in inbox.inbox(Mail(inbox, store, SLUG).master)]


def test_cause_names_the_failed_steps_and_failure_messages():
    job = {
        "name": "coverage-ratchet",
        "check_run_url": SMOKE_URL,
        "steps": [
            {"name": "Hold every line the base ran", "conclusion": "failure"},
            {"name": "Upload", "conclusion": "skipped"},
        ],
    }
    messages = ["", "12 lines the base ran at deadbeef1234 are no longer run by any head test"]
    found = promotion_watch.cause("/repo", job, smoke_run("x", messages))
    assert found == (
        "coverage-ratchet: Hold every line the base ran; "
        "12 lines the base ran at deadbeef1234 are no longer run by any head test"
    )


@pytest.mark.parametrize(
    ("detail", "kept"),
    [
        ("12 lines at deadbeef1234 ran", "# lines at # ran"),
        ("took 12.34s at 05:06:51Z", "took # at #"),
        ("Build e2e tests", "Build e# tests"),
        ("Build b2b tests", "Build b# tests"),
        ("in the decade", "in the decade"),
    ],
)
def test_normal_folds_numbers_and_hashes_in_the_cause_but_keeps_the_job_name(detail, kept):
    job = "unit (3.11, 1)"
    assert promotion_watch.normal(job, f"{job}: {detail}") == f"{job}: {kept}"
    assert promotion_watch.normal(job, f"{job}: ") == f"{job}: "


def test_cause_of_a_job_without_steps_or_check_run_is_its_name_and_an_empty_detail():
    assert promotion_watch.cause("/repo", {"name": "lint", "conclusion": "failure"}, gh([])) == "lint: "


def test_a_fixer_without_cause_detail_does_not_hold_a_later_cause_with_detail(store):
    ledger = Ledger()
    refresh(store, ledger, gh([RED], [{"name": "swarm-image / smoke", "conclusion": "failure"}]))
    refresh(store, ledger, smoke_run("Build the image", [], 901), NOW * 2)
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-0", "promo-901-0"]


def test_a_second_red_run_with_a_new_cause_on_a_held_job_files_a_new_fixer_an_alert_and_a_master_item(store):
    ledger = Ledger()
    refresh(store, ledger, smoke_run("Build the image", []))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-0"]
    ledger.tasks[0]["state"] = "blocked"
    step = "Bring up the local stack twice with swarm init from the installed package"
    actions = refresh(store, ledger, smoke_run(step, ["swarm init refused a one task swarm."], 901), NOW * 2)
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-0", "promo-901-0"]
    assert ledger.added[1][1]["lane"] == "ci"
    assert ledger.added[1][1]["description"] == (
        f"The dev gate run 901 of Tests failed in the job swarm-image / smoke at commit {SHA}: "
        f"https://github.com/o/r/actions/runs/901. Its cause: {step}; swarm init refused a one task swarm. "
        "Fix it on dev in a commit that names this task and adds or changes a test for it; the swarm closes this "
        "task when a later dev gate run passes."
    )
    replaced = "Dev gate run 901 of Tests failed on a new cause, so the swarm raised a new promotion alert."
    assert ledger.closed == [(SLUG, "al-0", replaced)]
    assert len(ledger.raised) == 2
    assert ledger.raised[1][2] == (
        f"Dev promotion is red: gate run 901 at commit {SHA} failed in swarm-image / smoke: {step}; "
        "swarm init refused a one task swarm. https://github.com/o/r/actions/runs/901"
    )
    assert actions == [
        "filed promo-901-0 for the failed dev job swarm-image / smoke",
        "raised the promotion alert for dev gate run 901",
        "told the master about the new promotion causes of dev gate run 901",
    ]
    items = InboxStore(store.redis).inbox(Mail(InboxStore(store.redis), store, SLUG).master)
    assert [(item.text, item.ref) for item in items][-1] == (
        "Dev gate run 901 of Tests failed on new causes, so the swarm filed promo-901-0 in the ci lane and raised a "
        "promotion alert: https://github.com/o/r/actions/runs/901",
        "promo-901-0",
    )
    assert len(items) == 2
    assert filed(store) == {
        "promo-900-0": "swarm-image / smoke: Build the image",
        "promo-901-0": f"swarm-image / smoke: {step}; swarm init refused a one task swarm.",
    }


def test_the_same_cause_on_a_held_job_files_nothing_and_stays_quiet_while_its_alert_is_live(store):
    ledger = Ledger()
    refresh(store, ledger, smoke_run("Build the image", ["layer 3 failed"]))
    assert refresh(store, ledger, smoke_run("Build the image", ["layer 4 failed"], 901), NOW * 2) == []
    assert len(ledger.added) == 1 and len(ledger.raised) == 1
    assert len(master_items(store)) == 1


def test_a_new_run_whose_every_cause_has_an_open_fixer_raises_no_alert_after_the_master_closed_the_last(store):
    ledger = Ledger()
    refresh(store, ledger, smoke_run("Build the image", ["layer 3 failed"]))
    ledger.close_alert(SLUG, ledger.alerts[0]["id"], "judged")
    assert refresh(store, ledger, smoke_run("Build the image", ["layer 4 failed"], 901), NOW * 2) == []
    assert len(ledger.added) == 1 and len(ledger.raised) == 1
    assert len(master_items(store)) == 1


def test_a_newly_failing_job_beside_held_ones_on_a_new_run_still_files_and_alerts(store):
    ledger = Ledger()
    refresh(store, ledger, gh([RED], JOBS))
    ledger.close_alert(SLUG, ledger.alerts[0]["id"], "judged")
    jobs = [*JOBS, {"name": "ledger-load / load", "conclusion": "failure"}]
    actions = refresh(store, ledger, gh([{**RED, "id": 901}], jobs), NOW * 2)
    assert [fields["task"] for _, fields, _ in ledger.added][-1:] == ["promo-901-1"]
    assert len(ledger.raised) == 2 and "ledger-load / load" in ledger.raised[1][2]
    assert "raised the promotion alert for dev gate run 901" in actions


def test_a_fixer_filed_before_causes_were_kept_still_holds_its_job(store):
    store.redis.hset(promotion_watch.key(SLUG, "jobs"), "promo-800-0", "swarm-image / smoke")
    ledger = Ledger([{"id": "promo-800-0", "title": "Promotion red: swarm-image smoke", "state": "claimed"}])
    assert refresh(store, ledger, smoke_run("Build the image", ["layer failed"])) == []
    assert ledger.added == [] and ledger.raised == [] and master_items(store) == []


def covering(state: str, job: str = "swarm-image / smoke") -> Ledger:
    return Ledger([{"id": "smoke-fix", "title": "Fix the swarm image smoke", "state": state, "covers_job": job}])


@pytest.mark.feature("promotion-covering-task-holds-cause")
@pytest.mark.parametrize("state", ["open", "claimed", "blocked", "pr"])
def test_a_task_that_covers_the_failed_job_holds_its_cause_without_a_promotion_task(
    store: RedisStore, state: str
) -> None:
    ledger = covering(state)
    assert refresh(store, ledger, smoke_run("Build the image", ["layer failed"])) == []
    assert ledger.added == [] and ledger.raised == [] and master_items(store) == [] and filed(store) == {}


@pytest.mark.feature("promotion-covering-task-holds-cause")
def test_a_done_task_that_covered_the_failed_job_no_longer_holds_its_cause(store: RedisStore) -> None:
    ledger = covering("done")
    refresh(store, ledger, smoke_run("Build the image", ["layer failed"]))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-0"]


@pytest.mark.feature("promotion-covering-task-holds-cause")
def test_a_task_covering_one_job_still_lets_the_other_failed_jobs_file(store: RedisStore) -> None:
    ledger = covering("open", "helm-kind")
    refresh(store, ledger, gh([RED], JOBS))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-1"]
    assert filed(store) == {"promo-900-1": "unit (3.11, 1): "}


@pytest.mark.feature("promotion-covering-task-holds-cause")
def test_a_task_in_a_former_owner_ledger_that_covers_the_failed_job_holds_its_cause(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    former = covering("claimed")
    ledger: Any = Ledger()
    ledger.state = lambda slug: former.doc()
    monkeypatch.setattr(promotion_watch.promotion_owner, "history", lambda repo, redis: {SLUG, "former"})
    assert refresh(store, ledger, smoke_run("Build the image", ["layer failed"])) == []
    assert ledger.added == [] and ledger.raised == []


def test_a_long_cause_is_cut_so_the_alert_fits_the_ledger_and_keeps_the_run_link(store):
    ledger = Ledger()
    refresh(store, ledger, smoke_run("Build the image", ["x" * 5000]))
    [(_, _, text)] = ledger.raised
    assert len(text) == MAX_ALERT
    assert text.endswith(". https://github.com/o/r/actions/runs/900")


def test_a_fixer_goes_to_the_eng_lane_when_quota_capacity_gives_the_ci_lane_no_seats(store):
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({"effective": {"eng": 3, "ci": 0, "plan": 0}}))
    ledger = Ledger()
    refresh(store, ledger, gh([RED], JOBS))
    assert {fields["lane"] for _, fields, _ in ledger.added} == {"eng"}
    assert {fields["kind"] for _, fields, _ in ledger.added} == {"ci"}


def test_a_fixer_stays_in_the_ci_lane_while_quota_capacity_gives_it_seats(store):
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({"effective": {"eng": 3, "ci": 1, "plan": 0}}))
    ledger = Ledger()
    refresh(store, ledger, gh([RED], JOBS))
    assert {fields["lane"] for _, fields, _ in ledger.added} == {"ci"}


DOWNLOAD = [
    "Failed to resolve action download info.",
    "Resource temporarily unavailable (launch.actions.githubusercontent.com:443)",
]
RAN = [{"name": "Set up job", "conclusion": "success"}, {"name": "Run tests", "conclusion": "success"}]


def outage_run(found, run_id=900):
    jobs = [
        {
            "name": name,
            "conclusion": "failure",
            "check_run_url": f"https://api.github.com/check-runs/{n}",
            "steps": steps,
        }
        for n, (name, steps, _) in enumerate(found)
    ]
    messages = {f"https://api.github.com/check-runs/{n}": m for n, (_, _, m) in enumerate(found)}

    def run(argv, **kwargs):
        if "/annotations" in argv[2]:
            body = [
                {"annotation_level": "failure", "message": m}
                for m in ["Process completed with exit code 1.", *messages[argv[2].split("/annotations")[0]]]
            ]
        elif "/jobs" in argv[2]:
            body = [*jobs, {"name": "Gate — Required", "conclusion": "failure"}]
        else:
            body = [{**RED, "id": run_id}]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


def outage_alert(ledger):
    assert len(ledger.raised) == 1
    return ledger.raised[0][2]


def test_a_run_whose_failed_jobs_all_lost_their_runner_keeps_each_job_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    found = [(f"unit (3.11, {n})", RAN, DOWNLOAD) for n in range(1, 18)]
    actions = refresh(store, ledger, outage_run(found))
    assert len(ledger.added) == 17
    assert len(filed(store)) == 17
    text = outage_alert(ledger)
    assert "infrastructure outage" in text
    assert "https://github.com/o/r/actions/runs/900" in text
    assert all(f"unit (3.11, {n})" in text for n in range(1, 18))
    assert "Failed to resolve action download info" in text
    assert len(actions) == 19
    assert actions[-2:] == [
        "raised the promotion alert for dev gate run 900",
        "told the master about the new promotion causes of dev gate run 900",
    ]


@pytest.mark.parametrize(
    ("steps", "messages"),
    [
        ([{"name": "Set up job", "conclusion": "failure"}], []),
        (RAN, ["Failed to download archive after 3 attempts."]),
        ([*RAN[:1], {"name": "Run tests", "conclusion": None}], []),
        (RAN, ["The self-hosted runner: anton-x lost communication with the server."]),
        (RAN, ["The operation was canceled."]),
        (RAN, ["RPC failed; HTTP 408 curl 22 The requested URL returned error: 408"]),
        (RAN, ["RPC failed; HTTP 503 curl 22 The requested URL returned error: 503"]),
        (RAN, ["Twine upload failed 3 times over 90s: HTTP 502. this is not a code verdict."]),
    ],
)
def test_each_infrastructure_signature_is_an_outage_that_keeps_each_job_fixer(
    store: RedisStore, steps: list[dict[str, Any]], messages: list[str]
) -> None:
    ledger = Ledger()
    refresh(store, ledger, outage_run([("unit (3.12, 1)", steps, messages), ("unit (3.12, 2)", RAN, DOWNLOAD)]))
    assert len(ledger.added) == 2
    assert "the jobs unit (3.12, 1), unit (3.12, 2) failed on CI infrastructure" in outage_alert(ledger)


def test_a_failed_step_that_skipped_the_tests_files_its_own_fixer_and_no_outage(store):
    ledger = Ledger()
    steps = [
        *RAN[:1],
        {"name": "Install dependencies", "conclusion": "failure"},
        {"name": "Run tests", "conclusion": "skipped"},
    ]
    refresh(store, ledger, outage_run([("unit (3.12, 1)", steps, ["No matching distribution found for fakepkg"])]))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: unit (3.12, 1)"]


def test_a_job_whose_tests_passed_without_an_outage_sign_files_its_own_fixer(store):
    ledger = Ledger()
    refresh(store, ledger, outage_run([("unit (3.12, 1)", RAN, ["Coverage fell below the floor"])]))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: unit (3.12, 1)"]


def test_the_outage_alert_names_the_run_the_jobs_and_every_cause(store):
    ledger = Ledger()
    found = [("unit (3.11, 1)", RAN, DOWNLOAD), ("unit (3.11, 2)", RAN, ["The operation was canceled."])]
    refresh(store, ledger, outage_run(found))
    assert outage_alert(ledger) == (
        f"Dev promotion is red: gate run 900 at commit {SHA} failed in infrastructure outage: the jobs "
        "unit (3.11, 1), unit (3.11, 2) failed on CI infrastructure, so no code change is due (Failed to resolve "
        "action download info; The operation was canceled). https://github.com/o/r/actions/runs/900"
    )


def test_a_real_failure_beside_an_outage_keeps_every_job_fixer_and_the_alert_names_both(store: RedisStore) -> None:
    ledger = Ledger()
    found = [
        ("unit (3.11, 1)", RAN, DOWNLOAD),
        ("unit (3.11, 2)", RAN, DOWNLOAD),
        ("unit (3.12, 3)", [*RAN[:1], {"name": "Run tests", "conclusion": "failure"}], ["1 failed, 900 passed"]),
    ]
    refresh(store, ledger, outage_run(found))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        "Promotion red: unit (3.11, 1)",
        "Promotion red: unit (3.11, 2)",
        "Promotion red: unit (3.12, 3)",
    ]
    text = outage_alert(ledger)
    assert "infrastructure outage: the jobs unit (3.11, 1), unit (3.11, 2)" in text
    assert "unit (3.12, 3): Run tests; 1 failed, 900 passed" in text


def test_new_outage_jobs_keep_their_fixers_and_a_green_run_clears_the_alert(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, outage_run([("unit (3.11, 1)", RAN, DOWNLOAD)]))
    refresh(store, ledger, outage_run([("unit (3.12, 4)", RAN, ["The operation was canceled."])], 902), NOW * 2)
    assert len(ledger.added) == 2
    assert len(ledger.raised) == 2
    refresh(store, ledger, gh([{**GREEN, "id": 903}]), NOW * 3)
    assert ledger.alerts[0]["state"] == "done"


def test_an_outage_job_gets_its_fixer_while_a_former_owner_holds_an_alert(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    former = Ledger(alerts=[{"id": "al-0", "source": "promotion", "text": "red", "state": "open"}])
    ledger = Ledger()
    ledger.state = lambda slug: former.doc()
    monkeypatch.setattr(promotion_watch.promotion_owner, "history", lambda repo, redis: {SLUG, "former"})
    refresh(store, ledger, outage_run([("unit (3.11, 1)", RAN, DOWNLOAD)]))
    assert len(ledger.added) == 1
    assert len(ledger.raised) == 1


UPLOADED = [*RAN, {"name": "Upload durations", "conclusion": "failure"}]
LOST_SHARDS = [
    "unit (3.11, 1)",
    "unit (3.11, 4)",
    "unit (3.11, 5)",
    "unit (3.12, 4)",
    "unit (3.12, 9)",
]
REFRESHED = [{"name": "Refresh measured durations", "conclusion": "failure"}]
CONSUMERS = [
    (
        "sonar",
        [
            {"name": "Wait for the coverage merge", "conclusion": "failure"},
            {"name": "Hold the Delivery L2 conditions", "conclusion": "failure"},
        ],
        ["Process completed with exit code 2.", "Missing coverage for shard 1"],
    ),
    (
        "shard-check (3.12)",
        [{"name": "Check every collected test ran in exactly one shard", "conclusion": "failure"}],
        ["27833 collected tests did not run in exactly one of 3 shards."],
    ),
    (
        "shard-check (3.11)",
        [
            {"name": "Check every collected test ran in exactly one shard", "conclusion": "failure"},
            {"name": "Summarize reused, ran and flaky tests", "conclusion": "failure"},
        ],
        [
            "Process completed with exit code 2.",
            "No shard durations at shard-durations/*/durations.json, so those shards cannot be graded.",
        ],
    ),
    (
        "refresh-durations",
        REFRESHED,
        [
            "refresh durations: 3395 of 27833 tests have no stored duration; run 900 kept no samples from "
            "durations-3.11-2, durations-3.11-6"
        ],
    ),
]
FAILED_TESTS = [*RAN[:1], {"name": "Run tests", "conclusion": "failure"}]


def recorded_outage(extra=()):
    shards = [(name, UPLOADED, DOWNLOAD) for name in LOST_SHARDS]
    return [*shards, ("unit (3.12, 10)", FAILED_TESTS, []), *CONSUMERS, *extra]


def test_jobs_that_failed_for_want_of_lost_unit_shard_output_join_the_outage(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, outage_run(recorded_outage()))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        f"Promotion red: {job}" for job in sorted(name for name, _, _ in recorded_outage())
    ]
    text = outage_alert(ledger)
    assert f"the jobs {', '.join(LOST_SHARDS)} failed on CI infrastructure" in text
    assert (
        "the jobs refresh-durations, shard-check (3.11), shard-check (3.12), sonar failed for want of their unit shard "
        "output" in text
    )


def test_a_job_outside_the_shard_output_consumers_beside_an_outage_files_its_own_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    lint = ("lint", [{"name": "Run ruff", "conclusion": "failure"}], ["F401 unused import"])
    refresh(store, ledger, outage_run(recorded_outage([lint])))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        f"Promotion red: {job}" for job in sorted(name for name, _, _ in recorded_outage([lint]))
    ]
    assert "F401 unused import" in ledger.added[0][1]["description"]


def test_a_shard_output_consumer_files_its_own_fixer_when_no_unit_shard_lost_its_runner(store: RedisStore) -> None:
    ledger = Ledger()
    found = [("docs", RAN, DOWNLOAD), ("unit (3.12, 10)", FAILED_TESTS, []), *CONSUMERS[:1]]
    refresh(store, ledger, outage_run(found))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        "Promotion red: docs",
        "Promotion red: sonar",
        "Promotion red: unit (3.12, 10)",
    ]


@pytest.mark.parametrize(
    ("consumer", "messages"),
    [
        (
            "coverage-ratchet",
            [
                "The coverage ratchet cannot grade: head shard coverage missing: .coverage-shards/coverage-3.12-1/.coverage"
            ],
        ),
        (
            "coverage-baseline",
            ["Cannot record the coverage baseline: baseline shard coverage missing: coverage-3.12-1/.coverage"],
        ),
        (
            "shard-check (3.11)",
            ["No shard durations at shard-durations/1/durations.json, so those shards cannot be graded."],
        ),
        ("sonar (3.12)", ["Missing coverage for shard 1"]),
        ("flake-budget", ["No flake reports under /home/runner/flake-reports"]),
    ],
)
def test_each_shard_output_consumer_joins_the_outage_of_a_lost_unit_shard(
    store: RedisStore, consumer: str, messages: list[str]
) -> None:
    ledger = Ledger()
    found = [("unit (3.12, 1)", RAN, DOWNLOAD), (consumer, [{"name": "Grade", "conclusion": "failure"}], messages)]
    refresh(store, ledger, outage_run(found))
    assert len(ledger.added) == 2
    assert (
        "so no code change is due (Failed to resolve action download info); the jobs "
        f"{consumer} failed for want of their unit shard output. https://github.com/o/r/actions/runs/900"
    ) in outage_alert(ledger)


@pytest.mark.parametrize(
    ("consumer", "steps", "messages"),
    [
        (
            "sonar",
            [{"name": "Hold the Delivery L2 conditions", "conclusion": "failure"}],
            ["Quality gate failed: 1 new bug on new code"],
        ),
        (
            "shard-check (3.12)",
            [{"name": "Check every collected test ran in exactly one shard", "conclusion": "failure"}],
            ["Shards split on different stored durations, so their test sets overlap or leave gaps: a: x, b: y"],
        ),
        ("stage-budget", [{"name": "Grade", "conclusion": "failure"}], []),
        (
            "stage-budget",
            [{"name": "Grade", "conclusion": "failure"}],
            ["No shard durations at shard-durations/1/durations.json, so those shards cannot be graded."],
        ),
    ],
)
def test_a_consumer_failing_on_its_own_error_beside_a_lost_unit_shard_files_its_own_fixer(
    store: RedisStore, consumer: str, steps: list[dict[str, Any]], messages: list[str]
) -> None:
    ledger = Ledger()
    refresh(store, ledger, outage_run([("unit (3.12, 1)", RAN, DOWNLOAD), (consumer, steps, messages)]))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        f"Promotion red: {consumer}",
        "Promotion red: unit (3.12, 1)",
    ]
    assert "unit shard output" not in outage_alert(ledger)


def test_a_job_that_only_starts_like_a_unit_shard_does_not_starve_its_consumers(store: RedisStore) -> None:
    ledger = Ledger()
    found = [("unit-selected (3.12)", RAN, DOWNLOAD), *CONSUMERS[:1]]
    refresh(store, ledger, outage_run(found))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        "Promotion red: sonar",
        "Promotion red: unit-selected (3.12)",
    ]


def test_a_consumer_that_lost_its_own_runner_is_named_once_among_the_lost_jobs(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, outage_run([("sonar", RAN, DOWNLOAD), ("unit (3.12, 1)", RAN, DOWNLOAD)]))
    assert len(ledger.added) == 2
    text = outage_alert(ledger)
    assert "the jobs sonar, unit (3.12, 1) failed on CI infrastructure" in text
    assert "unit shard output" not in text


@pytest.mark.parametrize(("lost", "failed"), [("unit smoke (3.12)", "sonar"), ("unit (3.12, 1)", "sonar report")])
def test_only_the_job_name_before_its_matrix_marks_a_unit_shard_or_a_consumer(
    store: RedisStore, lost: str, failed: str
) -> None:
    ledger = Ledger()
    refresh(
        store, ledger, outage_run([(lost, RAN, DOWNLOAD), (failed, [{"name": "Grade", "conclusion": "failure"}], [])])
    )
    assert {fields["title"] for _, fields, _ in ledger.added} == {f"Promotion red: {failed}", f"Promotion red: {lost}"}


def test_a_refresh_naming_lost_shards_joins_an_outage_no_unit_shard_reported(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, outage_run([("worker-image / worker-image (startup)", RAN, DOWNLOAD), CONSUMERS[-1]]))
    assert len(ledger.added) == 2
    assert "the jobs refresh-durations failed for want of their unit shard output" in outage_alert(ledger)


def test_a_refresh_that_failed_on_its_own_cause_beside_a_lost_unit_shard_files_its_own_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    own = ("refresh-durations", REFRESHED, ["refresh durations: malformed sample file durations.json: Expecting value"])
    refresh(store, ledger, outage_run([("unit (3.12, 1)", RAN, DOWNLOAD), own]))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        "Promotion red: refresh-durations",
        "Promotion red: unit (3.12, 1)",
    ]
    assert "for want of their unit shard output" not in outage_alert(ledger)


def test_a_refresh_naming_lost_shards_files_its_own_fixer_when_nothing_lost_its_runner(store):
    ledger = Ledger()
    refresh(store, ledger, outage_run([CONSUMERS[-1]]))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: refresh-durations"]


SONAR_504 = (
    "SonarQube Scan failed 1 times over 224s: java.lang.IllegalStateException: Failed to upload report: Error 504 on "
    "http://127.0.0.1:9000/api/ce/submit?projectKey=agentihooks : <!DOCTYPE HTML>. The Sonar server or its Access "
    "proxy did not answer; this is not a code verdict. Sonar report upload failed during a Sonar server outage "
    "(infrastructure)."
)
CHECKOUT_408 = [
    "Can't find 'action.yml', 'action.yaml' or 'Dockerfile' under "
    "'/home/runner/_work/agentihooks/agentihooks/.github/actions/retry-upload'. Did you forget to run actions/checkout "
    "before running your local action?",
    "The process '/usr/bin/git' failed with exit code 128",
    "could not fetch f233deaae556026ac9696772d998fc64e43cbfd8 from promisor remote",
    "expected 'packfile'",
    "RPC failed; HTTP 408 curl 22 The requested URL returned error: 408",
    "ambiguous argument 'HEAD': unknown revision or path not in the working tree.",
]


def failed_steps(*names):
    return [{"name": name, "conclusion": "failure"} for name in names]


def test_the_recorded_sonar_upload_504_raises_the_alert_and_keeps_each_job_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    sonar = (
        "sonar",
        failed_steps("SonarQube Scan", "Hold the Delivery L2 conditions"),
        ["Process completed with exit code 2.", "Process completed with exit code 3.", SONAR_504],
    )
    refresh(store, ledger, outage_run([sonar], 40728940569))
    assert len(ledger.added) == 1
    assert "the jobs sonar failed on CI infrastructure" in outage_alert(ledger)


def test_the_recorded_http_408_checkout_and_the_jobs_it_starved_keep_each_job_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    found = [
        (
            "shard-check (3.12)",
            failed_steps("Wait for every planned shard", "Summarize reused, ran and flaky tests"),
            [],
        ),
        (
            "unit (3.12, 2)",
            failed_steps("Check out the graded commit, attempt 2", "Upload the flake report"),
            CHECKOUT_408,
        ),
        (
            "sonar",
            failed_steps("Wait for the coverage merge", "Hold the Delivery L2 conditions"),
            ["Process completed with exit code 2.", "Missing coverage for shard 2"],
        ),
    ]
    refresh(store, ledger, outage_run(found, 40713867099))
    assert len(ledger.added) == 3
    text = outage_alert(ledger)
    assert "the jobs unit (3.12, 2) failed on CI infrastructure" in text
    assert "the jobs shard-check (3.12), sonar failed for want of their unit shard output" in text


@pytest.mark.feature("red-unit-leg-hides-no-shard-check")
def test_a_shard_check_closed_red_for_a_lost_shard_keeps_each_job_fixer(store: Any) -> None:
    ledger = Ledger()
    found = [
        ("shard-check (3.12)", failed_steps("Require every planned shard to pass"), []),
        (
            "unit (3.12, 2)",
            failed_steps("Check out the graded commit, attempt 2", "Upload the flake report"),
            CHECKOUT_408,
        ),
    ]
    refresh(store, ledger, outage_run(found, 40713867099))
    assert len(ledger.added) == 2
    assert "the jobs shard-check (3.12) failed for want of their unit shard output" in outage_alert(ledger)


@pytest.mark.feature("red-unit-leg-hides-no-shard-check")
def test_the_fresh_check_fails_once_the_watch_forgets_the_closing_step_or_folds_it_always(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import shard_check_closing

    assert shard_check_closing.folded()
    with monkeypatch.context() as forgotten:
        signs = tuple(sign for sign in promotion_watch.MISSING_SHARD_SIGNS if sign != shard_check_closing.CLOSING)
        forgotten.setattr(promotion_watch, "MISSING_SHARD_SIGNS", signs)
        assert not shard_check_closing.folded()
    with monkeypatch.context() as always:
        always.setattr(promotion_watch, "runner_lost", lambda job, why: job["name"].startswith("unit"))
        assert not shard_check_closing.folded()


def test_a_shard_wait_failure_files_its_own_fixer_when_no_unit_shard_lost_its_runner(store):
    ledger = Ledger()
    wait = ("shard-check (3.12)", failed_steps("Wait for every planned shard"), [])
    refresh(store, ledger, outage_run([wait]))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: shard-check (3.12)"]


def recorded_test_failure(
    run_id,
    shards,
    tests=("tests/test_ci_pull_request_api.py::test_no_script_a_step_runs_calls_the_api",),
    missing=True,
    messages=None,
    steps=None,
    sonar="sonar",
):
    found = [
        {
            "id": n,
            "name": f"unit ({python}, {shard})",
            "conclusion": "failure",
            "steps": FAILED_TESTS,
        }
        for n, (python, shard) in enumerate(shards, 1)
    ]
    if missing:
        found.append(
            {
                "name": sonar,
                "conclusion": "failure",
                "check_run_url": "https://api.github.com/check-runs/sonar",
                "steps": steps
                if steps is not None
                else [{"name": "Wait for the coverage merge", "conclusion": "failure"}],
            }
        )

    def run(argv, **kwargs):
        if argv[2].endswith("/logs"):
            job_id = argv[2].split("/jobs/")[1].split("/")[0]
            assert argv == [
                "gh",
                "api",
                f"repos/{{owner}}/{{repo}}/actions/jobs/{job_id}/logs",
                "--allow-escape-sequences",
            ]
            assert kwargs == {"env": named(), "capture_output": True, "text": True, "check": True, "timeout": 60}
            output = "\n".join(f"2026-10-20T12:47:13Z FAILED {test} - AssertionError: failure" for test in tests)
            return subprocess.CompletedProcess(argv, 0, output, "")
        if "/annotations" in argv[2]:
            body = [
                {"annotation_level": "failure", "message": message}
                for message in (messages if messages is not None else [f"Missing coverage for shard {shards[-1][1]}"])
            ]
        elif "/jobs" in argv[2]:
            body = found
        else:
            body = [{**RED, "id": run_id}]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


def test_the_same_failing_test_keeps_each_job_fixer_across_shard_moves(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, recorded_test_failure(39424239023, [("3.11", 3), ("3.12", 10)]))
    refresh(store, ledger, recorded_test_failure(39425295161, [("3.11", 5), ("3.12", 5)]), NOW * 2)
    assert len(ledger.added) == 5
    jobs = ["sonar", "unit (3.11, 3)", "unit (3.12, 10)", "unit (3.11, 5)", "unit (3.12, 5)"]
    for (_, fields, _), job in zip(ledger.added, jobs, strict=True):
        assert f"in the job {job} at commit" in fields["description"]
        if job != "sonar":
            assert (
                "tests/test_ci_pull_request_api.py::test_no_script_a_step_runs_calls_the_api" in fields["description"]
            )
    assert len(ledger.raised) == 2
    assert len(master_items(store)) == 2


def test_each_distinct_failing_test_keeps_its_own_fixer_across_runs(store):
    ledger = Ledger()
    refresh(
        store,
        ledger,
        recorded_test_failure(900, [("3.12", 1)], tests=("tests/test_api.py::test_rule[1]",), missing=False),
    )
    refresh(
        store,
        ledger,
        recorded_test_failure(901, [("3.12", 2)], tests=("tests/test_api.py::test_rule[2]",), missing=False),
        NOW * 2,
    )
    assert len(ledger.added) == 2
    assert "tests/test_api.py::test_rule[1]" in ledger.added[0][1]["description"]
    assert "tests/test_api.py::test_rule[2]" in ledger.added[1][1]["description"]


def test_two_shards_with_two_failed_tests_each_keep_their_job_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(
        store,
        ledger,
        recorded_test_failure(
            900, [("3.11", 1), ("3.12", 2)], tests=("tests/test_api.py::test_first", "tests/test_api.py::test_second")
        ),
    )
    assert len(ledger.added) == 3
    assert {fields["title"] for _, fields, _ in ledger.added} == {
        "Promotion red: sonar",
        "Promotion red: unit (3.11, 1)",
        "Promotion red: unit (3.12, 2)",
    }


@pytest.mark.feature("promotion-job-fixer-count")
def test_original_model_keeps_one_fixer_per_job_when_tests_share_causes(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(
        store,
        ledger,
        recorded_test_failure(
            900,
            [("3.12", 1), ("3.12", 2)],
            tests=("tests/test_api.py::test_first", "tests/test_api.py::test_second"),
            missing=False,
        ),
    )
    assert len(ledger.added) == 2
    for job in ("unit (3.12, 1)", "unit (3.12, 2)"):
        owners = [fields for _, fields, _ in ledger.added if f"in the job {job} at commit" in fields["description"]]
        assert len(owners) == 1
        assert "tests/test_api.py::test_first" in owners[0]["description"]
        assert "tests/test_api.py::test_second" in owners[0]["description"]
    assert len(ledger.raised) == 1


@pytest.mark.feature("promotion-job-fixer-count")
def test_original_model_keeps_infrastructure_jobs_as_fixer_owners(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(
        store,
        ledger,
        outage_run(
            [(f"unit (3.12, {shard})", [], ["The runner has lost communication with the server."]) for shard in (1, 2)]
        ),
    )
    assert len(ledger.added) == 2
    assert len(ledger.raised) == 1


@pytest.mark.feature("promotion-job-fixer-count")
def test_original_model_keeps_one_fixer_for_several_tests_in_one_job(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(
        store,
        ledger,
        recorded_test_failure(
            900,
            [("3.12", 1)],
            tests=("tests/test_api.py::test_first", "tests/test_api.py::test_second"),
            missing=False,
        ),
    )
    assert len(ledger.added) == 1
    assert "in the job unit (3.12, 1) at commit" in ledger.added[0][1]["description"]


@pytest.mark.feature("promotion-job-fixer-count")
def test_original_model_reuses_the_same_job_cause_but_distinguishes_test_parameters(store: RedisStore) -> None:
    ledger = Ledger()
    for run_id, test in ((900, "first[1]"), (901, "first[1]"), (902, "first[2]")):
        refresh(
            store,
            ledger,
            recorded_test_failure(run_id, [("3.12", 1)], tests=(f"tests/test_api.py::test_{test}",), missing=False),
            NOW * (run_id - 899),
        )
    assert len(ledger.added) == 2
    assert "test_first[1]" in ledger.added[0][1]["description"]
    assert "test_first[2]" in ledger.added[1][1]["description"]
    assert len(ledger.raised) == 2


@pytest.mark.parametrize(
    "messages",
    [
        ["Missing coverage for shard 99"],
        ["Quality gate failed"],
        ["Missing coverage for shard 2", "Quality gate failed"],
    ],
)
def test_a_sonar_failure_not_explained_by_the_named_failing_test_keeps_its_fixer(store, messages):
    ledger = Ledger()
    refresh(store, ledger, recorded_test_failure(900, [("3.12", 2)], messages=messages))
    assert len(ledger.added) == 2
    assert any(fields["title"] == "Promotion red: sonar" for _, fields, _ in ledger.added)


@pytest.mark.feature("sonar-security-without-coverage")
@pytest.mark.parametrize(("red_gate", "filed"), [(False, 2), (True, 2)])
def test_a_scan_without_coverage_keeps_its_job_fixer_with_or_without_a_red_quality_gate(
    store: RedisStore, red_gate: bool, filed: int
) -> None:
    ledger = Ledger()
    gate = ["SonarQube Quality Gate"] if red_gate else []
    steps = failed_steps(*gate, "Require every shard's coverage")
    refresh(store, ledger, recorded_test_failure(900, [("3.12", 2)], steps=steps))
    assert len(ledger.added) == filed
    assert any(fields["title"] == "Promotion red: sonar" for _, fields, _ in ledger.added) is True


@pytest.mark.feature("sonar-security-without-coverage")
@pytest.mark.parametrize("red_gate", [False, True])
def test_an_outage_never_hides_a_red_quality_gate(store: RedisStore, red_gate: bool) -> None:
    ledger = Ledger()
    gate = ["SonarQube Quality Gate"] if red_gate else []
    steps = failed_steps(*gate, "Require every shard's coverage")
    found = [
        ("unit (3.12, 2)", failed_steps("Set up job"), DOWNLOAD),
        ("sonar", steps, ["Missing coverage for shard 2"]),
    ]
    refresh(store, ledger, outage_run(found))
    assert [fields["title"] for _, fields, _ in ledger.added] == [
        "Promotion red: sonar",
        "Promotion red: unit (3.12, 2)",
    ]


@pytest.mark.feature("sonar-security-without-coverage")
def test_the_fresh_check_fails_once_the_watch_hides_a_red_gate_or_reports_missing_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import promotion_sonar_coverage

    assert promotion_sonar_coverage.told_apart()
    with monkeypatch.context() as hidden:
        hidden.setattr(promotion_watch, "starves", lambda failed, lost: failed[0] == "sonar")
        assert not promotion_sonar_coverage.told_apart()
    with monkeypatch.context() as reported:
        reported.setattr(promotion_watch, "coverage_consequence", lambda job, why, jobs: False)
        assert not promotion_sonar_coverage.told_apart()


def test_a_failed_unit_job_without_named_tests_keeps_its_job_cause(store):
    ledger = Ledger()
    refresh(store, ledger, recorded_test_failure(900, [("3.12", 2)], tests=()))
    assert {fields["title"] for _, fields, _ in ledger.added} == {
        "Promotion red: sonar",
        "Promotion red: unit (3.12, 2)",
    }


def test_an_unreadable_unit_log_leaves_the_run_unhandled(store):
    ledger = Ledger()
    recorded = recorded_test_failure(900, [("3.12", 2)])

    def run(argv, **kwargs):
        if argv[2].endswith("/logs"):
            raise subprocess.CalledProcessError(1, argv, stderr="log is unavailable")
        return recorded(argv, **kwargs)

    assert refresh(store, ledger, run) == []
    assert ledger.added == []
    assert not store.redis.get(promotion_watch.key(SLUG, "seen"))


WINDOW = 60_000
LOG_GONE = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 404: log is unavailable")
LOG_SLOW = subprocess.TimeoutExpired(["gh"], 60)


def unread_logs(shards: list[int], failures: dict[int, list[Exception | None]], reads: list[int]) -> Callable[..., Any]:
    """Run 900 with one failed unit job per shard, each log read failing with the next error listed for its job."""
    recorded = recorded_test_failure(900, [("3.12", shard) for shard in shards], missing=False)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[2].endswith("/logs"):
            job_id = int(argv[2].split("/jobs/")[1].split("/")[0])
            reads.append(job_id)
            if failures.get(job_id) and (error := failures[job_id].pop(0)):
                raise error
        return recorded(argv, **kwargs)

    return run


@pytest.mark.feature("promotion-unread-log-files-fixer")
def test_a_unit_log_unreadable_for_three_passes_files_the_job_and_raises_one_alert(store: RedisStore) -> None:
    ledger, reads = Ledger(), []
    run = unread_logs([2], {1: [LOG_GONE] * 9}, reads)
    for n in range(2):
        assert refresh(store, ledger, run, NOW + n * WINDOW) == []
        assert (ledger.added, ledger.raised) == ([], [])
    refresh(store, ledger, run, NOW + 2 * WINDOW)
    assert refresh(store, ledger, run, NOW + 3 * WINDOW) == []
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: unit (3.12, 2)"]
    assert "its log could not be read in 3 passes" in ledger.added[0][1]["description"]
    assert len(ledger.raised) == 1
    alert = ledger.raised[0][2]
    assert "gate run 900 " in alert
    assert "unit (3.12, 2): Run tests; its log could not be read in 3 passes" in alert
    assert reads == [1, 1, 1]
    assert store.redis.get(promotion_watch.key(SLUG, "seen")) == "900"
    assert not store.redis.exists(promotion_watch.key(SLUG, "unread-logs"))


@pytest.mark.feature("promotion-unread-log-files-fixer")
def test_a_unit_log_readable_on_the_second_pass_raises_nothing_about_the_log(store: RedisStore) -> None:
    ledger = Ledger()
    run = unread_logs([2], {1: [LOG_GONE]}, [])
    assert refresh(store, ledger, run) == []
    assert (ledger.added, ledger.raised) == ([], [])
    refresh(store, ledger, run, NOW + WINDOW)
    assert len(ledger.added) == 1
    assert "test_no_script_a_step_runs_calls_the_api" in ledger.added[0][1]["description"]
    assert "could not be read" not in ledger.added[0][1]["description"] + ledger.raised[0][2]
    assert not store.redis.exists(promotion_watch.key(SLUG, "unread-logs"))


@pytest.mark.feature("promotion-unread-log-files-fixer")
def test_two_unreadable_unit_logs_count_the_same_passes_beside_a_readable_one(store: RedisStore) -> None:
    ledger = Ledger()
    run = unread_logs([2, 5, 7], {1: [LOG_GONE] * 3, 2: [LOG_GONE] * 3}, [])
    for n in range(3):
        assert ledger.added == []
        refresh(store, ledger, run, NOW + n * WINDOW)
    titles = [fields["title"] for _, fields, _ in ledger.added]
    assert len(titles) == 3
    assert {"Promotion red: unit (3.12, 2)", "Promotion red: unit (3.12, 5)"} < set(titles)
    assert len(ledger.raised) == 1


@pytest.mark.feature("promotion-unread-log-files-fixer")
def test_a_log_read_that_times_out_ends_its_pass_until_its_third(store: RedisStore) -> None:
    ledger, reads = Ledger(), []
    run = unread_logs([2, 5], {1: [LOG_SLOW] * 3}, reads)
    for n in range(3):
        assert ledger.added == []
        refresh(store, ledger, run, NOW + n * WINDOW)
    assert reads == [1, 1, 1, 2]
    assert "Promotion red: unit (3.12, 2)" in [fields["title"] for _, fields, _ in ledger.added]


@pytest.mark.feature("promotion-unread-log-files-fixer")
def test_a_job_given_up_on_is_not_read_again_after_the_ledger_refused_its_fixer(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, reads = Ledger(), []
    run = unread_logs([2], {1: [LOG_GONE] * 3}, reads)
    with monkeypatch.context() as refused:
        refused.setattr(ledger, "add_task", Mock(side_effect=LedgerRefused("offline")))
        for n in range(2):
            assert refresh(store, ledger, run, NOW + n * WINDOW) == []
        with pytest.raises(LedgerRefused):
            refresh(store, ledger, run, NOW + 2 * WINDOW)
    refresh(store, ledger, run, NOW + 3 * WINDOW)
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: unit (3.12, 2)"]
    assert reads == [1, 1, 1]


def test_different_tests_together_explain_all_missing_sonar_shards(store: RedisStore) -> None:
    ledger = Ledger()
    recorded = recorded_test_failure(
        900, [("3.12", 1), ("3.12", 2)], messages=["Missing coverage for shard 1", "Missing coverage for shard 2"]
    )

    def run(argv, **kwargs):
        if argv[2].endswith("/logs"):
            test = "first" if "/jobs/1/" in argv[2] else "second"
            return subprocess.CompletedProcess(argv, 0, f"FAILED tests/test_api.py::test_{test} - AssertionError", "")
        return recorded(argv, **kwargs)

    refresh(store, ledger, run)
    assert len(ledger.added) == 3
    assert "sonar" in ledger.added[0][1]["description"]
    assert "tests/test_api.py::test_first" in ledger.added[1][1]["description"]
    assert "tests/test_api.py::test_second" in ledger.added[2][1]["description"]


def test_setup_errors_and_test_failures_keep_distinct_causes_across_shard_moves(store):
    ledger = Ledger()

    def recorded(run_id, shard):
        original = recorded_test_failure(
            run_id,
            [("3.12", shard)],
            tests=("tests/test_api.py::test_setup", "tests/test_api.py::test_body"),
            missing=False,
        )

        def run(argv, **kwargs):
            result = original(argv, **kwargs)
            if argv[2].endswith("/logs"):
                result.stdout = result.stdout.replace(
                    "FAILED tests/test_api.py::test_setup", "ERROR tests/test_api.py::test_setup"
                )
            return result

        return run

    refresh(store, ledger, recorded(900, 1))
    refresh(store, ledger, recorded(901, 2), NOW * 2)
    assert len(ledger.added) == 2
    assert "tests/test_api.py::test_body" in ledger.added[0][1]["description"]
    assert "tests/test_api.py::test_setup" in ledger.added[1][1]["description"]


def test_an_independent_failed_step_and_failed_tests_share_their_job_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    recorded = recorded_test_failure(900, [("3.12", 2)], missing=False)

    def run(argv, **kwargs):
        result = recorded(argv, **kwargs)
        if "/jobs?" in argv[2]:
            jobs = [json.loads(line) for line in result.stdout.splitlines()]
            jobs[0]["steps"] = [*jobs[0]["steps"], {"name": "Upload durations", "conclusion": "failure"}]
            result.stdout = "\n".join(json.dumps(job) for job in jobs)
        return result

    refresh(store, ledger, run)
    assert len(ledger.added) == 1
    assert (
        "tests/test_ci_pull_request_api.py::test_no_script_a_step_runs_calls_the_api"
        in ledger.added[0][1]["description"]
    )
    assert "Upload durations" in ledger.added[0][1]["description"]


def test_a_held_test_cause_does_not_cover_a_different_failed_job(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, recorded_test_failure(900, [("3.11", 1), ("3.12", 2)]))
    refresh(store, ledger, recorded_test_failure(901, [("3.12", 5)], missing=False), NOW * 2)
    assert len(ledger.added) == 4


@pytest.mark.parametrize("sonar", ["sonar", "sonar (3.12)"])
def test_both_failed_sonar_coverage_steps_keep_one_sonar_job_fixer(store: RedisStore, sonar: str) -> None:
    ledger = Ledger()
    steps = [
        {"name": "Set up job", "conclusion": "success"},
        {"name": "Wait for the coverage merge", "conclusion": "failure"},
        {"name": "Hold the Delivery L2 conditions", "conclusion": "failure"},
    ]
    messages = ["Process completed with exit code 2.", "Missing coverage for shard 2"]
    refresh(store, ledger, recorded_test_failure(900, [("3.12", 2)], messages=messages, steps=steps, sonar=sonar))
    assert len(ledger.added) == 2
    assert (
        "Its cause: Wait for the coverage merge; Hold the Delivery L2 conditions; Process completed with exit code 2.; Missing coverage for shard 2."
        in ledger.added[0][1]["description"]
    )


BESIDE_RED = [{"name": "Name the lost lines beside the red shards", "conclusion": "failure"}]
UNPROVEN = "No lost line is proven beside the red shards 2 and 14 lines are not judged."


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_ratchet_that_proved_no_lost_line_keeps_its_job_fixer(store: RedisStore) -> None:
    ledger = Ledger()
    failure = recorded_test_failure(900, [("3.12", 2)], messages=[UNPROVEN], steps=BESIDE_RED, sonar="coverage-ratchet")
    refresh(store, ledger, failure)
    assert len(ledger.added) == 2
    assert "in the job coverage-ratchet at commit" in ledger.added[0][1]["description"]
    assert UNPROVEN in ledger.added[0][1]["description"]


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
@pytest.mark.parametrize(
    ("messages", "steps"),
    [
        (["1 lines the base ran are no longer run by any head test; see the coverage-ratchet report."], BESIDE_RED),
        ([UNPROVEN.replace("shards 2", "shards 2, 7")], BESIDE_RED),
        ([UNPROVEN], [*BESIDE_RED, {"name": "Install coverage", "conclusion": "failure"}]),
    ],
    ids=["named-line", "other-shard", "other-step"],
)
def test_a_ratchet_that_names_a_lost_line_beside_a_failed_test_files_its_own_fixer(
    store: RedisStore, messages: list[str], steps: list[dict[str, str]]
) -> None:
    ledger = Ledger()
    failure = recorded_test_failure(900, [("3.12", 2)], messages=messages, steps=steps, sonar="coverage-ratchet")
    refresh(store, ledger, failure)
    titles = [fields["title"] for _, fields, _ in ledger.added]
    assert len(titles) == 2 and "Promotion red: coverage-ratchet" in titles


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_ratchet_that_proved_no_lost_line_joins_the_outage_of_its_lost_shard() -> None:
    assert promotion_watch.starves(("coverage-ratchet", f"coverage-ratchet: {UNPROVEN}"), True)


@pytest.mark.parametrize(
    "sonar,steps",
    [
        ("sonar", [{"name": "Upload coverage", "conclusion": "failure"}]),
        ("sonar report", [{"name": "Wait for the coverage merge", "conclusion": "failure"}]),
    ],
)
def test_missing_coverage_does_not_hide_a_different_sonar_step_or_job(store, sonar, steps):
    ledger = Ledger()
    refresh(store, ledger, recorded_test_failure(900, [("3.12", 2)], steps=steps, sonar=sonar))
    assert len(ledger.added) == 2


@pytest.mark.parametrize(
    "name,steps",
    [
        ("unit smoke (3.12, 1)", FAILED_TESTS),
        (
            "unit (3.12, 1)",
            [{"name": "Run tests", "conclusion": "success"}, {"name": "Upload durations", "conclusion": "failure"}],
        ),
    ],
)
def test_only_an_actual_failed_unit_test_step_reads_pytest_failure_logs(store, name, steps):
    ledger = Ledger()
    recorded = recorded_test_failure(900, [("3.12", 1)], missing=False)

    def run(argv, **kwargs):
        assert not argv[2].endswith("/logs")
        result = recorded(argv, **kwargs)
        if "/jobs?" in argv[2]:
            job = json.loads(result.stdout)
            job.update(name=name, steps=steps)
            result.stdout = json.dumps(job)
        return result

    refresh(store, ledger, run)
    assert len(ledger.added) == 1
    assert f"failed in the job {name}" in ledger.added[0][1]["description"]


def test_unit_progress_lines_without_a_summary_still_name_the_failed_test(store: RedisStore) -> None:
    ledger = Ledger()
    recorded = recorded_test_failure(900, [("3.12", 1)], missing=False)

    def run(argv, **kwargs):
        if argv[2].endswith("/logs"):
            return subprocess.CompletedProcess(
                argv, 0, "[gw0] FAILED tests/test_api.py::test_rule\nworker exited\n", ""
            )
        return recorded(argv, **kwargs)

    refresh(store, ledger, run)
    assert len(ledger.added) == 1
    assert "tests/test_api.py::test_rule" in ledger.added[0][1]["description"]
    assert "in the job unit (3.12, 1) at commit" in ledger.added[0][1]["description"]


def test_multiple_matching_coverage_consumers_keep_their_job_fixers(store: RedisStore) -> None:
    ledger = Ledger()
    recorded = recorded_test_failure(900, [("3.12", 1)])

    def run(argv, **kwargs):
        result = recorded(argv, **kwargs)
        if "/jobs?" in argv[2]:
            jobs = [json.loads(line) for line in result.stdout.splitlines()]
            jobs.append({**jobs[-1], "name": "sonar (3.12)"})
            result.stdout = "\n".join(json.dumps(job) for job in jobs)
        return result

    refresh(store, ledger, run)
    assert len(ledger.added) == 3
    assert {fields["title"] for _, fields, _ in ledger.added} == {
        "Promotion red: sonar",
        "Promotion red: sonar (3.12)",
        "Promotion red: unit (3.12, 1)",
    }
    assert "consequences: sonar:" in outage_alert(ledger)


def test_a_controller_without_the_workstation_checkout_still_files_fixer_tasks(
    store: RedisStore, tmp_path: Path
) -> None:
    missing = str(tmp_path / "workstation" / "agentihooks")
    config: Any = SimpleNamespace(repo=missing, repo_origin="github.com/o/r")
    recorded = gh([RED], JOBS)
    kwargs_seen: list[dict[str, Any]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        kwargs_seen.append(kwargs)
        if "cwd" in kwargs and not os.path.isdir(kwargs["cwd"]):
            raise FileNotFoundError(2, "No such file or directory", kwargs["cwd"])
        return recorded(argv, **kwargs)

    ledger: Any = Ledger()
    actions = promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), NOW, run)
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-900-0", "promo-900-1"]
    assert "filed promo-900-0 for the failed dev job helm-kind" in actions
    assert kwargs_seen and all("cwd" not in kwargs for kwargs in kwargs_seen)
    assert {kwargs["env"]["GH_REPO"] for kwargs in kwargs_seen} == {"o/r"}


PROMOTED_BESIDE_RED = [
    {"name": "Promotion ready", "conclusion": "success"},
    {"name": "tick-pattern-tree", "conclusion": "failure"},
    {"name": "Gate — Required", "conclusion": "failure"},
    {"name": "promote", "conclusion": "success"},
]


def test_a_red_check_beside_a_finished_promotion_still_files_its_fixer_and_closes_nothing(store: RedisStore) -> None:
    ledger = Ledger()
    refresh(store, ledger, gh([RED], PROMOTED_BESIDE_RED))
    assert [fields["title"] for _, fields, _ in ledger.added] == ["Promotion red: tick-pattern-tree"]
    assert [source for _, source, _ in ledger.raised] == ["promotion"]
    assert ledger.closed == []


@pytest.mark.feature("master-release-item")
def test_a_green_promotion_tells_the_master_once_to_check_the_release_rollout(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release_wait, "lookup", lambda config: (["v2.17.900", "v2.17.901"], ""))
    config: Any = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    ledger: Any = Ledger(
        [{"id": "promo-900-0", "title": "Promotion red: helm-kind", "state": "open"}],
        [{"id": "al-1", "source": "promotion", "text": "red", "state": "open"}],
    )
    store.redis.set(promotion_watch.key(SLUG, "seen"), 900)
    actions = promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), NOW, gh([GREEN]))
    assert ledger.closed == [(SLUG, "al-1", "Dev gate run 901 of Tests passed.")]
    assert actions[-1] == "told the master to check the rollout of v2.17.901"
    item = (
        "Release v2.17.901 is out from dev gate run 901 of Tests: https://github.com/o/r/actions/runs/901. "
        "Check that the hub, controller and hive images rolled out to v2.17.901."
    )
    assert master_items(store) == [item]
    later = NOW + promotion_watch.REFRESH_MS
    assert promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), later, gh([GREEN])) == []
    newer = gh([{**GREEN, "id": 902}])
    assert promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), later * 2, newer) == []
    assert master_items(store) == [item]


@pytest.mark.feature("master-release-item")
def test_a_green_promotion_with_no_red_before_it_still_tells_the_master_of_its_release(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release_wait, "lookup", lambda config: (["v2.17.901"], ""))
    config: Any = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    ledger: Any = Ledger()
    actions = promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), NOW, gh([GREEN]))
    assert ledger.closed == [] and actions == ["told the master to check the rollout of v2.17.901"]
    assert len(master_items(store)) == 1


UNTAKEN_RUNS = "repos/{owner}/{repo}/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&per_page=100"
MINUTE = 60_000
UNTAKEN_CHECK_MS = 10 * MINUTE


def stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def lane_run(
    run_id: int, status: str, conclusion: str | None, age_minutes: int, started_minutes: int | None = None
) -> dict[str, Any]:
    return {
        "id": run_id,
        "status": status,
        "conclusion": conclusion,
        "head_sha": SHA,
        "html_url": f"https://github.com/o/r/actions/runs/{run_id}",
        "created_at": stamp(NOW - age_minutes * MINUTE),
        "run_started_at": stamp(NOW - (age_minutes if started_minutes is None else started_minutes) * MINUTE),
    }


def lane_job(
    job_id: int, name: str, status: str, conclusion: str | None, runner: str | None, queued: int, ended: int | None
) -> dict[str, Any]:
    return {
        "id": job_id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "runner_name": runner,
        "labels": ["anton-oss"],
        "created_at": stamp(NOW - queued * MINUTE),
        "completed_at": None if ended is None else stamp(NOW - ended * MINUTE),
    }


def lanes(
    runs: list[dict[str, Any]], jobs_by_run: dict[int, list[dict[str, Any]]], calls: list[str]
) -> Callable[..., subprocess.CompletedProcess[str]]:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        endpoint = argv[2]
        calls.append(endpoint)
        if endpoint == UNTAKEN_RUNS:
            body = runs
        elif "/jobs" in endpoint:
            body = jobs_by_run[int(endpoint.split("/runs/")[1].split("/")[0])]
        else:
            body = [GREEN]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(item) for item in body), "")

    return run


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_a_cancelled_run_whose_job_no_runner_took_files_one_urgent_ci_task_naming_job_and_label(
    store: RedisStore,
) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    jobs = [
        lane_job(7001, "sonar", "completed", "cancelled", None, 180, 60),
        lane_job(7002, "lint", "completed", "success", "anton-oss-light-runner", 180, 170),
        lane_job(7003, "smoke", "completed", "skipped", None, 180, 60),
    ]
    calls: list[str] = []
    ledger: Any = Ledger()
    actions = refresh(store, ledger, lanes([lane_run(950, "completed", "cancelled", 180)], {950: jobs}, calls))
    url = "https://github.com/o/r/actions/runs/950"
    why = "no runner with the label anton-oss took it in 120 minutes"
    assert [fields for _, fields, _ in ledger.added] == [
        {
            "task": "promo-950-7001",
            "title": "Promotion red: sonar",
            "lane": "ci",
            "kind": "ci",
            "rank": "urgent",
            "description": (
                f"The dev gate run 950 of Tests failed in the job sonar at commit {SHA}: {url}. Its cause: {why}. "
                "Fix it on dev in a commit that names this task and adds or changes a test for it; the swarm closes this "
                "task when a later dev gate run passes."
            ),
            "not_duplicate": NOT_DUPLICATE,
            "contract": {"regression": "yes"},
        }
    ]
    assert ledger.raised == [
        (SLUG, "promotion", f"Dev promotion is red: gate run 950 at commit {SHA} failed in sonar: {why}. {url}")
    ]
    assert actions == [
        "filed promo-950-7001 for the failed dev job sonar",
        "raised the promotion alert for dev gate run 950",
        "told the master about the new promotion causes of dev gate run 950",
    ]


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_an_unfinished_run_with_a_job_queued_past_the_window_files_once_while_its_task_is_open(
    store: RedisStore,
) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    runs = [lane_run(960, "in_progress", None, 120)]
    jobs = {960: [lane_job(8001, "refresh-durations", "queued", None, None, 90, None)]}
    ledger: Any = Ledger()
    refresh(store, ledger, lanes(runs, jobs, []))
    assert [(fields["task"], fields["title"]) for _, fields, _ in ledger.added] == [
        ("promo-960-8001", "Promotion red: refresh-durations")
    ]
    assert "no runner with the label anton-oss took it in 90 minutes" in ledger.added[0][1]["description"]
    later = NOW + UNTAKEN_CHECK_MS
    assert refresh(store, ledger, lanes(runs, jobs, []), later) == []
    assert len(ledger.added) == 1 and len(ledger.raised) == 1


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_a_short_wait_a_job_with_a_runner_and_a_young_run_file_nothing_and_read_no_young_jobs(
    store: RedisStore,
) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    runs = [lane_run(971, "queued", None, 30), lane_run(970, "in_progress", None, 120)]
    jobs = {
        970: [
            lane_job(9001, "sonar", "queued", None, None, 30, None),
            lane_job(9002, "unit (3.12, 1)", "in_progress", None, "anton-oss-runner", 110, None),
        ]
    }
    calls: list[str] = []
    ledger: Any = Ledger()
    assert refresh(store, ledger, lanes(runs, jobs, calls)) == []
    assert [endpoint for endpoint in calls if "/jobs" in endpoint] == [
        "repos/{owner}/{repo}/actions/runs/970/jobs?per_page=50"
    ]
    assert ledger.added == [] and ledger.raised == []


@pytest.mark.feature("gate-readers-know-reservation")
@pytest.mark.parametrize(("started", "filed_tasks"), [(59, []), (60, ["promo-981-9101"])])
def test_the_untaken_watch_counts_the_hour_from_the_start_of_the_gate_not_from_its_creation(
    store: RedisStore, started: int, filed_tasks: list[str]
) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    runs = [lane_run(981, "in_progress", None, 300, started)]
    jobs = {981: [lane_job(9101, "sonar", "queued", None, None, 300, None)]}
    ledger: Any = Ledger()
    refresh(store, ledger, lanes(runs, jobs, []))
    assert [fields["task"] for _, fields, _ in ledger.added] == filed_tasks


@pytest.mark.feature("gate-readers-know-reservation")
@pytest.mark.parametrize(("query", "field"), [("UNTAKEN_RUNS_JQ", "run_started_at"), ("NEWER_JQ", "conclusion")])
def test_the_gate_listings_carry_the_field_that_tells_a_skipped_first_attempt(query: str, field: str) -> None:
    listed = json.dumps({"workflow_runs": [lane_run(982, "completed", "skipped", 300, 20)]})
    argv = ["jq", "-r", getattr(promotion_watch, query)]
    row = json.loads(subprocess.run(argv, input=listed, capture_output=True, text=True, check=True).stdout)
    assert row[field] == lane_run(982, "completed", "skipped", 300, 20)[field]


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_a_cancelled_run_already_inspected_is_not_read_again(store: RedisStore) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    runs = [lane_run(980, "completed", "cancelled", 400)]
    calls: list[str] = []
    refresh(store, Ledger(), lanes(runs, {980: []}, calls))
    refresh(store, Ledger(), lanes(runs, {980: []}, calls), NOW + UNTAKEN_CHECK_MS)
    assert [endpoint for endpoint in calls if "/jobs" in endpoint] == [
        "repos/{owner}/{repo}/actions/runs/980/jobs?per_page=50"
    ]
    assert calls.count(UNTAKEN_RUNS) == 2


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_a_covered_newer_run_does_not_hide_an_older_cancelled_run_no_runner_took(store: RedisStore) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    runs = [lane_run(991, "in_progress", None, 120), lane_run(990, "completed", "cancelled", 300)]
    jobs = {
        991: [lane_job(9101, "sonar", "queued", None, None, 100, None)],
        990: [lane_job(9001, "helm-kind", "completed", "cancelled", None, 300, 200)],
    }
    ledger: Any = Ledger(
        tasks=[{"id": "promo-991-9101", "title": "Promotion red: sonar", "state": "open"}],
        alerts=[{"id": "al-0", "source": "promotion", "text": "Dev promotion is red: gate run 991", "state": "open"}],
    )
    refresh(store, ledger, lanes(runs, jobs, []))
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-990-9001"]


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_the_untaken_pass_keeps_its_own_window_and_skips_a_tick_where_a_red_run_filed(store: RedisStore) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    calls: list[str] = []
    refresh(store, Ledger(), lanes([], {}, calls))
    refresh(store, Ledger(), lanes([], {}, calls), NOW + UNTAKEN_CHECK_MS - 1)
    assert calls.count(UNTAKEN_RUNS) == 1
    fresh: list[tuple[list[str], dict[str, Any]]] = []
    store.redis.delete(
        promotion_watch.key(SLUG, "seen"),
        promotion_watch.key(SLUG, "untaken-checked"),
        promotion_owner.key("/repo"),
    )
    ledger: Any = Ledger()
    refresh(store, ledger, gh([RED], JOBS, fresh), NOW * 2)
    assert ledger.added and all(promotion_watch.UNTAKEN_RUNS_JQ not in argv for argv, _ in fresh)


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_the_first_untaken_read_happens_once_ten_minutes_have_passed_since_zero(store: RedisStore) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    calls: list[str] = []
    refresh(store, Ledger(), lanes([], {}, calls), UNTAKEN_CHECK_MS)
    assert calls.count(UNTAKEN_RUNS) == 1


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_the_untaken_pass_reads_through_the_swarm_origin_prunes_stale_marks_and_files_a_run_one_window_old(
    store: RedisStore,
) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    read = promotion_watch.key(SLUG, "untaken-read")
    store.redis.sadd(read, "111")
    job = {**lane_job(7101, "sonar", "completed", "cancelled", None, 60, 0), "labels": ["anton-oss", "anton-batch"]}
    runs = [lane_run(996, "completed", "success", 200), lane_run(995, "completed", "cancelled", 60)]
    fake = lanes(runs, {995: [job]}, [])
    seen: list[tuple[list[str], dict[str, Any]]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append((argv, kwargs))
        return fake(argv, **kwargs)

    ledger: Any = Ledger()
    config: Any = SimpleNamespace(repo="/repo", repo_origin="github.com/o/r")
    promotion_watch.refresh(SLUG, config, store, ledger, ledger.doc(), NOW, run)
    jobs_url = "repos/{owner}/{repo}/actions/runs/995/jobs?per_page=50"
    assert [
        (argv[2], "--paginate" in argv, argv[argv.index("--jq") + 1], kwargs.get("env", {}).get("GH_REPO"))
        for argv, kwargs in seen
        if argv[2] == UNTAKEN_RUNS or "/jobs" in argv[2]
    ] == [
        (UNTAKEN_RUNS, False, promotion_watch.UNTAKEN_RUNS_JQ, "o/r"),
        (jobs_url, True, promotion_watch.UNTAKEN_JOBS_JQ, "o/r"),
    ]
    assert store.redis.smembers(read) == {"995"}
    assert [fields["task"] for _, fields, _ in ledger.added] == ["promo-995-7101"]
    assert "no runner with the label anton-oss, anton-batch took it in 60 minutes" in ledger.added[0][1]["description"]


@pytest.mark.feature("promotion-untaken-job-files-fixer")
def test_a_cancelled_job_a_runner_had_taken_files_nothing(store: RedisStore) -> None:
    store.redis.set(promotion_watch.key(SLUG, "seen"), 901)
    runs = [lane_run(997, "completed", "cancelled", 180)]
    jobs = {997: [lane_job(7201, "sonar", "completed", "cancelled", "anton-oss-batch-runner", 180, 60)]}
    ledger: Any = Ledger()
    assert refresh(store, ledger, lanes(runs, jobs, [])) == []
    assert ledger.added == [] and ledger.raised == []


QUOTED_TIMEOUT = "The action 'Run tests' has timed out after 12 minutes.\\n"
QUOTED_LOSS = "The runner has lost communication with the server.\\nAssertionError: wrong] "
QUOTED_ANNOTATIONS = [
    f"{QUOTED_TIMEOUT}1 failed, 40 passed] ",
    f"{QUOTED_TIMEOUT}##[error]Process completed with exit code 1.] ",
    f"{QUOTED_TIMEOUT}1 failed, 40 passed] ",
    f"{QUOTED_TIMEOUT}##[error]Process completed with exit code 1.] ",
    f"{QUOTED_TIMEOUT}FAILED tests/test_rule.py::test_rule] ",
    QUOTED_LOSS,
    QUOTED_LOSS,
    f"{QUOTED_TIMEOUT}FAILED tests/test_rule.py::test_rule] ",
    "Process completed with exit code 1.] ",
    "Process completed with exit code 1.] ",
]
ROLE_TEST = "tests/test_package_role_skills.py::test_every_role_skill_command_parses"
QUEUE_TEST = "tests/swarm/test_queue_exit.py::test_executed_cancelled_jobs_cannot_hide_assertion_failures"
QUOTING_LOG = f"""2026-12-23T15:10:26.5292256Z ##[error]{QUOTED_TIMEOUT}FAILED tests/test_rule.py::test_rule]\x20
2026-12-23T15:10:26.5405981Z ##[error]{QUOTED_LOSS}
2026-12-23T15:10:27.5469980Z {QUEUE_TEST}[FAILED tests/test_rule.py::test_rule-failure]\x20
2026-12-23T15:10:27.5895617Z [gw2] [ 64%] PASSED {QUEUE_TEST}[FAILED tests/test_rule.py::test_rule-failure]\x20
"""
TIMED_OUT_LOG = f"""2026-12-23T15:08:50.5136284Z [gw3] [  9%] FAILED {ROLE_TEST}[engineer]\x20
{QUOTING_LOG}2026-12-23T15:16:12.6806593Z ##[error]The action 'Run tests' has timed out after 12 minutes.
"""
FINISHED_LOG = f"""{QUOTING_LOG}2026-12-23T15:11:12.3487093Z FAILED {ROLE_TEST}[engineer] - SystemExit: 2
2026-12-23T15:11:12.3487580Z FAILED {ROLE_TEST}[cicd] - SystemExit: 2
2026-12-23T15:11:12.3493391Z = 2 failed, 4470 passed, 4 skipped, 2 warnings, 20 subtests passed, 4 rerun in 321.16s (0:05:21) =
2026-12-23T15:11:12.6806593Z ##[error]Process completed with exit code 1.
"""


def quoting_run(
    log: str | None, conclusion: str | None = "failure", protected: bool = False
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Answer as GitHub did for the shard whose annotations quote an outage; a log of None is refused."""
    step = ci_jobs.CARRIER_STEP if protected else "Run tests"
    base = outage_run([("unit (3.12, 9)", [*RAN[:1], {"name": step, "conclusion": conclusion}], QUOTED_ANNOTATIONS)])

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[2].endswith("/logs"):
            if log is None:
                raise LOG_GONE
            return subprocess.CompletedProcess(argv, 0, log, "")
        if argv[2].endswith("/actions/runs/900"):
            called = {"referenced_workflows": [{"path": ci_jobs.EXECUTOR, "ref": ci_jobs.EXECUTOR_REF}]}
            return subprocess.CompletedProcess(argv, 0, json.dumps(called), "")
        result = base(argv, **kwargs)
        if "/jobs?" in argv[2]:
            shard, gate = [json.loads(line) for line in result.stdout.splitlines()]
            shard["id"] = 158691001988
            rows = [shard, gate]
            if protected:
                admission = {"name": f"{shard['name']} / admission", "conclusion": "success", "steps": []}
                rows = [admission, {**shard, "name": f"{shard['name']} / execute"}, gate]
            result.stdout = "\n".join(json.dumps(row) for row in rows)
        return result

    return run


@pytest.mark.feature("promotion-red-test-quoting-outage")
@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize(
    ("log", "failed"),
    [(FINISHED_LOG, ["cicd", "engineer"]), (TIMED_OUT_LOG, ["engineer"])],
    ids=["finished", "step-timed-out"],
)
def test_a_red_shard_whose_annotations_quote_an_outage_keeps_one_job_fixer(
    store: RedisStore, log: str, failed: list[str], protected: bool
) -> None:
    ledger = Ledger()
    refresh(store, ledger, quoting_run(log, protected=protected))
    assert len(ledger.added) == 1
    description = ledger.added[0][1]["description"]
    assert "in the job unit (3.12, 9) at commit" in description
    assert all(f"{ROLE_TEST}[{role}]" in description for role in failed)
    assert "infrastructure outage" not in outage_alert(ledger)


@pytest.mark.feature("promotion-red-test-quoting-outage")
@pytest.mark.parametrize(
    ("log", "conclusion", "passes"),
    [(QUOTING_LOG, "failure", 1), (None, "failure", 3), (None, None, 1), (None, "cancelled", 1)],
    ids=["log-names-no-failed-test", "log-is-gone", "step-never-finished", "step-cancelled"],
)
def test_a_lost_runner_with_no_failed_test_stays_an_outage(
    store: RedisStore, log: str | None, conclusion: str | None, passes: int
) -> None:
    ledger = Ledger()
    run = quoting_run(log, conclusion)
    for n in range(passes):
        assert ledger.raised == []
        refresh(store, ledger, run, NOW + n * WINDOW)
    assert len(ledger.added) == 1
    assert "the jobs unit (3.12, 9) failed on CI infrastructure" in outage_alert(ledger)
