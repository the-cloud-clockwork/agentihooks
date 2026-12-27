import hashlib
import http.client
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from email.message import Message
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from scripts import ci_executor, ci_runner_trust
from scripts.ci_executor import authority, fixture
from tests.joined_server import JoinedServer

pytestmark = pytest.mark.unit

ACTORS = ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]"]
GUARD = (
    "github.event_name != 'pull_request_target' && "
    "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && "
    "contains(fromJSON(needs.runner-trust.outputs.actors), github.actor) && "
    "contains(fromJSON(needs.runner-trust.outputs.actors), github.triggering_actor) && "
    "(github.actor != fromJSON(needs.runner-trust.outputs.queue_actor) || github.event_name == 'merge_group' || "
    "(github.event_name == 'push' && github.ref == 'refs/heads/dev')) && "
    "(github.triggering_actor != fromJSON(needs.runner-trust.outputs.queue_actor) || github.event_name == 'merge_group' || "
    "(github.event_name == 'push' && github.ref == 'refs/heads/dev'))"
)


def workflow(runner="anton", guard=GUARD):
    return {
        "on": {"pull_request": {}, "push": {}, "workflow_dispatch": {}},
        "jobs": {
            "runner-trust": {
                "uses": "the-cloud-clockwork/agentihooks/.github/workflows/runner-trust.yml@dev",
            },
            "build": {"runs-on": runner, "needs": ["runner-trust"], "if": guard, "steps": []},
        },
    }


def test_safe_hosted_and_guarded_self_hosted_jobs_pass():
    workflows = {"build.yml": workflow(), "hosted.yaml": {"jobs": {"test": {"runs-on": "ubuntu-latest"}}}}
    assert ci_runner_trust.check(workflows, ACTORS) == []


@pytest.mark.parametrize(
    "runner",
    [
        "anton",
        "anton-light",
        "anton-batch",
        "self-hosted",
        ["linux", "self-hosted"],
        {"group": "private", "labels": "linux"},
        "${{ inputs.runner }}",
    ],
)
@pytest.mark.parametrize(
    "removed",
    [
        "github.event_name != 'pull_request_target'",
        "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository)",
        "contains(fromJSON(needs.runner-trust.outputs.actors), github.actor)",
        "contains(fromJSON(needs.runner-trust.outputs.actors), github.triggering_actor)",
    ],
)
def test_each_untrusted_admission_is_red(runner, removed):
    guard = GUARD.replace(removed + " && ", "").removesuffix(" && " + removed)
    problems = ci_runner_trust.check({"build.yml": workflow(runner, guard)}, ACTORS)
    assert any("build.yml/build" in problem and "runner trust" in problem for problem in problems)


@pytest.mark.parametrize(
    "guard",
    [
        GUARD + " || true",
        "false || " + GUARD,
        "'" + GUARD + "'",
        "contains('" + GUARD + "', github.actor)",
        "! (" + GUARD + ")",
    ],
)
def test_guard_text_cannot_be_used_to_bypass_admission(guard):
    assert ci_runner_trust.check({"build.yml": workflow(guard=guard)}, ACTORS)


@pytest.mark.parametrize("change", ["local", "head", "input", "missing", "no-need"])
def test_allowlist_must_come_from_protected_reusable_workflow(change):
    candidate = workflow()
    trust = candidate["jobs"]["runner-trust"]
    if change == "local":
        trust["uses"] = "./.github/workflows/runner-trust.yml"
    elif change == "head":
        trust["uses"] = trust["uses"].replace("@dev", "@head")
    elif change == "input":
        trust["with"] = {"actors": ACTORS + ["stranger"]}
    elif change == "missing":
        del candidate["jobs"]["runner-trust"]
    else:
        candidate["jobs"]["build"]["needs"] = []
    assert ci_runner_trust.check({"build.yml": candidate}, ACTORS)


def test_a_called_reference_that_names_no_workflow_path_is_red() -> None:
    called = {"on": {"push": {}}, "jobs": {"call": {"uses": "someone/shared@main"}}}
    assert ci_runner_trust.check({"release.yml": called}, ACTORS) == [
        "release.yml/call: runner trust requires protected actors, triggering actor, same repository and no target event"
    ]


def test_target_workflow_cannot_ever_allocate_a_private_runner():
    candidate = workflow()
    candidate["on"] = {"pull_request_target": {}}
    assert ci_runner_trust.check({"build.yml": candidate}, ACTORS)


def test_matrix_include_cannot_hide_a_private_runner():
    candidate = workflow("${{ matrix.runner }}", "true")
    candidate["jobs"]["build"]["strategy"] = {"matrix": {"runner": ["ubuntu-latest"], "include": [{"runner": "anton"}]}}
    assert ci_runner_trust.check({"build.yml": candidate}, ACTORS)


def test_base_allowlist_requires_exact_approved_identities():
    assert ci_runner_trust.validate_actors(ACTORS) == ACTORS
    with pytest.raises(ValueError, match="trusted actors"):
        ci_runner_trust.validate_actors(ACTORS + ["stranger"])


def test_actor_output_loads_the_protected_file(tmp_path, capsys):
    import json

    policy = tmp_path / ".github/workflows/trusted-actors.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps(ACTORS))
    assert ci_runner_trust.main(["--root", str(tmp_path), "--actors-output"]) == 0
    assert json.loads(capsys.readouterr().out.strip().removeprefix("actors=")) == ACTORS


def test_repository_workflows_are_graded():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert ci_runner_trust.main(["--root", str(root)]) == 0


@pytest.mark.feature("protected-execution-installed-candidate")
def test_the_installed_protected_executor_is_the_rendered_candidate() -> None:
    root = Path(__file__).resolve().parents[1]
    folder = root / ".github/workflows"
    text = (folder / ci_runner_trust.EXECUTOR_FILE).read_text()
    installed = yaml.safe_load(text)
    rendered = fixture.text({"name": "Protected execution", **ci_executor.candidate_contract()})
    assert text == rendered
    assert ci_executor.is_candidate(installed)
    workflows = {
        path.name: cast(dict[Any, Any], yaml.safe_load(path.read_text()) or {})
        for path in folder.iterdir()
        if path.suffix in (".yml", ".yaml")
    }
    assert ci_runner_trust.check(workflows, json.loads((root / ci_runner_trust.ACTORS).read_text())) == []


@pytest.mark.feature("runner-trust-home-lab-consumer-discovery")
def test_every_home_lab_consumer_is_discovered_and_none_passes_a_label_into_a_reusable_workflow() -> None:
    folder = Path(__file__).resolve().parents[1] / ".github/workflows"
    pools = ("anton-oss-light", "anton-oss-batch", "anton-oss-queue", "anton-oss")
    workflows = {path.name: yaml.safe_load(path.read_text()) or {} for path in folder.glob("*.y*ml")}
    jobs = [
        (f"{file}/{name}", job)
        for file, workflow in workflows.items()
        for name, job in (workflow.get("jobs") or {}).items()
    ]
    passed = {key: json.dumps(job.get("with") or {}) for key, job in jobs if "uses" in job}
    assert [
        key for key, text in passed.items() if any(f'"{pool}"' in text or f"'{pool}'" in text for pool in pools)
    ] == []
    consumers: dict[str, set[str]] = {}
    for key, job in jobs:
        named = {pool for pool in pools if "uses" not in job and f"'{pool}'" in str(job.get("runs-on", ""))}
        consumers.setdefault(key.partition("/")[0], set()).update(named)
    consumers = {file: named for file, named in consumers.items() if named}
    behind = {key.partition("/")[0] for key, job in jobs if job.get("uses") == ci_runner_trust.EXECUTOR_CALL}
    assert set().union(*consumers.values()) == set(pools) - {"anton-oss-queue"}
    assert [path.name for path in folder.glob("*.y*ml") if "anton-oss-queue" in path.read_text()] == []
    assert len(consumers) <= 34
    assert len(consumers.keys() | behind) >= 34


@pytest.mark.feature("runner-trust-home-lab-consumer-discovery")
def test_the_registry_accepts_the_writer_lock_without_the_queue_route() -> None:
    root, path = Path(ci_runner_trust.__file__).parents[1], ".github/workflows/writer-lock.yml"
    live = (root / path).read_bytes()
    plain = live.replace(b"(github.event_name == 'merge_group' && 'anton-oss-queue' || 'anton-oss')", b"'anton-oss'")
    assert b"anton-oss-queue" not in plain
    blob = hashlib.sha1(f"blob {len(plain)}\0".encode() + plain).hexdigest()
    accepted = json.loads((root / "tests/registry/FROZEN_GATES.json").read_text())[path]
    assert blob in accepted
    assert (root / "tests/registry/FROZEN_CANDIDATES" / blob).read_bytes() == plain


REPOSITORY = "the-cloud-clockwork/agentihooks"
COMMIT = "c" * 40
BASE = "b" * 40
QUEUE = "github-merge-queue[bot]"
QUEUE_REFS = f"repos/{REPOSITORY}/git/matching-refs/heads/gh-readonly-queue/dev/"
OUTSIDER = "Outsider 1 is not an organization member or a verified organization App"
APP = "agenticore-app[bot]"
TRUSTED: dict[str, tuple[int, object]] = {
    "orgs/the-cloud-clockwork/members/nestorcolt": (204, None),
    "users/agenticore-app%5Bbot%5D": (200, {"id": 265009420, "type": "Bot"}),
    "users/tcc-main-ci%5Bbot%5D": (200, {"id": 339839781, "type": "Bot"}),
}


def github(
    answers: dict[str, tuple[int, object]], seen: list[str] | None = None
) -> Callable[[str], tuple[int, object]]:
    def call(path: str) -> tuple[int, object]:
        if seen is not None:
            seen.append(path)
        return answers.get(path, (404, None))

    return call


def pull(number: int, author: str, head: str = REPOSITORY, merged: str = "") -> dict[str, object]:
    return {
        "number": number,
        "user": {"login": author},
        "head": {"repo": {"full_name": head}},
        "merge_commit_sha": merged or None,
        "merged_at": "2026-12-04T03:31:49Z" if merged else None,
    }


def source(event: str = "pull_request", **fields: Any) -> ci_runner_trust.Source:
    values: dict[str, Any] = {
        "event": event,
        "payload": {"pull_request": pull(7, "nestorcolt")},
        "repository": REPOSITORY,
        "sha": COMMIT,
        "ref": "refs/pull/7/merge",
        "actor": "nestorcolt",
        "triggering_actor": "nestorcolt",
        "workflow_ref": ci_runner_trust.EXECUTOR,
    }
    return ci_runner_trust.Source(**{**values, **fields})


def decide(
    case: ci_runner_trust.Source,
    answers: dict[str, tuple[int, object]] | None = None,
    pool: str = "light",
    actors: list[str] = ACTORS,
) -> tuple[str, str]:
    admission = ci_runner_trust.admit(case, pool, github(TRUSTED if answers is None else answers), actors)
    assert (admission.repository, admission.commit) == (case.repository, case.sha)
    return admission.runner, admission.reason


