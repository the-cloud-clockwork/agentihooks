"""A task nobody marked as a fix closes only on a fresh session check when its landing changed what a session shows."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import cli, done_gate, fresh_proof, merge_queue, ready
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger, ledger_tasks
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import judge, turn

_fixture = env
REPO = "the-cloud-clockwork/agentihooks"
SHA = "a" * 40
EARLIER = "b" * 40
COMMIT = f"https://github.com/{REPO}/commit/{SHA}"
PULL = f"https://github.com/{REPO}/pull/9"
ELSEWHERE = "https://github.com/o/r/pull/9"
CODE = "scripts/swarm/idle.py"
CHART = "deploy/helm/agentihooks-swarm"
CHART_CI = f"{CHART}/ci/kind-smoke.sh"
TEXT = (
    "docs/pillars/swarm.md",
    "README.md",
    "changelog.d/t1.fixed.md",
    "feature-map.d/a.json",
    "tests/swarm/test_x.py",
    ".semgrep/features/probe.yml",
    ".semgrep-guards/floors.json",
    ".semgrep-incidents/probe.py",
    "test-retirements/a.json",
    "mutation-clearances/a.json",
)
CHECK = "fresh-receipt-rule"
NAMED = "registered fresh session check"


class GitHub:
    def __init__(self) -> None:
        self.files: dict[str, list[dict[str, str]]] = {}
        self.history: list[dict[str, Any]] = []
        self.reads: list[str] = []
        self.gone = False

    def landed(self, ref: str, *names: str) -> None:
        self.files[ref] = [{"filename": name} for name in names]

    def rest(self, path: str, run: Any) -> Any:
        self.reads.append(path)
        if self.gone:
            raise SwarmError("gh: timed out")
        resource, _, query = path.partition("?")
        if "/git/trees/" in resource:
            return {"tree": [], "truncated": False}
        page = int(query.rpartition("page=")[2])
        if resource.endswith("/commits"):
            return self.history[(page - 1) * 100 : page * 100]
        parts = resource.split("/")
        rows = self.files[parts[4]][(page - 1) * 100 : page * 100]
        return {"files": rows} if parts[3] == "commits" else rows


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    found = GitHub()
    monkeypatch.setattr(merge_queue, "rest", found.rest)
    return found


@pytest.fixture
def seated(env: Any, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    store, rows, _ = env
    run("sw", "create", "--repo", "/repo")
    seat_agent(store, rows, SLUG, "t1")
    seat_agent(store, rows, SLUG, "t2")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")

    def landed(url: str) -> str:
        return "Land t1"

    monkeypatch.setattr(cli.ledger_events, "landed", landed)
    return env


def prove(redis: Any, url: str) -> None:
    receipt = {"passed": True, "check": CHECK, "pr_url": url, "started_ms": 2, "published_ms": 1}
    redis.hset(fresh_proof.RECEIPTS, f"{SLUG}/t1", json.dumps(receipt))


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_done_refuses_an_unmarked_task_whose_landing_changed_what_a_session_shows(
    seated: Any, github: GitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.landed("9", *TEXT, CODE)
    capsys.readouterr()
    assert run("sw", "done", "--pr", PULL) == 1
    refusal = capsys.readouterr().err
    assert NAMED in refusal and CODE in refusal and PULL in refusal
    assert f"set {fresh_proof.FIELD}=" in refusal and "agentihooks ledger fresh-checks" in refusal
    assert seated[1].rows["t1"]["state"] == "claimed"


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(("flag", "url", "ref"), [("--commit", COMMIT, SHA), ("--pr", PULL, "9")])
def test_done_closes_an_unmarked_task_that_landed_only_text_and_tests(
    seated: Any, github: GitHub, flag: str, url: str, ref: str
) -> None:
    github.landed(ref, *TEXT)
    assert run("sw", "done", flag, url) == 0
    assert seated[1].rows["t1"]["state"] == "done"


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize("beside", [f"{CHART}/templates/controller.yaml", f"{CHART}/values.yaml", CODE])
def test_done_closes_a_landing_of_only_a_chart_ci_script_and_refuses_one_mixed_with_what_runs(
    seated: Any, github: GitHub, beside: str
) -> None:
    github.landed(SHA, *TEXT, CHART_CI, beside)
    refusal = fresh_proof.unmarked({"id": "t1", "pr_url": COMMIT})
    assert beside in refusal and CHART_CI not in refusal
    github.landed(SHA, *TEXT, CHART_CI)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert seated[1].rows["t1"]["state"] == "done"


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(
    "beside",
    [
        CODE,
        "hooks/hook_manager.py",
        "profiles/_base/settings.base.json",
        "profiles/package/rules/durability.md",
        "profiles/package/skills/pages/SKILL.md",
    ],
)
def test_done_closes_a_landing_of_only_mutant_rulings_and_refuses_one_mixed_with_what_a_session_loads(
    seated: Any, github: GitHub, beside: str
) -> None:
    ruling = "mutation-clearances/a.json"
    github.landed(SHA, ruling, beside)
    refusal = fresh_proof.unmarked({"id": "t1", "pr_url": COMMIT})
    assert beside in refusal and ruling not in refusal
    github.landed(SHA, ruling)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert seated[1].rows["t1"]["state"] == "done"


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(
    ("message", "state"), [("Repair the idle read; task t1", "open"), ("Repair it; task t10", "done")]
)
def test_done_judges_a_direct_landing_with_the_earlier_commits_that_name_the_task(
    seated: Any, github: GitHub, message: str, state: str
) -> None:
    github.landed(SHA, "tests/swarm/test_x.py")
    github.landed(EARLIER, CODE)
    github.history = [
        {"sha": SHA, "commit": {"message": "Test it; task t1"}},
        *({"sha": f"{n:040x}", "commit": {"message": "Work of others; task t2"}} for n in range(150)),
        {"sha": EARLIER, "commit": {"message": message}},
    ]
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert seated[1].rows["t1"]["state"] == state


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(
    ("message", "state"),
    [
        ("Type the server; task doc-fast-dev-checks, refs #42", "done"),
        ("Repair the idle read, refs #42", "open"),
        ("Repair the idle read; task t1, refs #42", "open"),
        ("Repair the idle read; task t2, task t1, refs #42", "open"),
    ],
)
def test_done_leaves_out_an_earlier_commit_of_another_task_that_names_the_same_issue(
    seated: Any, github: GitHub, message: str, state: str
) -> None:
    seated[1].rows["t1"]["issue_url"] = f"https://github.com/{REPO}/issues/42"
    github.landed(SHA, "tests/swarm/test_x.py")
    github.landed(EARLIER, CODE)
    github.landed("c" * 40, "tests/swarm/test_y.py")
    github.history = [
        {"sha": SHA, "commit": {"message": "Test it; task t1, refs #42"}},
        {"sha": "c" * 40, "commit": {"message": "Test it first; task t1, refs #42"}},
        {"sha": EARLIER, "commit": {"message": message}},
    ]
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert seated[1].rows["t1"]["state"] == state


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_done_on_a_marked_direct_landing_leaves_the_check_to_the_ledger_and_hands_it_the_commit(
    seated: Any, github: GitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, rows, _ = seated
    rows.rows["t1"][fresh_proof.FIELD] = CHECK
    judge(store, rows, monkeypatch)
    monkeypatch.setattr(fresh_proof, "_read", lambda path: {"files": [{"filename": "scripts/product.py"}]})

    def require_landed(*args: Any) -> str:
        pytest.fail("a hive worker may not write the pending record")

    monkeypatch.setattr(fresh_proof, "require_landed", require_landed)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["awaiting"] == fresh_proof.FRESH
    assert json.loads(store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1"))["pr_url"] == COMMIT
    prove(store.redis, COMMIT)
    assert "a fresh session showed its fix" in turn(store, rows)[0]
    assert (rows.rows["t1"]["state"], rows.rows["t1"]["pr_url"]) == ("done", COMMIT)
    assert github.reads == []


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_done_refuses_while_github_does_not_show_the_landing(
    seated: Any, github: GitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.gone = True
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 1
    assert f"could not read what {COMMIT} changed on GitHub" in capsys.readouterr().err
    assert seated[1].rows["t1"]["state"] == "claimed"


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_the_merge_pass_holds_an_unmarked_visible_landing_until_a_fresh_session_shows_it(
    env: Any,  # noqa: F811
    github: GitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def settle(url: str, finished: list[str], view: Any) -> list[str]:
        return []

    monkeypatch.setattr(ready.linked_issues, "settle", settle)
    store, rows, _ = env
    row = rows.rows["t1"]
    row.update({"state": "pr", "pr_url": PULL, "awaiting": ""})

    def view(url: str) -> PullRequest:
        return PullRequest("MERGED", 1, 1, False)

    def turn() -> list[str]:
        return ready.merge_pass(ready.Pass(store, SLUG, rows, view, view, 1), {"t1": dict(row)})

    github.gone = True
    assert "stays open" in turn()[0]
    assert (row["state"], row["awaiting"]) == ("pr", "")
    github.gone = False
    github.landed("9", CODE)
    assert NAMED in turn()[0]
    assert (row["state"], row["awaiting"]) == ("pr", fresh_proof.FRESH)
    assert [action.startswith("told ") for action in turn()] == [True]
    assert turn() == []
    row[fresh_proof.FIELD] = CHECK
    prove(store.redis, PULL)
    assert "a fresh session showed its fix" in turn()[0]
    assert row["state"] == "done"


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(
    ("url", "changed", "closes"), [(COMMIT, CODE, False), (COMMIT, TEXT[0], True), (ELSEWHERE, CODE, True)]
)
def test_a_direct_ledger_close_asks_the_same_before_it_writes(
    github: GitHub, monkeypatch: pytest.MonkeyPatch, url: str, changed: str, closes: bool
) -> None:
    github.landed(SHA, changed)
    sent: list[dict[str, Any]] = []

    def resource(slug: str, path: str) -> dict[str, Any]:
        return {"id": "t1", "state": "claimed"}

    def send(args: Any, kind: str, /, **fields: Any) -> None:
        sent.append(fields["fields"])

    monkeypatch.setattr(ledger, "resource", resource)
    monkeypatch.setattr(ledger, "send", send)
    words = ["--slug", SLUG, "--as", "slave@a1b2c3-0001", "task", "set", "t1", "state=done", f"pr_url={url}"]
    args = ledger.build_parser().parse_args(words)
    if closes:
        ledger.cmd_task(args)
    else:
        with pytest.raises(SystemExit, match=NAMED):
            ledger.cmd_task(args)
    assert sent == ([{"state": "done", "pr_url": url}] if closes else [])
    assert bool(github.reads) is (url == COMMIT)


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_the_ledger_write_reads_no_landing(github: GitHub) -> None:
    assert ledger_tasks.fresh_refusal(SLUG, {"id": "t1", "pr_url": COMMIT}) == ""
    assert github.reads == []


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_a_landing_in_a_loaded_bundle_is_judged_too(github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    github.landed("9", ".claude/skills/pages/SKILL.md")

    def roots(state: Any) -> list[tuple[str, Path]]:
        return [("root", Path("/bundle"))]

    def runtime(source: Path) -> fresh_proof.Runtime:
        return fresh_proof.Runtime("o/r", SHA, 1)

    task = {"id": "t1", "pr_url": ELSEWHERE}
    assert fresh_proof.unmarked(task) == ""
    monkeypatch.setattr(fresh_proof.profile_chain, "bundle_roots", roots)
    monkeypatch.setattr(fresh_proof, "runtime", runtime)
    assert NAMED in fresh_proof.unmarked(task)


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
def test_a_visible_file_on_a_later_page_or_behind_a_rename_is_found(github: GitHub) -> None:
    task = {"id": "t1", "pr_url": PULL}
    github.landed("9", *(f"docs/{n}.md" for n in range(100)), "hooks/hook_manager.py")
    assert "hooks/hook_manager.py" in fresh_proof.unmarked(task)
    github.files["9"] = [{"filename": "docs/old.py", "previous_filename": CODE}]
    assert CODE in fresh_proof.unmarked(task)


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(
    ("path", "seen"),
    [
        *((path, False) for path in TEXT),
        (".github/workflows/tests.yml", False),
        ("feature-map.json", False),
        ("profiles/package/skills/pages/tests/test_serve.py", False),
        ("scripts/hive/README.md", False),
        (CHART_CI, False),
        (f"{CHART}/templates/controller.yaml", True),
        (f"{CHART}/values.yaml", True),
        (f"{CHART}/Chart.yaml", True),
        ("profiles/package/templates/ci/promotion.yml", True),
        (CODE, True),
        ("scripts/ci_mutation/scope.py", True),
        ("mutation-cleared.txt", True),
        ("CLAUDE.md", True),
        ("profiles/package/rules/durability.md", True),
        ("profiles/_base/settings.base.json", True),
    ],
)
def test_only_files_a_session_shows_count_as_behaviour(path: str, seen: bool) -> None:
    assert done_gate.visible(path) is seen