def chain(count: int) -> tuple[list[str], list[str], dict[str, tuple[int, object]]]:
    shas = [f"{index + 1:040x}" for index in range(count)]
    parents = [BASE, *shas[:-1]]
    commits = [{"sha": sha, "parents": [{"sha": parent}]} for sha, parent in zip(shas, parents)]
    compare = {"status": "ahead", "total_commits": count, "commits": commits}
    return shas, parents, {**TRUSTED, f"repos/{REPOSITORY}/compare/{BASE}...{shas[-1]}": (200, compare)}


def merge_group(
    authors: list[str], merged: int = 0, **identity: Any
) -> tuple[ci_runner_trust.Source, dict[str, tuple[int, object]]]:
    shas, parents, answers = chain(len(authors))
    numbers = [100 + index for index in range(len(authors))]
    stale = {"ref": f"refs/heads/gh-readonly-queue/dev/pr-3098-{BASE}", "object": {"sha": "e" * 40}}
    entries = [
        {"ref": f"refs/heads/gh-readonly-queue/dev/pr-{number}-{parent}", "object": {"sha": sha}}
        for number, sha, parent in list(zip(numbers, shas, parents))[merged:]
    ]
    answers[QUEUE_REFS] = (200, [stale, *entries])
    for index, (number, sha, author) in enumerate(zip(numbers, shas, authors)):
        answers[f"repos/{REPOSITORY}/pulls/{number}"] = (200, pull(number, author))
        merges = [pull(number, author, merged=sha)] if index < merged else []
        answers[f"repos/{REPOSITORY}/commits/{sha}/pulls?per_page=100"] = (200, [pull(900, "nestorcolt"), *merges])
    group = {"head_sha": shas[-1], "base_sha": BASE, "base_ref": "refs/heads/dev"}
    ref = f"refs/heads/gh-readonly-queue/dev/pr-{numbers[-1]}-{parents[-1]}"
    case = source("merge_group", sha=shas[-1], ref=ref, payload={"merge_group": group}, **identity)
    return case, answers


def queue_push(authors: list[str], **identity: Any) -> tuple[ci_runner_trust.Source, dict[str, tuple[int, object]]]:
    shas, _, answers = chain(len(authors))
    for index, (sha, author) in enumerate(zip(shas, authors)):
        merges = [pull(200 + index, author, merged=sha)]
        answers[f"repos/{REPOSITORY}/commits/{sha}/pulls?per_page=100"] = (200, [pull(900, "nestorcolt"), *merges])
    fields: dict[str, Any] = {"actor": QUEUE, "triggering_actor": QUEUE, **identity}
    payload = {"before": BASE, "after": shas[-1]}
    return source("push", sha=shas[-1], ref="refs/heads/dev", payload=payload, **fields), answers


def executor() -> dict[Any, Any]:
    contract = {"name": "Protected execution", **ci_executor.candidate_contract()}
    return cast(dict[Any, Any], yaml.safe_load(fixture.text(contract)))


CALL = "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main"


def caller(uses: str = CALL, **inputs: object) -> dict[Any, Any]:
    called = {"pool": "standard", "command": "pytest -q", **inputs}
    return {"on": {"pull_request": {}}, "jobs": {"unit": {"uses": uses, "with": called, "secrets": dict(SECRETS)}}}


SECRETS = {
    "TCC_CI_CLIENT_ID": "${{ secrets.TCC_CI_CLIENT_ID }}",
    "TCC_CI_APP_PRIVATE_KEY": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
}


def secreted(value: object) -> dict[Any, Any]:
    workflow = caller(pool="light")
    if value is None:
        del workflow["jobs"]["unit"]["secrets"]
    else:
        workflow["jobs"]["unit"]["secrets"] = value
    return workflow


def local(called: str, *events: str) -> dict[Any, Any]:
    return {"on": {event: {} for event in events}, "jobs": {"call": {"uses": f"./.github/workflows/{called}"}}}


def protect(root: Path, text: str = "") -> Path:
    path = root / ci_runner_trust.ACTORS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or json.dumps({"actors": ACTORS, "queue_actor": QUEUE}))
    return root


def test_a_job_taking_its_runner_from_admission_outside_the_executor_is_red() -> None:
    planted = {"on": {"pull_request": {}}, "jobs": {"build": {"runs-on": ci_runner_trust.ADMITTED_RUNNER, "steps": []}}}
    assert ci_runner_trust.check({"build.yml": planted}, ACTORS) == [
        "build.yml/build: runner trust requires protected actors, triggering actor, same repository and no target event"
    ]


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize(
    "case",
    [
        source(),
        source(actor="NestorColt", triggering_actor="nestorcolt", payload={"pull_request": pull(8, "nestorcolt")}),
        source(
            actor="agenticore-app[bot]",
            triggering_actor="agenticore-app[bot]",
            payload={"pull_request": pull(8, "agenticore-app[bot]")},
        ),
        source(triggering_actor="tcc-main-ci[bot]"),
        source(
            "push", ref="refs/heads/main", actor="tcc-main-ci[bot]", triggering_actor="tcc-main-ci[bot]", payload={}
        ),
        source("push", ref="refs/heads/ci-1", payload={}),
        source("workflow_dispatch", ref="refs/heads/ci-1", actor="agenticore-app[bot]", payload={}),
        source(
            "schedule", ref="refs/heads/main", actor="tcc-main-ci[bot]", triggering_actor="tcc-main-ci[bot]", payload={}
        ),
        source(
            "release", ref="refs/tags/v1.0.0", actor="tcc-main-ci[bot]", triggering_actor="tcc-main-ci[bot]", payload={}
        ),
        source("repository_dispatch", ref="refs/heads/main", payload={}),
    ],
)
def test_members_and_verified_apps_reach_the_home_lab(case: ci_runner_trust.Source) -> None:
    answers = {**TRUSTED, "orgs/the-cloud-clockwork/members/NestorColt": (204, None)}
    assert decide(case, answers) == ("anton-oss-light", "admitted")


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize(
    ("pool", "runner"), [("light", "anton-oss-light"), ("standard", "anton-oss"), ("batch", "anton-oss-batch")]
)
def test_each_pool_reaches_its_own_home_lab_label(pool: str, runner: str) -> None:
    assert decide(source(), pool=pool) == (runner, "admitted")


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize(
    ("case", "answers", "reason"),
    [
        (
            source(payload={"pull_request": pull(9, "Outsider-1")}),
            TRUSTED,
            OUTSIDER.replace("Outsider 1", "Outsider-1"),
        ),
        (
            source(payload={"pull_request": pull(9, "nestorcolt", head="someone/agentihooks")}),
            TRUSTED,
            "pull request 9 comes from outside the-cloud-clockwork/agentihooks",
        ),
        (
            source(actor="Outsider-1", payload={"pull_request": pull(10, "Outsider-1", head="Outsider-1/agentihooks")}),
            TRUSTED,
            "pull request 10 comes from outside the-cloud-clockwork/agentihooks",
        ),
        (source(actor="Outsider-1"), TRUSTED, OUTSIDER.replace("Outsider 1", "Outsider-1")),
        (source(triggering_actor="Outsider-1"), TRUSTED, OUTSIDER.replace("Outsider 1", "Outsider-1")),
        (source(triggering_actor=""), TRUSTED, "the run names no actor or triggering actor"),
        (source(actor=""), TRUSTED, "the run names no actor or triggering actor"),
        (source(), {}, "nestorcolt is not an organization member or a verified organization App"),
        (
            source(),
            {"orgs/the-cloud-clockwork/members/nestorcolt": (302, None)},
            "nestorcolt is not an organization member or a verified organization App",
        ),
        (
            source(actor="agenticore-app[bot]"),
            {**TRUSTED, "users/agenticore-app%5Bbot%5D": (200, {"id": 1, "type": "Bot"})},
            "agenticore-app[bot] is not an organization member or a verified organization App",
        ),
        (
            source(actor="agenticore-app[bot]"),
            {**TRUSTED, "users/agenticore-app%5Bbot%5D": (200, {"id": 265009420, "type": "User"})},
            "agenticore-app[bot] is not an organization member or a verified organization App",
        ),
        (
            source(actor="agenticore-app[bot]"),
            {**TRUSTED, "users/agenticore-app%5Bbot%5D": (201, {"id": 265009420, "type": "Bot"})},
            "agenticore-app[bot] is not an organization member or a verified organization App",
        ),
        (
            source(actor="agenticore-app2[bot]"),
            {**TRUSTED, "users/agenticore-app2%5Bbot%5D": (200, {"id": 265009420, "type": "Bot"})},
            "agenticore-app2[bot] is not an organization member or a verified organization App",
        ),
        (
            source(actor="agenticore-app"),
            {**TRUSTED, "orgs/the-cloud-clockwork/members/agenticore-app": (404, None)},
            "agenticore-app is not an organization member or a verified organization App",
        ),
        (
            source(actor="../members/nestorcolt"),
            {**TRUSTED, "orgs/the-cloud-clockwork/members/../members/nestorcolt": (204, None)},
            "../members/nestorcolt is not an organization member or a verified organization App",
        ),
        (
            source(actor="-nestorcolt"),
            {**TRUSTED, "orgs/the-cloud-clockwork/members/-nestorcolt": (204, None)},
            "-nestorcolt is not an organization member or a verified organization App",
        ),
        (
            source(actor="n" * 40),
            {**TRUSTED, f"orgs/the-cloud-clockwork/members/{'n' * 40}": (204, None)},
            f"{'n' * 40} is not an organization member or a verified organization App",
        ),
    ],
)
def test_untrusted_sources_fall_back_to_hosted(
    case: ci_runner_trust.Source, answers: dict[str, tuple[int, object]], reason: str
) -> None:
    assert decide(case, answers) == ("ubuntu-latest", reason)


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize("app", ["agenticore-app[bot]", "tcc-main-ci[bot]"])
def test_an_app_the_protected_actor_list_drops_falls_back_to_hosted(app: str) -> None:
    seen: list[str] = []
    listed = [actor for actor in ACTORS if actor != app]
    case = source(actor=app, triggering_actor=app, payload={"pull_request": pull(8, app)})
    admission = ci_runner_trust.admit(case, "light", github(TRUSTED, seen), listed)
    assert (admission.runner, admission.reason) == (
        "ubuntu-latest",
        f"{app} is not an organization member or a verified organization App",
    )
    assert seen == []


@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_a_removed_member_falls_back_to_hosted() -> None:
    seen: list[str] = []
    removed = {**TRUSTED, "orgs/the-cloud-clockwork/members/nestorcolt": (404, None)}
    admission = ci_runner_trust.admit(source(), "light", github(removed, seen), ACTORS)
    assert (admission.runner, admission.reason) == (
        "ubuntu-latest",
        "nestorcolt is not an organization member or a verified organization App",
    )
    assert seen == ["orgs/the-cloud-clockwork/members/nestorcolt"]


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize("event", ["pull_request_target", "workflow_run", "issue_comment", "check_suite", ""])
def test_unknown_and_untrusted_events_fall_back_to_hosted(event: str) -> None:
    reason = f"the {event or 'unnamed'} event never reaches a home lab runner"
    assert decide(source(event, payload={})) == ("ubuntu-latest", reason)


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize(
    ("fields", "pool", "reason"),
    [
        (
            {"workflow_ref": ci_runner_trust.EXECUTOR.replace("refs/heads/main", "refs/heads/dev")},
            "light",
            f"the executor runs as {ci_runner_trust.EXECUTOR.replace('refs/heads/main', 'refs/heads/dev')}, "
            f"not {ci_runner_trust.EXECUTOR}",
        ),
        (
            {"workflow_ref": ci_runner_trust.EXECUTOR.replace("refs/heads/main", "refs/pull/7/merge")},
            "light",
            f"the executor runs as {ci_runner_trust.EXECUTOR.replace('refs/heads/main', 'refs/pull/7/merge')}, "
            f"not {ci_runner_trust.EXECUTOR}",
        ),
        ({"workflow_ref": ""}, "light", f"the executor runs as an unnamed workflow, not {ci_runner_trust.EXECUTOR}"),
        ({"repository": "someone/agentihooks"}, "light", "someone/agentihooks is not a protected repository"),
        ({"repository": ""}, "light", "an unnamed repository is not a protected repository"),
        ({}, "queue", "the queue pool requires merge group provenance"),
        ({}, "anton-oss", "pool 'anton-oss' is not light, standard, batch or queue"),
        ({"sha": "c" * 39}, "light", "the run names no full commit"),
        ({"sha": "C" * 40}, "light", "the run names no full commit"),
        ({"sha": "c" * 41}, "light", "the run names no full commit"),
    ],
)
def test_admission_holds_its_identity_repository_pool_and_commit(
    fields: dict[str, str], pool: str, reason: str
) -> None:
    seen: list[str] = []
    case = source(**fields)
    admission = ci_runner_trust.admit(case, pool, github(TRUSTED, seen), ACTORS)
    assert admission == ci_runner_trust.Admission("ubuntu-latest", case.repository, case.sha, reason)
    assert seen == []


@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_kernel_runs_are_admitted_in_their_own_repository() -> None:
    kernel = "the-cloud-clockwork/agentibrain-kernel"
    case = source(repository=kernel, payload={"pull_request": pull(3, "nestorcolt", head=kernel)})
    assert decide(case) == ("anton-oss-light", "admitted")


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize(
    ("error", "case"),
    [
        (OSError("connection reset"), source()),
        (ValueError("bad json"), source()),
        (http.client.IncompleteRead(b"partial"), source()),
    ],
)
def test_api_errors_fall_back_to_hosted(error: Exception, case: ci_runner_trust.Source) -> None:
    def failing(path: str) -> tuple[int, object]:
        raise error

    admission = ci_runner_trust.admit(case, "light", failing, ACTORS)
    assert admission == ci_runner_trust.Admission(
        "ubuntu-latest", REPOSITORY, COMMIT, f"provenance could not be proven: {error!r}"
    )


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize(
    ("case", "answers", "reason"),
    [
        (
            source(actor="agenticore-app[bot]"),
            {**TRUSTED, "users/agenticore-app%5Bbot%5D": (200, {"type": "Bot"})},
            "provenance could not be proven: KeyError('id')",
        ),
        (
            source(payload={"pull_request": {"number": 4, "user": {"login": "nestorcolt"}, "head": {"repo": None}}}),
            TRUSTED,
            "provenance could not be proven: TypeError(\"'NoneType' object is not subscriptable\")",
        ),
        (source(payload={}), TRUSTED, "provenance could not be proven: KeyError('pull_request')"),
    ],
)
def test_unreadable_provenance_falls_back_to_hosted(
    case: ci_runner_trust.Source, answers: dict[str, tuple[int, object]], reason: str
) -> None:
    assert decide(case, answers) == ("ubuntu-latest", reason)


@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_the_call_budget_bounds_api_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_runner_trust, "CALL_BUDGET", 1)
    assert decide(source()) == ("anton-oss-light", "admitted")
    spent = "provenance could not be proven: ValueError('the API call budget is spent')"
    assert decide(source(triggering_actor="agenticore-app[bot]")) == ("ubuntu-latest", spent)
    monkeypatch.setattr(ci_runner_trust, "CALL_BUDGET", 2)
    assert decide(source(triggering_actor="agenticore-app[bot]")) == ("anton-oss-light", "admitted")


@pytest.mark.feature("runner-trust-admission-event-provenance")
@pytest.mark.parametrize(
    ("seconds", "result"),
    [
        (120, ("anton-oss-light", "admitted")),
        (121, ("ubuntu-latest", "provenance could not be proven: ValueError('the API deadline has passed')")),
    ],
)
def test_the_api_deadline_bounds_admission_time(
    monkeypatch: pytest.MonkeyPatch, seconds: int, result: tuple[str, str]
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(ci_runner_trust, "monotonic", lambda: clock[0])
    answers = github(TRUSTED)

    def slow(path: str) -> tuple[int, object]:
        clock[0] += seconds
        return answers(path)

    admission = ci_runner_trust.admit(source(triggering_actor="agenticore-app[bot]"), "light", slow, ACTORS)
    assert (admission.runner, admission.reason) == result


@pytest.mark.feature("runner-trust-admission-queue-provenance")
@pytest.mark.parametrize(
    ("pool", "identity", "merged", "runner"),
    [
        ("standard", {}, 0, "anton-oss"),
        ("queue", {}, 0, "anton-oss"),
        ("light", {}, 0, "anton-oss-light"),
        ("batch", {}, 0, "anton-oss-batch"),
        ("standard", {"actor": "agenticore-app[bot]", "triggering_actor": "agenticore-app[bot]"}, 0, "anton-oss"),
        ("standard", {"actor": QUEUE, "triggering_actor": QUEUE}, 0, "anton-oss"),
        ("standard", {}, 1, "anton-oss"),
        ("standard", {}, 2, "anton-oss"),
    ],
)
def test_a_trusted_merge_group_reaches_the_pool_of_its_class(
    pool: str, identity: dict[str, str], merged: int, runner: str
) -> None:
    case, answers = merge_group(["nestorcolt", "agenticore-app[bot]", "nestorcolt"], merged, **identity)
    assert decide(case, answers, pool) == (runner, "admitted")


@pytest.mark.feature("runner-trust-admission-queue-provenance")
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("fork", "pull request 101 comes from outside the-cloud-clockwork/agentihooks"),
        ("author", OUTSIDER),
        ("enqueuer", OUTSIDER),
        ("unqueued", f"commit {2:040x} traces to no queued or merged pull request"),
        ("parent", f"commit {2:040x} traces to no queued or merged pull request"),
        ("head", "the merge group is not the admitted commit on a protected branch"),
        ("base", "the merge group is not the admitted commit on a protected branch"),
        ("base commit", "'../../orgs' is not a full base commit"),
        ("refs", f"provenance could not be proven: ValueError('GET {QUEUE_REFS} answered 500')"),
        (
            "compare",
            f"provenance could not be proven: ValueError('GET repos/{REPOSITORY}/compare/{BASE}...{3:040x} answered 404')",
        ),
    ],
)
def test_merge_groups_with_untrusted_or_broken_provenance_fall_back_to_hosted(change: str, reason: str) -> None:
    case, answers = merge_group(["nestorcolt", "agenticore-app[bot]", "nestorcolt"])
    compare_path = f"repos/{REPOSITORY}/compare/{BASE}...{3:040x}"
    group = cast(dict[str, Any], case.payload["merge_group"])
    if change == "fork":
        answers[f"repos/{REPOSITORY}/pulls/101"] = (200, pull(101, "agenticore-app[bot]", head="someone/agentihooks"))
    elif change == "author":
        answers[f"repos/{REPOSITORY}/pulls/102"] = (200, pull(102, "Outsider 1"))
    elif change == "enqueuer":
        case = source("merge_group", sha=case.sha, ref=case.ref, payload=case.payload, triggering_actor="Outsider 1")
    elif change == "unqueued":
        answers[QUEUE_REFS] = (
            200,
            [ref for ref in cast(list[dict[str, Any]], answers[QUEUE_REFS][1]) if "pr-101-" not in ref["ref"]],
        )
    elif change == "parent":
        refs = cast(list[dict[str, Any]], answers[QUEUE_REFS][1])
        answers[QUEUE_REFS] = (
            200,
            [{**ref, "ref": ref["ref"].replace(f"pr-101-{1:040x}", f"pr-101-{BASE}")} for ref in refs],
        )
    elif change == "head":
        group["head_sha"] = f"{2:040x}"
    elif change == "base":
        group["base_ref"] = "refs/heads/feature"
    elif change == "base commit":
        group["base_sha"] = "../../orgs"
    elif change == "refs":
        answers[QUEUE_REFS] = (500, None)
    else:
        del answers[compare_path]
    assert decide(case, answers, "standard") == ("ubuntu-latest", reason)


@pytest.mark.feature("runner-trust-admission-queue-provenance")
@pytest.mark.parametrize("change", ["diverged", "total", "last", "merge", "empty"])
def test_merge_groups_off_a_linear_chain_fall_back_to_hosted(change: str) -> None:
    case, answers = merge_group(["nestorcolt", "agenticore-app[bot]", "nestorcolt"])
    compare = cast(dict[str, Any], answers[f"repos/{REPOSITORY}/compare/{BASE}...{3:040x}"][1])
    commits = cast(list[dict[str, Any]], compare["commits"])
    if change == "diverged":
        compare["status"] = "diverged"
    elif change == "total":
        compare["total_commits"] = 4
    elif change == "last":
        commits.pop()
        compare["total_commits"] = 2
    elif change == "merge":
        commits[1]["parents"] = [{"sha": f"{1:040x}"}, {"sha": "f" * 40}]
    else:
        commits.clear()
        compare["total_commits"] = 0
    reason = f"{BASE}...{3:040x} is not a linear chain of at most 10 commits"
    assert decide(case, answers, "standard") == ("ubuntu-latest", reason)


@pytest.mark.feature("runner-trust-admission-queue-provenance")
def test_a_merge_group_chain_holds_at_most_the_chain_limit() -> None:
    case, answers = merge_group(["nestorcolt"])
    assert decide(case, answers, "standard") == ("anton-oss", "admitted")
    authors = ["nestorcolt"] * ci_runner_trust.CHAIN_LIMIT
    case, answers = merge_group(authors)
    assert decide(case, answers, "standard") == ("anton-oss", "admitted")
    case, answers = merge_group([*authors, "nestorcolt"])
    reason = f"{BASE}...{ci_runner_trust.CHAIN_LIMIT + 1:040x} is not a linear chain of at most 10 commits"
    assert decide(case, answers, "standard") == ("ubuntu-latest", reason)


@pytest.mark.feature("runner-trust-admission-queue-provenance")
@pytest.mark.parametrize(
    ("change", "result"),
    [
        ("", ("anton-oss-light", "admitted")),
        ("rerun", ("anton-oss-light", "admitted")),
        ("fork", ("ubuntu-latest", "pull request 201 comes from outside the-cloud-clockwork/agentihooks")),
        ("author", ("ubuntu-latest", OUTSIDER)),
        ("unmerged", ("ubuntu-latest", f"commit {2:040x} traces to no queued or merged pull request")),
        ("branch", ("ubuntu-latest", "the merge queue push is not the admitted commit on a protected branch")),
        ("after", ("ubuntu-latest", "the merge queue push is not the admitted commit on a protected branch")),
        ("before", ("ubuntu-latest", "'dev' is not a full base commit")),
        ("rerunner", ("ubuntu-latest", OUTSIDER)),
    ],
)
def test_a_queue_push_reaches_the_home_lab_only_through_merged_trusted_pull_requests(
    change: str, result: tuple[str, str]
) -> None:
    case, answers = queue_push(["nestorcolt", "agenticore-app[bot]"])
    pulls = f"repos/{REPOSITORY}/commits/{2:040x}/pulls?per_page=100"
    if change == "rerun":
        case = source("push", sha=case.sha, ref=case.ref, payload=case.payload, actor=QUEUE)
    elif change == "fork":
        answers[pulls] = (200, [pull(201, "agenticore-app[bot]", head="someone/agentihooks", merged=f"{2:040x}")])
    elif change == "author":
        answers[pulls] = (200, [pull(201, "Outsider 1", merged=f"{2:040x}")])
    elif change == "unmerged":
        answers[pulls] = (200, [pull(201, "nestorcolt", merged=f"{9:040x}"), pull(202, "nestorcolt")])
    elif change == "branch":
        case = source(
            "push", sha=case.sha, ref="refs/heads/feature", payload=case.payload, actor=QUEUE, triggering_actor=QUEUE
        )
    elif change == "after":
        case = source(
            "push",
            sha=case.sha,
            ref=case.ref,
            payload={"before": BASE, "after": BASE},
            actor=QUEUE,
            triggering_actor=QUEUE,
        )
    elif change == "before":
        case = source(
            "push",
            sha=case.sha,
            ref=case.ref,
            payload={"before": "dev", "after": case.sha},
            actor=QUEUE,
            triggering_actor=QUEUE,
        )
    elif change == "rerunner":
        case = source(
            "push", sha=case.sha, ref=case.ref, payload=case.payload, actor=QUEUE, triggering_actor="Outsider 1"
        )
    assert decide(case, answers) == result


@pytest.mark.feature("runner-trust-executor-contract")
def test_the_protected_executor_contract_passes() -> None:
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: executor()}, ACTORS) == []
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: {**executor(), "name": "Renamed"}}, ACTORS) == []
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: ci_executor.candidate_contract()}, ACTORS) == []
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: ci_runner_trust.executor_contract()}, ACTORS) == [
        f"{ci_runner_trust.EXECUTOR_FILE}: protected execution may only run the admitted runner on the admitted commit"
    ]


@pytest.mark.feature("runner-trust-executor-contract")
def test_the_admission_runs_from_its_sparse_policy_checkout_alone(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    steps = ci_runner_trust.executor_contract()["jobs"]["admission"]["steps"]
    for name in steps[0]["with"]["sparse-checkout"].split():
        target = tmp_path / name.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / name.lstrip("/")).read_bytes())
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": pull(7, "nestorcolt")}))
    environ = {
        "PATH": os.environ.get("PATH", ""),
        "GITHUB_ACTIONS": "true",
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": COMMIT,
        "GITHUB_ACTOR": "nestorcolt",
        "GITHUB_TRIGGERING_ACTOR": "nestorcolt",
        "JOB_WORKFLOW_REF": ci_runner_trust.EXECUTOR,
        "POOL": "light",
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
    }
    command = [sys.executable, *shlex.split(steps[2]["run"])[1:]]
    result = subprocess.run(command, cwd=tmp_path, env=environ, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert (
        tmp_path / "outputs"
    ).read_text() == f"runner=ubuntu-latest\nrepository={REPOSITORY}\ncommit={COMMIT}\nauthoritative=\n"
    reason = "provenance could not be proven: PermissionError('the admission holds no App token')"
    assert result.stdout == f"Admission: ubuntu-latest for {REPOSITORY} at {COMMIT}: {reason}\n"


def texts(node: object) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [text for value in cast(dict[Any, Any], node).values() for text in texts(value)]
    if isinstance(node, list):
        return [text for value in cast(list[Any], node) for text in texts(value)]
    return []


@pytest.mark.feature("protected-execution-named-secrets")
@pytest.mark.parametrize("candidate", [False, True])
def test_the_admission_token_never_leaves_the_admission_job(candidate: bool) -> None:
    contract = ci_executor.candidate_contract() if candidate else ci_runner_trust.executor_contract()
    admission = contract["jobs"]["admission"]
    assert [text for text in texts(admission["outputs"]) if "token" in text] == []
    assert [text for text in texts(contract) if "steps.token." in text] == ["${{ steps.token.outputs.token }}"]
    admit = next(step for step in admission["steps"] if step.get("id") == "admit")
    assert admit["env"]["GH_TOKEN"] == "${{ steps.token.outputs.token }}"
    token = next(step for step in admission["steps"] if step.get("id") == "token")
    assert {key: value for key, value in token["with"].items() if key.startswith("permission-")} == {
        "permission-contents": "read",
        "permission-members": "read",
        "permission-pull-requests": "read",
    }


@pytest.mark.feature("protected-execution-permission-profiles")
def test_the_installed_execution_token_is_read_only_and_holds_no_secret() -> None:
    contract = ci_runner_trust.executor_contract()
    assert contract["permissions"] == {"contents": "read"}
    assert [name for name, job in contract["jobs"].items() if "permissions" in job] == []
    assert [text for text in texts(contract["jobs"]["execute"]) if "secrets" in text or "github.token" in text] == []


@pytest.mark.feature("protected-execution-named-secrets")
def test_a_fork_falls_back_to_a_runner_no_secret_or_write_job_accepts() -> None:
    fork = source(payload={"pull_request": pull(7, "nestorcolt", head="someone/agentihooks")})
    assert decide(fork) == (ci_runner_trust.HOSTED, f"pull request 7 comes from outside {REPOSITORY}")
    assert ci_runner_trust.HOSTED not in authority.ADMITTED_POOLS
    contract = ci_executor.candidate_contract()
    held = {name: authority.authority_of(job, None) for name, job in contract["jobs"].items() if name != "admission"}
    privileged = sorted(name for name, value in held.items() if value is None or value.privileged)
    assert privileged == sorted(
        [
            "execute_credentials",
            *("execute_" + name for name, held in ci_executor.CARRIERS.items() if held.privileged),
        ]
    )
    for name in privileged:
        selection = "${{ needs.admission.outputs.recipe == '" + name.removeprefix("execute_") + "' }}"
        assert contract["jobs"][name]["if"] == authority.guard(selection)


@pytest.mark.feature("runner-trust-executor-contract")
@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("jobs", "execute", "runs-on"), "${{ inputs.runner }}"),
        (("jobs", "execute", "runs-on"), "anton-oss"),
        (("jobs", "execute", "timeout-minutes"), "${{ inputs.timeout }}"),
        (("jobs", "execute", "steps", 0, "with", "ref"), "${{ github.event.pull_request.head.sha }}"),
        (("jobs", "execute", "steps", 0, "with", "ref"), "${{ inputs.ref }}"),
        (
            ("jobs", "execute", "steps", 0, "with", "repository"),
            "${{ github.event.pull_request.head.repo.full_name }}",
        ),
        (("jobs", "execute", "steps", 0, "with", "persist-credentials"), True),
        (("jobs", "execute", "steps", 1), None),
        (("jobs", "execute", "steps", 2, "env", "COMMAND"), "${{ github.event.pull_request.title }}"),
        (("jobs", "execute", "concurrency"), {"group": "executor", "queue": "max"}),
        (("jobs", "admission", "runs-on"), "anton-oss-light"),
        (("jobs", "admission", "steps", 0, "with", "repository"), None),
        (("jobs", "admission", "steps", 0, "with", "ref"), "${{ github.sha }}"),
        (("jobs", "admission", "steps", 3, "env", "JOB_WORKFLOW_REF"), "${{ github.workflow_ref }}"),
        (("jobs", "shortcut"), {"runs-on": "anton-oss", "steps": [{"run": "make"}]}),
        ((True, "workflow_call", "inputs", "trusted"), {"type": "boolean", "default": False}),
    ],
)
def test_executor_plants_are_red(path: tuple[Any, ...], value: object) -> None:
    workflow = executor()
    node: Any = workflow
    for key in path[:-1]:
        node = node[key]
    if value is None:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    problems = ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: workflow}, ACTORS)
    assert (
        f"{ci_runner_trust.EXECUTOR_FILE}: protected execution may only run the admitted runner on the admitted commit"
        in problems
    )


@pytest.mark.feature("runner-trust-executor-calls")
def test_protected_execution_calls_pass_at_the_exact_identity() -> None:
    workflows = {
        ci_runner_trust.EXECUTOR_FILE: executor(),
        "tests.yml": caller(),
        "light.yml": caller(pool="light"),
        "batch.yml": caller(pool="batch"),
        "mapped.yml": secreted(SECRETS),
    }
    assert ci_runner_trust.check(workflows, ACTORS) == []


@pytest.mark.feature("runner-trust-executor-calls")
@pytest.mark.parametrize(
    "workflow",
    [
        caller("./.github/workflows/protected-execution.yml"),
        caller(ci_runner_trust.EXECUTOR),
        caller(CALL.replace("@main", "@dev")),
        caller(CALL.replace("@main", "@refs/heads/dev")),
        caller(CALL.replace("@main", "@" + "a" * 40)),
        caller(CALL.replace("@main", "@main2")),
        caller(CALL.replace("the-cloud-clockwork", "The-Cloud-Clockwork")),
        caller(CALL.replace("protected-execution", "Protected-Execution")),
        caller(CALL.replace("the-cloud-clockwork/agentihooks", "someone/agentihooks")),
        caller(runs_on="anton-oss"),
        caller(ref="${{ github.event.pull_request.head.sha }}"),
        caller(trusted=True),
        caller(pool="unknown"),
        caller(pool="${{ inputs.pool }}"),
        caller(run="pytest -q"),
        caller(timeout=10),
        {
            "on": {"pull_request": {}},
            "jobs": {"unit": {"uses": CALL, "with": {"command": "pytest"}}},
        },
        {"on": {"pull_request": {}}, "jobs": {"unit": {"uses": CALL, "with": {"pool": "light"}}}},
        {"on": {"pull_request": {}}, "jobs": {"unit": {"uses": CALL}}},
        {
            "on": {"pull_request": {}},
            "jobs": {"unit": {"uses": CALL, "with": ["pool", "command"], "secrets": "inherit"}},
        },
        caller(pool=["light"]),
        caller(pool={"light": "standard"}),
        secreted(None),
        secreted("inherit"),
        secreted("inherited"),
        secreted({"TCC_CI_CLIENT_ID": SECRETS["TCC_CI_CLIENT_ID"]}),
        secreted({**SECRETS, "TCC_CI_CLIENT_ID": "${{ secrets.OTHER_CLIENT_ID }}"}),
        secreted({**SECRETS, "EXTRA_SECRET": "${{ secrets.EXTRA_SECRET }}"}),
    ],
)
def test_protected_execution_lookalike_calls_are_red(workflow: dict[Any, Any]) -> None:
    problems = ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: executor(), "tests.yml": workflow}, ACTORS)
    assert problems == [
        f"tests.yml/unit: protected execution is called only at {CALL} with a class pool and the App secrets"
    ]


@pytest.mark.feature("runner-trust-executor-calls")
@pytest.mark.parametrize("called", [["pool", "command"], {"pool": ["light"], "command": "pytest"}])
def test_a_malformed_protected_execution_call_hides_no_other_problem(called: object) -> None:
    workflow = caller()
    workflow["jobs"]["unit"]["with"] = called
    unguarded = {"on": {"push": {}}, "jobs": {"build": {"runs-on": "anton-oss", "steps": []}}}
    workflows = {ci_runner_trust.EXECUTOR_FILE: executor(), "tests.yml": workflow, "build.yml": unguarded}
    assert ci_runner_trust.check(workflows, ACTORS) == [
        f"tests.yml/unit: protected execution is called only at {CALL} with a class pool and the App secrets",
        "build.yml/build: runner trust requires protected actors, triggering actor, same repository and no target event",
    ]


CEILING = "tests.yml/unit: protected execution needs the caller to grant contents read"


def granted(job: dict[str, object], workflow: dict[str, object]) -> list[str]:
    called = caller()
    called["jobs"]["unit"].update(job)
    called.update(workflow)
    return ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: executor(), "tests.yml": called}, ACTORS)


@pytest.mark.feature("protected-execution-permission-profiles")
@pytest.mark.parametrize(
    ("job", "workflow"),
    [
        ({}, {}),
        ({"permissions": {"contents": "read"}}, {}),
        ({"permissions": {"contents": "write"}}, {}),
        ({"permissions": {"actions": "read", "contents": "read"}}, {}),
        ({"permissions": "read-all"}, {}),
        ({"permissions": "write-all"}, {}),
        ({}, {"permissions": {"contents": "read"}}),
        ({}, {"permissions": "read-all"}),
    ],
)
def test_a_caller_granting_the_executor_profile_passes(job: dict[str, object], workflow: dict[str, object]) -> None:
    assert granted(job, workflow) == []


@pytest.mark.feature("protected-execution-permission-profiles")
@pytest.mark.parametrize(
    ("job", "workflow"),
    [
        ({"permissions": {}}, {}),
        ({"permissions": {"actions": "read"}}, {}),
        ({"permissions": {"contents": "none"}}, {}),
        ({"permissions": {}}, {"permissions": {"contents": "read"}}),
        ({}, {"permissions": {}}),
        ({}, {"permissions": {"pull-requests": "write"}}),
        ({"permissions": "none-all"}, {}),
        ({"permissions": ["contents"]}, {}),
    ],
)
def test_a_caller_below_the_executor_profile_is_red(job: dict[str, object], workflow: dict[str, object]) -> None:
    assert granted(job, workflow) == [CEILING]


@pytest.mark.feature("protected-execution-permission-profiles")
def test_a_malformed_call_reports_its_shape_before_its_ceiling() -> None:
    assert granted({"permissions": {}, "secrets": "inherit"}, {}) == [
        f"tests.yml/unit: protected execution is called only at {CALL} with a class pool and the App secrets"
    ]


@pytest.mark.feature("protected-execution-permission-profiles")
@pytest.mark.parametrize(
    ("grant", "needed", "covered"),
    [
        (None, {"contents": "read"}, True),
        (None, {"contents": "read", "packages": "read"}, True),
        (None, {"actions": "read", "contents": "read"}, False),
        (None, {"contents": "write"}, False),
        ({}, {"contents": "read"}, False),
        ({}, {}, True),
        ({"contents": "read"}, {"contents": "read"}, True),
        ({"contents": "write"}, {"contents": "read"}, True),
        ({"contents": "read"}, {"contents": "write"}, False),
        ({"contents": "write", "packages": "read"}, {"contents": "read", "packages": "write"}, False),
        ({"contents": "read", "packages": "write"}, {"contents": "read", "packages": "write"}, True),
        ({"contents": "admin"}, {"contents": "read"}, False),
        ("read-all", {"actions": "read", "contents": "read"}, True),
        ("read-all", {"contents": "write"}, False),
        ("write-all", {"contents": "write", "packages": "write"}, True),
        ("write", {"contents": "read"}, False),
        (["contents"], {"contents": "read"}, False),
    ],
)
def test_covers_grades_every_scope_at_its_level(grant: object, needed: dict[str, str], covered: bool) -> None:
    assert ci_runner_trust.covers(grant, needed) is covered


@pytest.mark.feature("runner-trust-executor-calls")
def test_a_workflow_without_triggers_hides_no_other_problem() -> None:
    unguarded = {"on": {"push": {}}, "jobs": {"build": {"runs-on": "anton-oss", "steps": []}}}
    workflows = {"empty.yml": {"on": None, "jobs": {}}, "build.yml": unguarded}
    assert ci_runner_trust.check(workflows, ACTORS) == [
        "build.yml/build: runner trust requires protected actors, triggering actor, same repository and no target event"
    ]


@pytest.mark.feature("runner-trust-executor-calls")
def test_a_target_workflow_without_jobs_hides_no_other_problem() -> None:
    unguarded = {"on": {"push": {}}, "jobs": {"build": {"runs-on": "anton-oss", "steps": []}}}
    workflows = {"jobless.yml": {"on": {"pull_request_target": {}}}, "build.yml": unguarded}
    assert ci_runner_trust.check(workflows, ACTORS) == [
        "build.yml/build: runner trust requires protected actors, triggering actor, same repository and no target event"
    ]


@pytest.mark.feature("runner-trust-executor-calls")
def test_jobs_after_a_protected_execution_call_are_still_graded() -> None:
    workflow = caller()
    workflow["jobs"]["build"] = {"runs-on": "anton-oss", "steps": []}
    problems = ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: executor(), "tests.yml": workflow}, ACTORS)
    assert problems == [
        "tests.yml/build: runner trust requires protected actors, triggering actor, same repository and no target event"
    ]


@pytest.mark.feature("runner-trust-executor-calls")
@pytest.mark.parametrize(
    "events",
    [
        {"pull_request_target": {}},
        {"pull_request": {}, "pull_request_target": {"types": ["opened"]}},
        "pull_request_target",
        ["push", "pull_request_target"],
    ],
)
def test_a_target_workflow_never_calls_protected_execution(events: object) -> None:
    workflow = caller(command="${{ github.event.pull_request.title }}")
    workflow["on"] = events
    problems = ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: executor(), "tests.yml": workflow}, ACTORS)
    assert problems == [
        "tests.yml/unit: runner trust requires protected actors, triggering actor, same repository and no target event"
    ]


@pytest.mark.feature("runner-trust-executor-calls")
@pytest.mark.parametrize(
    ("workflows", "expected"),
    [
        ({"target.yml": local("inner.yml", "pull_request_target")}, ["inner.yml/unit"]),
        (
            {
                "target.yml": local("middle.yml", "pull_request", "pull_request_target"),
                "middle.yml": local("inner.yml", "workflow_call"),
            },
            ["inner.yml/unit"],
        ),
        (
            {
                "target.yml": local("middle.yml", "pull_request_target"),
                "middle.yml": {
                    "on": {"workflow_call": {}},
                    "jobs": {
                        "again": {"uses": "./.github/workflows/middle.yml"},
                        "call": {"uses": "./.github/workflows/inner.yml"},
                    },
                },
            },
            ["inner.yml/unit"],
        ),
        (
            {"tests.yml": local("inner.yml", "pull_request"), "middle.yml": local("inner.yml", "workflow_call")},
            [],
        ),
        (
            {
                "target.yml": {
                    "on": {"pull_request_target": {}},
                    "jobs": {"call": {"uses": "someone/other/.github/workflows/inner.yml"}},
                }
            },
            ["target.yml/call"],
        ),
        (
            {
                "target.yml": local("guarded.yml", "pull_request_target"),
                "guarded.yml": {
                    "on": {"workflow_call": {}},
                    "jobs": {
                        "runner-trust": {"uses": ci_runner_trust.LOADER},
                        "unit": {**caller()["jobs"]["unit"], "needs": ["runner-trust"], "if": GUARD},
                        "build": {"runs-on": "anton-oss", "needs": ["runner-trust"], "if": GUARD, "steps": []},
                    },
                },
            },
            ["guarded.yml/unit", "guarded.yml/build"],
        ),
    ],
)
def test_a_target_workflow_never_reaches_protected_execution_through_local_workflows(
    workflows: dict[str, dict[Any, Any]], expected: list[str]
) -> None:
    inner = caller()
    inner["on"] = {"workflow_call": {}}
    graded = {ci_runner_trust.EXECUTOR_FILE: executor(), "inner.yml": inner, **workflows}
    refused = "runner trust requires protected actors, triggering actor, same repository and no target event"
    assert ci_runner_trust.check(graded, ACTORS) == [f"{job}: {refused}" for job in expected]


@pytest.mark.feature("runner-trust-executor-calls")
def test_a_target_workflow_calling_a_missing_local_workflow_names_it() -> None:
    target = local("missing.yml", "pull_request_target")
    assert ci_runner_trust.check({"target.yml": target}, ACTORS) == [
        "target.yml/call: runner trust cannot resolve local workflow ./.github/workflows/missing.yml"
    ]


@pytest.mark.feature("runner-trust-admit-command")
def test_the_admit_command_writes_the_admission_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": pull(7, "nestorcolt")}))
    outputs = tmp_path / "outputs"
    outputs.write_text("earlier=kept\n")
    seen: list[tuple[str, list[tuple[str, str]], float]] = []

    class Answer:
        status = 204

        def read(self) -> bytes:
            return b""

        def __enter__(self) -> "Answer":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def opened(opener: object, request: urllib.request.Request, data: object = None, timeout: float = 0) -> Answer:
        seen.append((request.full_url, sorted(request.header_items()), timeout))
        return Answer()

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", opened)
    environ = {
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": COMMIT,
        "GITHUB_REF": "refs/pull/7/merge",
        "GITHUB_ACTOR": "nestorcolt",
        "GITHUB_TRIGGERING_ACTOR": "nestorcolt",
        "JOB_WORKFLOW_REF": ci_runner_trust.EXECUTOR,
        "POOL": "batch",
        "GH_TOKEN": "installation-value",
        "GITHUB_OUTPUT": str(outputs),
    }
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    protect(tmp_path)
    assert ci_runner_trust.main(["--root", str(tmp_path), "--admit"]) == 0
    assert (
        outputs.read_text()
        == f"earlier=kept\nrunner=anton-oss-batch\nrepository={REPOSITORY}\ncommit={COMMIT}\nauthoritative=true\n"
    )
    assert capsys.readouterr().out == f"Admission: anton-oss-batch for {REPOSITORY} at {COMMIT}: admitted\n"
    headers = [
        ("Accept", "application/vnd.github+json"),
        ("Authorization", "Bearer installation-value"),
        ("X-github-api-version", "2022-11-28"),
    ]
    parts = [urllib.parse.urlsplit(url) for url, _, _ in seen]
    assert [(part.scheme, part.path) for part in parts] == [("https", "/orgs/the-cloud-clockwork/members/nestorcolt")]
    assert [(items, timeout) for _, items, timeout in seen] == [(headers, 10)]


@pytest.mark.feature("runner-trust-admit-command")
def test_the_admission_client_answers_a_redirect_without_following_it(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str | None]] = []

    class Members(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append((self.path, self.headers.get("Authorization")))
            moved = self.path.endswith("/members/nestorcolt")
            body = b'{"message": "moved"}' if moved else b""
            self.send_response(302 if moved else 204)
            if moved:
                self.send_header("Location", "/orgs/the-cloud-clockwork/public_members/nestorcolt")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return None

    server = JoinedServer(("127.0.0.1", 0), Members)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = (str(server.server_address[0]), int(server.server_address[1]))

    def connect(host: str, **options: Any) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(*address, **options)

    def https_open(handler: urllib.request.HTTPSHandler, request: urllib.request.Request) -> object:
        return handler.do_open(connect, request)

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
    try:
        answer = ci_runner_trust._github("installation-value")("orgs/the-cloud-clockwork/members/nestorcolt")
    finally:
        server.shutdown()
        server.server_close()
    assert answer == (302, None)
    assert seen == [("/orgs/the-cloud-clockwork/members/nestorcolt", "Bearer installation-value")]


@pytest.mark.feature("runner-trust-admit-command")
@pytest.mark.parametrize(
    ("token", "code", "runner", "reason"),
    [
        (
            "",
            200,
            "ubuntu-latest",
            "provenance could not be proven: PermissionError('the admission holds no App token')",
        ),
        (
            "installation-value",
            404,
            "ubuntu-latest",
            f"{APP} is not an organization member or a verified organization App",
        ),
        ("installation-value", 200, "anton-oss-light", "admitted"),
    ],
)
def test_the_admit_command_falls_back_to_hosted_without_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    token: str,
    code: int,
    runner: str,
    reason: str,
) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": pull(7, APP)}))
    outputs = tmp_path / "outputs"

    class Answer:
        status = 200

        def read(self) -> bytes:
            return json.dumps({"id": 265009420, "type": "Bot"}).encode()

        def __enter__(self) -> "Answer":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def opened(opener: object, request: urllib.request.Request, data: object = None, timeout: float = 0) -> Answer:
        if code == 404:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", Message(), None)
        return Answer()

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", opened)
    environ = {
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": COMMIT,
        "GITHUB_REF": "refs/pull/7/merge",
        "GITHUB_ACTOR": APP,
        "GITHUB_TRIGGERING_ACTOR": APP,
        "JOB_WORKFLOW_REF": ci_runner_trust.EXECUTOR,
        "POOL": "light",
        "GH_TOKEN": token,
        "GITHUB_OUTPUT": str(outputs),
    }
    assert ci_runner_trust.admit_command(environ, protect(tmp_path)) == 0
    assert (
        outputs.read_text()
        == f"runner={runner}\nrepository={REPOSITORY}\ncommit={COMMIT}\nauthoritative={'true' if reason == 'admitted' else ''}\n"
    )
    assert capsys.readouterr().out == f"Admission: {runner} for {REPOSITORY} at {COMMIT}: {reason}\n"


def admit_in(root: Path, event: str | None, policy: str | None, missing: str = "") -> tuple[str, str, str]:
    path = root / "event.json"
    if event is not None:
        path.write_text(event)
    if policy is not None:
        protect(root, policy)
    environ = {
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_PATH": str(path),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": COMMIT,
        "GITHUB_REF": "refs/pull/7/merge",
        "GITHUB_ACTOR": "nestorcolt",
        "GITHUB_TRIGGERING_ACTOR": "nestorcolt",
        "JOB_WORKFLOW_REF": ci_runner_trust.EXECUTOR,
        "POOL": "light",
        "GH_TOKEN": "",
        "GITHUB_OUTPUT": str(root / "outputs"),
    }
    environ.pop(missing, None)
    assert ci_runner_trust.admit_command(environ, root) == 0
    repository, commit = environ.get("GITHUB_REPOSITORY", ""), environ.get("GITHUB_SHA", "")
    return (root / "outputs").read_text(), repository, commit


@pytest.mark.feature("runner-trust-admit-command")
@pytest.mark.parametrize("event", [None, "{", "[]", '"pull_request"'])
def test_the_admit_command_falls_back_to_hosted_without_an_event_object(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], event: str | None
) -> None:
    outputs, _, _ = admit_in(tmp_path, event, "")
    assert outputs == f"runner=ubuntu-latest\nrepository={REPOSITORY}\ncommit={COMMIT}\nauthoritative=\n"
    reason = "the event file could not be read"
    assert capsys.readouterr().out == f"Admission: ubuntu-latest for {REPOSITORY} at {COMMIT}: {reason}\n"


@pytest.mark.feature("runner-trust-admit-command")
@pytest.mark.parametrize("policy", [None, "{", json.dumps({"actors": ACTORS}), json.dumps(ACTORS + ["stranger"])])
def test_the_admit_command_falls_back_to_hosted_without_the_protected_actor_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], policy: str | None
) -> None:
    outputs, _, _ = admit_in(tmp_path, json.dumps({"pull_request": pull(7, "nestorcolt")}), policy)
    assert outputs == f"runner=ubuntu-latest\nrepository={REPOSITORY}\ncommit={COMMIT}\nauthoritative=\n"
    reason = "the protected actor list could not be read"
    assert capsys.readouterr().out == f"Admission: ubuntu-latest for {REPOSITORY} at {COMMIT}: {reason}\n"


@pytest.mark.feature("runner-trust-admit-command")
@pytest.mark.parametrize(
    ("missing", "reason"),
    [
        ("GITHUB_EVENT_PATH", "the event file could not be read"),
        ("GITHUB_EVENT_NAME", "the unnamed event never reaches a home lab runner"),
        ("GITHUB_REPOSITORY", "an unnamed repository is not a protected repository"),
        ("GITHUB_SHA", "the run names no full commit"),
        ("GITHUB_ACTOR", "the run names no actor or triggering actor"),
        ("GITHUB_TRIGGERING_ACTOR", "the run names no actor or triggering actor"),
        ("JOB_WORKFLOW_REF", f"the executor runs as an unnamed workflow, not {ci_runner_trust.EXECUTOR}"),
        ("POOL", "pool '' is not light, standard, batch or queue"),
        ("GH_TOKEN", "provenance could not be proven: PermissionError('the admission holds no App token')"),
    ],
)
def test_the_admit_command_falls_back_to_hosted_when_a_variable_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], missing: str, reason: str
) -> None:
    def refuse(opener: object, request: urllib.request.Request, data: object = None, timeout: float = 0) -> object:
        raise AssertionError(f"admission without a token asked {request.full_url}")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", refuse)
    event = json.dumps({"pull_request": pull(7, "nestorcolt")})
    outputs, repository, commit = admit_in(tmp_path, event, "", missing)
    assert outputs == f"runner=ubuntu-latest\nrepository={repository}\ncommit={commit}\nauthoritative=\n"
    assert capsys.readouterr().out == f"Admission: ubuntu-latest for {repository} at {commit}: {reason}\n"


@pytest.mark.feature("runner-trust-admit-command")
def test_the_admit_command_reads_the_pushed_ref_of_a_queue_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, answers = queue_push(["nestorcolt", "agenticore-app[bot]"])

    def fake(token: str) -> Callable[[str], tuple[int, object]]:
        return github(answers)

    monkeypatch.setattr(ci_runner_trust, "_github", fake)
    event = tmp_path / "event.json"
    event.write_text(json.dumps(case.payload))
    environ = {
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": case.sha,
        "GITHUB_REF": case.ref,
        "GITHUB_ACTOR": QUEUE,
        "GITHUB_TRIGGERING_ACTOR": QUEUE,
        "JOB_WORKFLOW_REF": ci_runner_trust.EXECUTOR,
        "POOL": "light",
        "GH_TOKEN": "installation-value",
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
    }
    assert ci_runner_trust.admit_command(environ, protect(tmp_path)) == 0
    outputs = (tmp_path / "outputs").read_text()
    assert outputs == f"runner=anton-oss-light\nrepository={REPOSITORY}\ncommit={case.sha}\nauthoritative=true\n"


@pytest.mark.feature("runner-trust-admit-command")
def test_the_admit_command_reads_no_working_directory_file_without_an_event_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "XXXX").write_text(json.dumps({"pull_request": pull(7, "nestorcolt")}))
    outputs, _, _ = admit_in(tmp_path, None, "", "GITHUB_EVENT_PATH")
    assert outputs == f"runner=ubuntu-latest\nrepository={REPOSITORY}\ncommit={COMMIT}\nauthoritative=\n"
    reason = "the event file could not be read"
    assert capsys.readouterr().out == f"Admission: ubuntu-latest for {REPOSITORY} at {COMMIT}: {reason}\n"


def test_protected_loader_reads_only_dev_approvals():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/runner-trust.yml").read_text())
    job = workflow["jobs"]["actors"]
    assert job["runs-on"] == "ubuntu-latest"
    checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "dev"
    assert checkout["with"]["repository"] == "the-cloud-clockwork/agentihooks"
    assert any("trusted-actors.json" in step.get("run", "") for step in job["steps"])
    assert ci_runner_trust.check({"runner-trust.yml": workflow}, ACTORS) == []


def test_actor_loader_cannot_import_checkout_modules(tmp_path):
    import json
    import shlex
    import subprocess
    import sys
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/runner-trust.yml").read_text())
    command = workflow["jobs"]["actors"]["steps"][-1]["run"].split(" >> ")[0]
    (tmp_path / "json.py").write_text('raise RuntimeError("untrusted checkout module executed")')
    (tmp_path / "pathlib.py").write_text('raise RuntimeError("untrusted checkout module executed")')
    policy = tmp_path / ".github/workflows/trusted-actors.json"
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"}))
    result = subprocess.run([sys.executable, *shlex.split(command)[1:]], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    outputs = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert json.loads(outputs["actors"]) == ACTORS + ["github-merge-queue[bot]"]
    assert json.loads(outputs["queue_actor"]) == "github-merge-queue[bot]"


@pytest.mark.feature("runner-trust-isolated-path-run")
def test_an_isolated_path_run_imports_the_executor_from_its_own_checkout(tmp_path: Path) -> None:
    source = Path(ci_runner_trust.__file__).resolve().parent
    checkout = protect(tmp_path / "trust") / "scripts"
    shutil.copytree(source / "ci_executor", checkout / "ci_executor", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("__init__.py", "gh_config.py", "ci_runner_trust.py"):
        shutil.copy(source / name, checkout / name)
    package = checkout / "ci_executor" / "__init__.py"
    package.write_text(package.read_text() + '\nprint(f"executor={__file__}", file=__import__("sys").stderr)\n')
    caller_root = tmp_path / "caller"
    (caller_root / "scripts").mkdir(parents=True)
    (caller_root / "scripts" / "__init__.py").write_text('raise RuntimeError("decoy scripts imported")\n')
    root = protect(tmp_path / "root")
    (root / ".github/workflows" / ci_runner_trust.EXECUTOR_FILE).write_text(yaml.safe_dump(executor()))
    (root / ".github/workflows/tests.yml").write_text(yaml.safe_dump(caller()))
    result = subprocess.run(
        [sys.executable, "-I", str(checkout / "ci_runner_trust.py"), "--root", str(root)],
        cwd=caller_root,
        env={"PATH": os.environ.get("PATH", ""), "GITHUB_ACTIONS": "true"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert "ModuleNotFoundError" not in result.stderr
    assert "decoy scripts imported" not in result.stderr
    assert f"executor={package.resolve()}" in result.stderr.splitlines()
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0].endswith(" 0 problems")


@pytest.mark.parametrize("override", ["extra-step", "replace-command", "change-ref", "change-output", "workflow-env"])
def test_loader_cannot_override_protected_actor_data(override):
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    loader = yaml.safe_load((root / ".github/workflows/runner-trust.yml").read_text())
    job = loader["jobs"]["actors"]
    if override == "extra-step":
        job["steps"].append({"run": 'echo \'actors=["stranger"]\' >> "$GITHUB_OUTPUT"'})
    elif override == "replace-command":
        job["steps"][-1]["run"] += '\necho \'actors=["stranger"]\' >> "$GITHUB_OUTPUT"'
    elif override == "change-ref":
        job["steps"][0]["with"]["ref"] = "${{ github.sha }}"
    elif override == "change-output":
        job["outputs"]["actors"] = '["stranger"]'
    else:
        loader["env"] = {"GITHUB_OUTPUT": "override"}
    problems = ci_runner_trust.check({"runner-trust.yml": loader}, ACTORS)
    assert any(isinstance(problem, str) and "runner-trust.yml" in problem.lower() for problem in problems)


@pytest.mark.parametrize(
    "actors",
    [
        tuple(ACTORS),
        [],
        ["operator", "app[bot]", "app[bot]"],
        ["operator", "second", "app[bot]"],
        ["invalid/name", "one[bot]", "two[bot]"],
        [7, "one[bot]", "two[bot]"],
    ],
)
def test_malformed_actor_approvals_fail_closed(actors):
    with pytest.raises(ValueError, match="trusted actors"):
        ci_runner_trust.validate_actors(actors)


def test_workflow_gate_validates_its_actor_input():
    with pytest.raises(ValueError, match="trusted actors"):
        ci_runner_trust.check({}, ACTORS + ["stranger"])


def test_approved_usernames_can_contain_uppercase():
    assert ci_runner_trust.validate_actors(["Operator", "One[bot]", "Two[bot]"]) == ["Operator", "One[bot]", "Two[bot]"]


def test_separately_scoped_queue_identity_can_contain_uppercase():
    policy = {"actors": ACTORS, "queue_actor": "Queue[bot]"}
    assert ci_runner_trust.validate_actors(policy) == ACTORS + ["Queue[bot]"]


def selector(pool="anton-oss"):
    return (
        "${{ (github.event_name != 'pull_request_target' && "
        "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && "
        'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.actor) && '
        'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor) || '
        "(github.event_name == 'merge_group' || github.event_name == 'push' && github.ref == 'refs/heads/dev') && "
        "github.actor == 'github-merge-queue[bot]' && github.triggering_actor == 'github-merge-queue[bot]') && '"
        + pool
        + "' || 'ubuntu-latest' }}"
    )


@pytest.mark.parametrize("pool", ["anton-oss", "anton-oss-light", "anton-oss-batch"])
def test_safe_pool_selector_passes_without_job_admission_skip(pool):
    candidate = {
        "on": {"pull_request": {}, "push": {}, "merge_group": {}},
        "jobs": {"test": {"runs-on": selector(pool)}},
    }
    assert (
        ci_runner_trust.check({"test.yml": candidate}, {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"})
        == []
    )


@pytest.mark.parametrize("pool", ["anton-oss", "anton-oss-light", "anton-oss-batch"])
def test_selector_preserves_the_existing_contract_by_default(pool):
    policy = {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"}
    assert ci_runner_trust.selector(policy, pool) == selector(pool)


@pytest.mark.parametrize("pool", ["anton-oss", "anton-oss-light", "anton-oss-batch"])
def test_safe_queue_rerun_selector_passes_without_job_admission_skip(pool):
    runner = selector(pool).replace(
        "github.triggering_actor == 'github-merge-queue[bot]'",
        "(github.triggering_actor == 'github-merge-queue[bot]' || "
        'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor))',
    )
    candidate = {
        "on": {"pull_request": {}, "push": {}, "merge_group": {}},
        "jobs": {"test": {"runs-on": runner}},
    }
    assert (
        ci_runner_trust.check({"test.yml": candidate}, {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"})
        == []
    )


@pytest.mark.parametrize("reruns", [False, True])
def test_the_docker_routed_batch_selector_passes_runner_trust(reruns):
    policy = {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"}
    runner = ci_runner_trust.selector(policy, "anton-oss-batch", trusted_reruns=reruns, docker=True)
    expected = selector("anton-oss-batch").replace(
        "&& 'anton-oss-batch' ||",
        "&& (needs.mutation-plan.outputs.docker == 'true' && 'anton-oss' || 'anton-oss-batch') ||",
    )
    if reruns:
        expected = expected.replace(
            "github.triggering_actor == 'github-merge-queue[bot]'",
            "(github.triggering_actor == 'github-merge-queue[bot]' || "
            'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor))',
        )
    assert runner == expected
    assert ci_runner_trust.check({"test.yml": {"jobs": {"test": {"runs-on": runner}}}}, policy) == []


def test_no_pool_but_batch_takes_a_docker_route():
    policy = {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"}
    for pool in ("anton-oss", "anton-oss-light"):
        runner = selector(pool).replace(
            f"&& '{pool}' ||", f"&& (needs.mutation-plan.outputs.docker == 'true' && 'anton-oss' || '{pool}') ||"
        )
        assert ci_runner_trust.check({"test.yml": {"jobs": {"test": {"runs-on": runner}}}}, policy)


def test_the_default_selector_names_the_plain_pool():
    policy = {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"}
    assert ci_runner_trust.selector(policy, "anton-oss") == selector()


@pytest.mark.parametrize("replace", ["actor", "trigger", "target", "fork", "queue-ref", "outsider", "fallback", "pool"])
@pytest.mark.parametrize("reruns", [False, True])
def test_selector_cannot_loosen_actor_or_event_policy(replace, reruns):
    runner = selector()
    if reruns:
        runner = runner.replace(
            "github.triggering_actor == 'github-merge-queue[bot]'",
            "(github.triggering_actor == 'github-merge-queue[bot]' || "
            'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor))',
        )
    changes = {
        "actor": (
            'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.actor) && ',
            "",
        ),
        "trigger": (
            'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor) || ',
            "true || ",
        ),
        "target": ("github.event_name != 'pull_request_target' && ", ""),
        "fork": ("github.event.pull_request.head.repo.full_name == github.repository", "true"),
        "queue-ref": ("github.ref == 'refs/heads/dev'", "true"),
        "outsider": ('"nestorcolt"', '"stranger"'),
        "fallback": ("'ubuntu-latest'", "'anton-oss'"),
        "pool": ("'anton-oss'", "'anton-other'"),
    }
    before, after = changes[replace]
    runner = runner.replace(before, after)
    assert ci_runner_trust.check(
        {"test.yml": {"jobs": {"test": {"runs-on": runner}}}},
        {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"},
    )


def test_selector_is_graded_against_base_approvals_instead_of_head_literals():
    policy = {
        "actors": ["different-owner", "agenticore-app[bot]", "tcc-main-ci[bot]"],
        "queue_actor": "github-merge-queue[bot]",
    }
    assert ci_runner_trust.check({"test.yml": {"jobs": {"test": {"runs-on": selector()}}}}, policy)


def test_runner_cli_accepts_the_selector_only_with_protected_policy_metadata(tmp_path):
    import json

    import yaml

    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "trusted-actors.json").write_text(
        json.dumps({"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"})
    )
    (folder / "selected.yml").write_text(yaml.safe_dump({"jobs": {"test": {"runs-on": selector()}}}))
    assert ci_runner_trust.main(["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "guard", ["${{ " + GUARD + " }}", "${{" + GUARD + "}}", GUARD + " && (true)", GUARD + " && ((true))"]
)
def test_valid_expression_wrappers_and_tighter_conditions_are_allowed(guard):
    candidate = workflow(guard=guard)
    candidate["jobs"]["build"]["needs"] = "runner-trust"
    assert ci_runner_trust.check({"build.yml": candidate}, ACTORS) == []


@pytest.mark.parametrize(
    "guard",
    [
        GUARD.replace("'pull_request_target'", "'workflow_dispatch'"),
        GUARD.replace("'pull_request_target'", "' pull_request_target '"),
        GUARD + " && ",
        GUARD + " && true || true",
        GUARD + " && )(",
        GUARD + " && ((true)",
        GUARD + " && true?",
        GUARD + " && true}",
        GUARD + " && true{",
        GUARD + ' && "true"',
    ],
)
def test_changed_event_literals_and_invalid_additional_conditions_are_red(guard):
    assert ci_runner_trust.check({"build.yml": workflow(guard=guard)}, ACTORS)


def test_unclosed_github_expression_wrapper_is_not_a_valid_actor_guard():
    assert ci_runner_trust.check({"build.yml": workflow(guard="${{" + GUARD + "xx")}, ACTORS)


def test_queue_actor_needs_event_constraints_for_both_identities():
    core_guard = (
        "github.event_name != 'pull_request_target' && "
        "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && "
        "contains(fromJSON(needs.runner-trust.outputs.actors), github.actor) && "
        "contains(fromJSON(needs.runner-trust.outputs.actors), github.triggering_actor)"
    )
    assert ci_runner_trust.check({"build.yml": workflow(guard=core_guard)}, ACTORS)


def test_policy_records_two_apps_and_the_separately_scoped_queue_actor():
    policy = {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"}
    assert ci_runner_trust.validate_actors(policy) == ACTORS + ["github-merge-queue[bot]"]


@pytest.mark.parametrize(
    "queue", [None, "nestorcolt", "agenticore-app[bot]", "not/a/bot[bot]", "queue\nactors=[stranger]"]
)
def test_invalid_queue_identity_cannot_poison_protected_outputs(queue):
    with pytest.raises(ValueError, match="trusted actors"):
        ci_runner_trust.validate_actors({"actors": ACTORS, "queue_actor": queue})


@pytest.mark.parametrize("identity", ["github.actor", "github.triggering_actor"])
def test_queue_scope_guard_is_required_for_each_actor(identity):
    clause = (
        f"({identity} != fromJSON(needs.runner-trust.outputs.queue_actor) || github.event_name == 'merge_group' || "
        "(github.event_name == 'push' && github.ref == 'refs/heads/dev'))"
    )
    guard = GUARD.replace(clause + " && ", "").removesuffix(" && " + clause)
    assert ci_runner_trust.check({"build.yml": workflow(guard=guard)}, ACTORS)


@pytest.mark.parametrize("replacement", ["'pull_request'", "'workflow_dispatch'"])
def test_queue_actor_cannot_be_admitted_for_other_events(replacement):
    guard = GUARD.replace("'merge_group'", replacement)
    assert ci_runner_trust.check({"build.yml": workflow(guard=guard)}, ACTORS)


def test_queue_actor_cannot_be_admitted_on_an_unprotected_push_ref():
    guard = GUARD.replace("'refs/heads/dev'", "'refs/heads/other'")
    assert ci_runner_trust.check({"build.yml": workflow(guard=guard)}, ACTORS)


@pytest.mark.parametrize(
    "policy",
    [
        {"actors": ACTORS},
        {"queue_actor": "github-merge-queue[bot]"},
        {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]", "override": "stranger"},
    ],
)
def test_incomplete_or_extended_policy_is_not_an_approval(policy):
    with pytest.raises(ValueError, match="trusted actors"):
        ci_runner_trust.validate_actors(policy)


def test_queue_policy_cannot_nest_another_policy_as_the_app_list():
    policy = {"actors": {"actors": ACTORS, "queue_actor": "inner[bot]"}, "queue_actor": "outer[bot]"}
    with pytest.raises(ValueError, match="trusted actors"):
        ci_runner_trust.validate_actors(policy)


@pytest.mark.parametrize("events", ["pull_request_target", {True: {"pull_request_target": {}}}])
def test_all_yaml_target_trigger_forms_are_rejected(events):
    candidate = workflow()
    if isinstance(events, dict):
        del candidate["on"]
        candidate.update(events)
    else:
        candidate["on"] = events
    assert ci_runner_trust.check({"build.yml": candidate}, ACTORS)


def test_every_job_after_a_hosted_or_reusable_job_is_checked():
    candidate = {
        "jobs": {
            "hosted": {"runs-on": "ubuntu-latest"},
            "call": {"uses": "./.github/workflows/other.yml"},
            "private": {"runs-on": "anton"},
        }
    }
    problems = ci_runner_trust.check(
        {"build.yml": candidate, "other.yml": {"jobs": {"hosted": {"runs-on": "ubuntu-latest"}}}}, ACTORS
    )
    assert len(problems) == 1
    assert "build.yml/private" in problems[0]


def test_unknown_local_reusable_workflow_names_the_ungraded_job():
    problems = ci_runner_trust.check(
        {"build.yml": {"jobs": {"call": {"uses": "./.github/workflows/missing.yml"}}}}, ACTORS
    )
    assert len(problems) == 1
    assert "build.yml/call" in problems[0] and "missing.yml" in problems[0]


SHARED_SEMGREP = "The-Cloud-Clockwork/.github/.github/workflows/semgrep-reusable.yml@main"
POLICY = {"actors": ACTORS, "queue_actor": "github-merge-queue[bot]"}


def test_shared_workflow_call_passes_with_a_hosted_runner_input() -> None:
    candidate = {
        "on": {"pull_request": {}},
        "jobs": {"scan": {"uses": SHARED_SEMGREP, "with": {"runs_on": "ubuntu-latest"}}},
    }
    assert ci_runner_trust.check({"test.yml": candidate}, POLICY) == []


@pytest.mark.feature("runner-trust-shared-workflow-hosted-only")
@pytest.mark.parametrize("pool", ["anton-oss-light", "anton-oss", "anton-oss-batch"])
def test_a_home_lab_label_never_passes_into_a_shared_reusable_workflow(pool: str) -> None:
    guarded = {"needs": ["runner-trust"], "if": GUARD}
    for runner in (pool, selector(pool)):
        for extra in ({}, guarded):
            call = {"uses": SHARED_SEMGREP, "with": {"runs_on": runner}, **extra}
            jobs = {"runner-trust": {"uses": ci_runner_trust.LOADER}, "scan": call}
            problems = ci_runner_trust.check({"test.yml": {"on": {"push": {}}, "jobs": jobs}}, POLICY)
            assert len(problems) == 1 and "test.yml/scan" in problems[0]


OUTSIDE = ["workflow_run", "issue_comment", "pull_request_review", "pull_request_review_comment", "issues", "fork"]


def started_by(event: str, job: dict[str, Any]) -> dict[str, Any]:
    return {"on": {event: {}}, "jobs": {"build": job}}


def outside_problem(event: str, key: str = "build.yml/build") -> str:
    return (
        f"{key}: an outside pull request or account can start it through {event}, "
        "which the choice of runner cannot tell apart, so it stays on a hosted runner"
    )


@pytest.mark.feature("outside-events-never-reach-home")
@pytest.mark.parametrize("event", OUTSIDE)
def test_a_job_an_outside_event_can_start_never_takes_the_home_choice(event: str) -> None:
    home = {"runs-on": selector("anton-oss-light")}
    call = {
        "uses": ci_runner_trust.EXECUTOR_CALL,
        "with": {"pool": "light", "command": "true"},
        "secrets": {name: "${{ secrets." + name + " }}" for name in ci_runner_trust.EXECUTOR_SECRETS},
    }
    for job in (home, call):
        assert ci_runner_trust.check({"build.yml": started_by(event, job)}, POLICY) == [outside_problem(event)]
    guarded = {**workflow(), "on": {event: {}}}
    assert ci_runner_trust.check({"build.yml": guarded}, POLICY) == [outside_problem(event)]
    assert ci_runner_trust.check({"build.yml": started_by(event, {"runs-on": "ubuntu-latest"})}, POLICY) == []


@pytest.mark.feature("outside-events-never-reach-home")
@pytest.mark.parametrize("on", ["issue_comment", ["push", "issue_comment"], {"push": {}, "issue_comment": {}}])
def test_an_outside_event_beside_an_own_one_is_red_in_every_trigger_form(on: object) -> None:
    for key in ("on", True):
        candidate = {key: on, "jobs": {"build": {"runs-on": selector()}}}
        assert ci_runner_trust.check({"build.yml": candidate}, POLICY) == [outside_problem("issue_comment")]


@pytest.mark.feature("outside-events-never-reach-home")
def test_an_outside_event_reaches_the_jobs_of_every_called_workflow() -> None:
    call = {"uses": "./.github/workflows/middle.yml"}
    workflows = {
        "build.yml": started_by("workflow_run", call),
        "middle.yml": started_by("workflow_call", {"uses": "./.github/workflows/last.yml"}),
        "last.yml": started_by("workflow_call", {"runs-on": selector()}),
    }
    assert ci_runner_trust.check(workflows, POLICY) == [outside_problem("workflow_run", "last.yml/build")]
    workflows["build.yml"] = started_by("push", call)
    assert ci_runner_trust.check(workflows, POLICY) == []


@pytest.mark.feature("outside-events-never-reach-home")
@pytest.mark.parametrize(
    "event",
    ["push", "schedule", "workflow_dispatch", "repository_dispatch", "release", "merge_group", "pull_request"],
)
def test_an_event_whose_source_the_choice_proves_may_reach_home(event: str) -> None:
    assert ci_runner_trust.check({"build.yml": started_by(event, {"runs-on": selector()})}, POLICY) == []


@pytest.mark.parametrize(
    ("uses", "runner"),
    [
        (SHARED_SEMGREP, None),
        (SHARED_SEMGREP, "anton-oss-light"),
        (SHARED_SEMGREP, "self-hosted"),
        (SHARED_SEMGREP, "${{ inputs.runner }}"),
        (SHARED_SEMGREP, selector("anton-oss-light").replace("github.triggering_actor) ||", "github.actor) ||")),
        ("someone/else/.github/workflows/semgrep-reusable.yml@main", "ubuntu-latest"),
        ("The-Cloud-Clockwork/.github/.github/workflows/docker-publish-reusable.yml@main", "ubuntu-latest"),
        ("The-Cloud-Clockwork/.github/.github/workflows/semgrep-reusable.yml@feature", "ubuntu-latest"),
        ("The-Cloud-Clockwork/.github/.github/workflows/Semgrep-Reusable.yml@MAIN", "ubuntu-latest"),
        ("The-Cloud-Clockwork/.github/.github/workflows/x/../semgrep-reusable.yml@main", "ubuntu-latest"),
        ("The-Cloud-Clockwork/agentihooks/.github/workflows/semgrep.yml@dev", "ubuntu-latest"),
    ],
)
def test_other_remote_calls_and_untrusted_runner_inputs_are_red(uses, runner):
    call = {"uses": uses} if runner is None else {"uses": uses, "with": {"runs_on": runner}}
    problems = ci_runner_trust.check({"test.yml": {"on": {"pull_request": {}}, "jobs": {"scan": call}}}, POLICY)
    assert len(problems) == 1 and "test.yml/scan" in problems[0]


def test_loader_name_is_optional_and_does_not_change_admission():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    loader = yaml.safe_load((root / ".github/workflows/runner-trust.yml").read_text())
    del loader["name"]
    assert ci_runner_trust.check({"runner-trust.yml": loader, "empty.yaml": {}}, ACTORS) == []


def test_runner_cli_discovers_both_yaml_suffixes_and_reports_full_counts(tmp_path, monkeypatch, capsys):
    import json

    import yaml

    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "trusted-actors.json").write_text(json.dumps(ACTORS))
    (folder / "first.yml").write_text(
        yaml.safe_dump({"jobs": {"hosted": {"runs-on": "ubuntu-latest"}, "private": {"runs-on": "anton"}}})
    )
    (folder / "second.yaml").write_text(yaml.safe_dump({"jobs": {"private": {"runs-on": ["self-hosted", "linux"]}}}))
    (folder / "empty.yaml").write_text("")
    monkeypatch.chdir(tmp_path)
    assert ci_runner_trust.main([]) == 1
    output = capsys.readouterr().out
    assert "3 workflows, 3 jobs, 2 problems" in output
    assert "::error::first.yml/private" in output
    assert "::error::second.yaml/private" in output


@pytest.mark.feature("protected-execution-admission-only")
@pytest.mark.parametrize(
    ("actor", "head"), [("nestorcolt", REPOSITORY), ("stranger", REPOSITORY), ("nestorcolt", "outside/fork")]
)
def test_admission_authority_requires_an_admitted_actor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, actor: str, head: str
) -> None:
    case = source(actor=actor, triggering_actor=actor, payload={"pull_request": pull(7, "nestorcolt", head)})

    def fake(token: str) -> Callable[[str], tuple[int, object]]:
        return github({"orgs/the-cloud-clockwork/members/nestorcolt": (204, None)})

    monkeypatch.setattr(ci_runner_trust, "_github", fake)
    event = tmp_path / "event.json"
    event.write_text(json.dumps(case.payload))
    output = tmp_path / "outputs"
    environ = {
        "GITHUB_EVENT_NAME": case.event,
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_REPOSITORY": case.repository,
        "GITHUB_SHA": case.sha,
        "GITHUB_REF": case.ref,
        "GITHUB_ACTOR": actor,
        "GITHUB_TRIGGERING_ACTOR": actor,
        "JOB_WORKFLOW_REF": case.workflow_ref,
        "POOL": "light",
        "GH_TOKEN": "installation-value",
        "GITHUB_OUTPUT": str(output),
    }
    assert ci_runner_trust.admit_command(environ, protect(tmp_path)) == 0
    returned = dict(line.split("=", 1) for line in output.read_text().splitlines())
    accepted = actor == "nestorcolt" and head == REPOSITORY
    assert returned["authoritative"] == ("true" if accepted else "")
    assert returned["runner"] == ("anton-oss-light" if accepted else "ubuntu-latest")
    assert returned["commit"] == COMMIT


@pytest.mark.feature("protected-execution-admission-only")
def test_admission_only_call_uses_the_existing_read_grant_and_app_pair() -> None:
    assert ci_runner_trust.executor_call(caller(recipe="admission")["jobs"]["unit"])
