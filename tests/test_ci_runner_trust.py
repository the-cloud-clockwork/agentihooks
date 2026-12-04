import json
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_runner_trust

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


@pytest.mark.parametrize("runner", ["ubuntu-latest", selector("anton-oss-light"), selector("anton-oss")])
def test_shared_workflow_call_passes_with_a_hosted_or_trusted_runner_input(runner):
    candidate = {"on": {"pull_request": {}}, "jobs": {"scan": {"uses": SHARED_SEMGREP, "with": {"runs_on": runner}}}}
    assert ci_runner_trust.check({"test.yml": candidate}, POLICY) == []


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
        ("The-Cloud-Clockwork/.github/.github/workflows/x/../semgrep-reusable.yml@main", "ubuntu-latest"),
        ("The-Cloud-Clockwork/agentihooks/.github/workflows/semgrep.yml@dev", "ubuntu-latest"),
    ],
)
def test_other_remote_calls_and_untrusted_runner_inputs_are_red(uses, runner):
    call = {"uses": uses} if runner is None else {"uses": uses, "with": {"runs_on": runner}}
    problems = ci_runner_trust.check({"test.yml": {"on": {"pull_request": {}}, "jobs": {"scan": call}}}, POLICY)
    assert len(problems) == 1 and "test.yml/scan" in problems[0]


DOCS_SANITY = "The-Cloud-Clockwork/agentihooks/.github/workflows/docs-sanity.yml@main"


@pytest.mark.feature("runner-trust-hosted-only-docs-sanity")
def test_hosted_only_docs_sanity_call_passes_without_a_runner_input() -> None:
    job = {"uses": DOCS_SANITY, "with": {"paths": "docs"}, "secrets": "inherit"}
    candidate = {"on": {"pull_request": {}}, "jobs": {"docs-sanity": job}}
    assert ci_runner_trust.check({"ci.yml": candidate}, POLICY) == []


@pytest.mark.feature("runner-trust-hosted-only-docs-sanity")
def test_hosted_only_docs_sanity_call_follows_hosted_policy_under_a_target_event() -> None:
    candidate = {"on": {"pull_request_target": {}}, "jobs": {"docs-sanity": {"uses": DOCS_SANITY}}}
    hosted = {"on": {"pull_request_target": {}}, "jobs": {"plain": {"runs-on": "ubuntu-latest"}}}
    assert ci_runner_trust.check({"ci.yml": candidate}, POLICY) == []
    assert ci_runner_trust.check({"ci.yml": hosted}, POLICY) == []


@pytest.mark.parametrize(
    "uses",
    [
        "The-Cloud-Clockwork/agentihooks/.github/workflows/docs-sanity.yml@dev",
        "The-Cloud-Clockwork/agentihooks/.github/workflows/docs-sanity-check.yml@main",
        "someone/agentihooks/.github/workflows/docs-sanity.yml@main",
        "The-Cloud-Clockwork/agentihooks/.github/workflows/docs-sanity.yml@MAIN",
        "The-Cloud-Clockwork/agentihooks/.github/workflows/Docs-Sanity.yml@main",
        "The-Cloud-Clockwork/agentihooks/.GitHub/workflows/docs-sanity.yml@main",
        "The-Cloud-Clockwork/agentihooks",
    ],
)
@pytest.mark.feature("runner-trust-hosted-only-docs-sanity")
def test_docs_sanity_lookalike_calls_are_red(uses: str) -> None:
    candidate = {"on": {"pull_request": {}}, "jobs": {"docs-sanity": {"uses": uses}}}
    problems = ci_runner_trust.check({"ci.yml": candidate}, POLICY)
    assert len(problems) == 1 and "ci.yml/docs-sanity" in problems[0]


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


EXECUTOR = "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@refs/heads/main"
EXECUTOR_YAML = """\
name: Protected execution

on:
  workflow_call:
    inputs:
      pool:
        type: string
        required: true
      command:
        type: string
        required: true

permissions:
  contents: read

jobs:
  admission:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    outputs:
      runner: ${{ steps.admit.outputs.runner }}
      repository: ${{ steps.admit.outputs.repository }}
      commit: ${{ steps.admit.outputs.commit }}
    steps:
      - name: Mint the organization membership reader
        id: token
        uses: actions/create-github-app-token@v3.2.0
        continue-on-error: true
        with:
          client-id: ${{ secrets.TCC_CI_CLIENT_ID }}
          private-key: ${{ secrets.TCC_CI_APP_PRIVATE_KEY }}
          owner: ${{ github.repository_owner }}
          permission-members: read
      - uses: actions/checkout@v4
        with:
          repository: the-cloud-clockwork/agentihooks
          ref: ${{ job.workflow_sha }}
          sparse-checkout: scripts/ci_runner_trust.py
          sparse-checkout-cone-mode: false
          persist-credentials: false
      - name: Admit only proven organization code
        id: admit
        env:
          GH_TOKEN: ${{ steps.token.outputs.token }}
          POOL: ${{ inputs.pool }}
          WORKFLOW_REF: ${{ job.workflow_ref }}
        run: python3 -I scripts/ci_runner_trust.py --admit >> "$GITHUB_OUTPUT"

  execute:
    needs: admission
    runs-on: ${{ needs.admission.outputs.runner }}
    timeout-minutes: 60
    steps:
      - uses: actions/checkout@v4
        with:
          repository: ${{ needs.admission.outputs.repository }}
          ref: ${{ needs.admission.outputs.commit }}
          persist-credentials: false
      - name: Refuse any commit but the admitted one
        env:
          COMMIT: ${{ needs.admission.outputs.commit }}
        run: test "$(git rev-parse HEAD)" = "$COMMIT"
      - name: Run the caller command
        env:
          COMMAND: ${{ inputs.command }}
        run: bash -eo pipefail -c "$COMMAND"
"""
CONTRACT = "protected-execution.yml: protected executor may not change how it admits, allocates or checks out"
LOOKALIKE = "ci.yml/unit: runner trust requires the protected executor identity with only its declared inputs"
UNGUARDED = "runner trust requires protected actors, triggering actor, same repository and no target event"
REPOSITORY = "the-cloud-clockwork/agentihooks"
BASE, QUEUED, HEAD = "a" * 40, "b" * 40, "c" * 40
QUEUE_BOT = "github-merge-queue[bot]"
FAKE_APP = "users/agenticore-app%5Bbot%5D"
Routes = dict[str, tuple[int, Any]]


def executor() -> dict[Any, Any]:
    return yaml.safe_load(EXECUTOR_YAML)


class FakeGitHub:
    def __init__(self, routes: Routes | None = None) -> None:
        self.routes: Routes = {
            "orgs/the-cloud-clockwork/members/nestorcolt": (204, None),
            FAKE_APP: (200, {"login": "agenticore-app[bot]", "id": 265009420, "type": "Bot"}),
            "users/tcc-main-ci%5Bbot%5D": (200, {"login": "tcc-main-ci[bot]", "id": 339839781, "type": "Bot"}),
            **(routes or {}),
        }

    def __call__(self, path: str) -> tuple[int, Any]:
        return self.routes.get(path, (404, None))


def environ(**changes: str) -> dict[str, str]:
    return {
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": HEAD,
        "GITHUB_REF": "refs/pull/7/merge",
        "GITHUB_ACTOR": "nestorcolt",
        "GITHUB_TRIGGERING_ACTOR": "nestorcolt",
        "WORKFLOW_REF": EXECUTOR,
        "POOL": "standard",
        **changes,
    }


def decided(tmp_path: Path, source: dict[str, str], event: dict[str, Any], api: ci_runner_trust.Api) -> str:
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event))
    return ci_runner_trust.decide({**source, "GITHUB_EVENT_PATH": str(path)}, api)


def pull(author: str = "nestorcolt", head: str = REPOSITORY, merged: str = "") -> dict[str, Any]:
    found: dict[str, Any] = {"user": {"login": author}, "head": {"repo": {"full_name": head}}}
    if merged:
        found["merge_commit_sha"] = merged
    return found


@pytest.mark.parametrize(
    ("pool", "label"), [("light", "anton-oss-light"), ("standard", "anton-oss"), ("batch", "anton-oss-batch")]
)
@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_member_pull_request_from_the_same_repository_reaches_its_pool(tmp_path: Path, pool: str, label: str) -> None:
    assert decided(tmp_path, environ(POOL=pool), {"pull_request": pull()}, FakeGitHub()) == label


@pytest.mark.parametrize("app", ["agenticore-app[bot]", "tcc-main-ci[bot]"])
@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_approved_app_pull_request_reaches_the_home_lab(tmp_path: Path, app: str) -> None:
    source = environ(GITHUB_ACTOR=app, GITHUB_TRIGGERING_ACTOR=app)
    assert decided(tmp_path, source, {"pull_request": pull(author=app)}, FakeGitHub()) == "anton-oss"


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "schedule", "release", "repository_dispatch"])
@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_member_runs_of_other_trusted_events_reach_the_home_lab(tmp_path: Path, event: str) -> None:
    source = environ(GITHUB_EVENT_NAME=event, GITHUB_REF="refs/heads/feature")
    assert decided(tmp_path, source, {}, FakeGitHub()) == "anton-oss"


REFUSED: dict[str, tuple[dict[str, str], dict[str, Any], Routes]] = {
    "outsider actor": (environ(GITHUB_ACTOR="stranger"), {"pull_request": pull()}, {}),
    "outsider rerun": (environ(GITHUB_TRIGGERING_ACTOR="stranger"), {"pull_request": pull()}, {}),
    "missing triggering actor": (environ(GITHUB_TRIGGERING_ACTOR=""), {"pull_request": pull()}, {}),
    "removed member": (
        environ(),
        {"pull_request": pull()},
        {"orgs/the-cloud-clockwork/members/nestorcolt": (404, None)},
    ),
    "membership error": (
        environ(),
        {"pull_request": pull()},
        {"orgs/the-cloud-clockwork/members/nestorcolt": (500, None)},
    ),
    "outsider author": (environ(), {"pull_request": pull(author="stranger")}, {}),
    "fork": (environ(), {"pull_request": pull(head="stranger/agentihooks")}, {}),
    "member fork": (environ(), {"pull_request": pull(head="nestorcolt/agentihooks")}, {}),
    "member rerun of a fork": (
        environ(GITHUB_ACTOR="stranger"),
        {"pull_request": pull(author="stranger", head="stranger/agentihooks")},
        {},
    ),
    "deleted fork": (environ(), {"pull_request": {"user": {"login": "nestorcolt"}, "head": {"repo": None}}}, {}),
    "fake bot id": (
        environ(GITHUB_ACTOR="agenticore-app[bot]"),
        {"pull_request": pull()},
        {FAKE_APP: (200, {"id": 1, "type": "Bot"})},
    ),
    "fake bot type": (
        environ(GITHUB_ACTOR="agenticore-app[bot]"),
        {"pull_request": pull()},
        {FAKE_APP: (200, {"id": 265009420, "type": "User"})},
    ),
    "unknown bot": (
        environ(GITHUB_ACTOR="stranger[bot]", GITHUB_TRIGGERING_ACTOR="stranger[bot]"),
        {"pull_request": pull(author="stranger[bot]")},
        {"orgs/the-cloud-clockwork/members/stranger[bot]": (204, None)},
    ),
    "queue bot pull request": (
        environ(GITHUB_ACTOR=QUEUE_BOT, GITHUB_TRIGGERING_ACTOR=QUEUE_BOT),
        {"pull_request": pull()},
        {},
    ),
    "target event": (environ(GITHUB_EVENT_NAME="pull_request_target"), {"pull_request": pull()}, {}),
    "workflow run": (environ(GITHUB_EVENT_NAME="workflow_run"), {}, {}),
    "comment": (environ(GITHUB_EVENT_NAME="issue_comment"), {}, {}),
    "unprotected executor ref": (
        environ(WORKFLOW_REF=EXECUTOR.replace("@refs/heads/main", "@refs/heads/dev")),
        {"pull_request": pull()},
        {},
    ),
    "executor at the candidate ref": (
        environ(WORKFLOW_REF=EXECUTOR.replace("@refs/heads/main", "@refs/pull/7/merge")),
        {"pull_request": pull()},
        {},
    ),
    "copied executor": (
        environ(WORKFLOW_REF="stranger/agentihooks/.github/workflows/protected-execution.yml@refs/heads/main"),
        {"pull_request": pull()},
        {},
    ),
    "foreign repository": (
        environ(GITHUB_REPOSITORY="stranger/agentihooks"),
        {"pull_request": pull(head="stranger/agentihooks")},
        {},
    ),
    "runner label as pool": (environ(POOL="anton-oss"), {"pull_request": pull()}, {}),
    "short commit": (environ(GITHUB_SHA="c" * 12), {"pull_request": pull()}, {}),
    "branch as commit": (environ(GITHUB_SHA="refs/heads/main"), {"pull_request": pull()}, {}),
}


@pytest.mark.parametrize("case", sorted(REFUSED))
@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_untrusted_or_unproven_sources_fall_back_to_hosted(tmp_path: Path, case: str) -> None:
    source, event, routes = REFUSED[case]
    assert decided(tmp_path, source, event, FakeGitHub(routes)) == "ubuntu-latest"


@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_admission_errors_fall_back_to_hosted_and_name_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreachable(path: str) -> tuple[int, Any]:
        raise OSError(f"no route to {path}")

    assert decided(tmp_path, environ(), {"pull_request": pull()}, unreachable) == "ubuntu-latest"
    assert capsys.readouterr() == (
        "",
        "Admission refused: OSError('no route to orgs/the-cloud-clockwork/members/nestorcolt')\n",
    )


GROUPED = environ(GITHUB_EVENT_NAME="merge_group", GITHUB_REF=f"refs/heads/gh-readonly-queue/dev/pr-12-{QUEUED}")


def queue(
    pulls: dict[int, dict[str, Any]], status: str = "ahead", total: int = 2, queued: tuple[str, ...] = (QUEUED, HEAD)
) -> FakeGitHub:
    names = {QUEUED: f"pr-11-{BASE}", HEAD: f"pr-12-{QUEUED}", "d" * 40: f"pr-9-{BASE}"}
    refs = [
        {"ref": f"refs/heads/gh-readonly-queue/dev/{names[sha]}", "object": {"sha": sha}} for sha in (*queued, "d" * 40)
    ]
    commits = {"status": status, "total_commits": total, "commits": [{"sha": QUEUED}, {"sha": HEAD}]}
    return FakeGitHub(
        {
            f"repos/{REPOSITORY}/compare/dev...{HEAD}": (200, commits),
            f"repos/{REPOSITORY}/git/matching-refs/heads/gh-readonly-queue/dev/": (200, refs),
            **{f"repos/{REPOSITORY}/pulls/{number}": (200, body) for number, body in pulls.items()},
        }
    )


@pytest.mark.parametrize(
    ("pool", "label"), [("standard", "anton-oss-queue"), ("light", "anton-oss-light"), ("batch", "anton-oss-batch")]
)
@pytest.mark.feature("runner-trust-admission-queue-provenance")
def test_merge_group_of_trusted_pull_requests_reaches_its_pool(tmp_path: Path, pool: str, label: str) -> None:
    api = queue({11: pull(), 12: pull(author="agenticore-app[bot]")})
    assert decided(tmp_path, {**GROUPED, "POOL": pool}, {"merge_group": {"head_sha": HEAD}}, api) == label


UNPROVEN_GROUPS: dict[str, tuple[dict[str, str], FakeGitHub]] = {
    "outsider constituent": (GROUPED, queue({11: pull(), 12: pull(author="stranger")})),
    "fork constituent": (GROUPED, queue({11: pull(head="stranger/agentihooks"), 12: pull()})),
    "commit outside the queue": (GROUPED, queue({11: pull(), 12: pull()}, queued=(QUEUED,))),
    "diverged from dev": (GROUPED, queue({11: pull(), 12: pull()}, status="diverged")),
    "already behind dev": (GROUPED, queue({11: pull(), 12: pull()}, status="behind")),
    "truncated comparison": (GROUPED, queue({11: pull(), 12: pull()}, total=3)),
    "outsider enqueued": ({**GROUPED, "GITHUB_ACTOR": "stranger"}, queue({11: pull(), 12: pull()})),
}


@pytest.mark.parametrize("case", sorted(UNPROVEN_GROUPS))
@pytest.mark.feature("runner-trust-admission-queue-provenance")
def test_merge_group_with_any_unproven_constituent_falls_back_to_hosted(tmp_path: Path, case: str) -> None:
    source, api = UNPROVEN_GROUPS[case]
    assert decided(tmp_path, source, {"merge_group": {"head_sha": HEAD}}, api) == "ubuntu-latest"


QUEUE_PUSH = environ(
    GITHUB_EVENT_NAME="push",
    GITHUB_REF="refs/heads/dev",
    GITHUB_ACTOR=QUEUE_BOT,
    GITHUB_TRIGGERING_ACTOR=QUEUE_BOT,
)


def merged(head: list[dict[str, Any]], status: str = "ahead") -> FakeGitHub:
    commits = {"status": status, "total_commits": 2, "commits": [{"sha": QUEUED}, {"sha": HEAD}]}
    return FakeGitHub(
        {
            f"repos/{REPOSITORY}/compare/{BASE}...{HEAD}": (200, commits),
            f"repos/{REPOSITORY}/commits/{QUEUED}/pulls?per_page=100": (200, [pull(merged=QUEUED)]),
            f"repos/{REPOSITORY}/commits/{HEAD}/pulls?per_page=100": (200, head),
        }
    )


@pytest.mark.parametrize("trigger", [QUEUE_BOT, "nestorcolt"])
@pytest.mark.feature("runner-trust-admission-queue-provenance")
def test_queue_push_of_merged_trusted_pull_requests_reaches_the_home_lab(tmp_path: Path, trigger: str) -> None:
    api = merged([pull(author="tcc-main-ci[bot]", merged=HEAD), pull(author="stranger", merged="e" * 40)])
    source = {**QUEUE_PUSH, "GITHUB_TRIGGERING_ACTOR": trigger}
    assert decided(tmp_path, source, {"before": BASE}, api) == "anton-oss"


UNPROVEN_PUSHES: dict[str, tuple[dict[str, str], FakeGitHub]] = {
    "open pull request only": (QUEUE_PUSH, merged([pull(merged="e" * 40)])),
    "outsider pull request": (QUEUE_PUSH, merged([pull(author="stranger", merged=HEAD)])),
    "fork pull request": (QUEUE_PUSH, merged([pull(head="stranger/agentihooks", merged=HEAD)])),
    "other branch": ({**QUEUE_PUSH, "GITHUB_REF": "refs/heads/feature"}, merged([pull(merged=HEAD)])),
    "outsider rerun": ({**QUEUE_PUSH, "GITHUB_TRIGGERING_ACTOR": "stranger"}, merged([pull(merged=HEAD)])),
    "diverged push": (QUEUE_PUSH, merged([pull(merged=HEAD)], status="diverged")),
}


@pytest.mark.parametrize("case", sorted(UNPROVEN_PUSHES))
@pytest.mark.feature("runner-trust-admission-queue-provenance")
def test_queue_push_without_merged_trusted_provenance_falls_back_to_hosted(tmp_path: Path, case: str) -> None:
    source, api = UNPROVEN_PUSHES[case]
    assert decided(tmp_path, source, {"before": BASE}, api) == "ubuntu-latest"


@pytest.mark.parametrize("event", ["missing", "malformed"])
@pytest.mark.feature("runner-trust-admission-event-provenance")
def test_an_unreadable_event_file_falls_back_to_hosted(tmp_path: Path, event: str) -> None:
    path = tmp_path / "event.json"
    if event == "malformed":
        path.write_text("{")
    source = {**environ(), "GITHUB_EVENT_PATH": str(path)}
    assert ci_runner_trust.decide(source, FakeGitHub()) == "ubuntu-latest"


@pytest.mark.feature("runner-trust-executor-contract")
def test_protected_executor_contract_is_admitted_as_written() -> None:
    assert ci_runner_trust.check({"protected-execution.yml": executor()}, POLICY) == []


def plant(change: str) -> dict[Any, Any]:
    workflow = executor()
    admission, execute = workflow["jobs"]["admission"], workflow["jobs"]["execute"]
    if change == "runner from caller":
        execute["runs-on"] = "${{ inputs.runner || needs.admission.outputs.runner }}"
    elif change == "ref from caller":
        execute["steps"][0]["with"]["ref"] = "${{ inputs.ref || needs.admission.outputs.commit }}"
    elif change == "repository from caller":
        execute["steps"][0]["with"]["repository"] = "${{ inputs.repository }}"
    elif change == "no head check":
        del execute["steps"][1]
    elif change == "policy from the candidate":
        admission["steps"][1]["with"] = {"ref": "${{ github.sha }}", "persist-credentials": False}
    elif change == "persisted credentials":
        execute["steps"][0]["with"]["persist-credentials"] = True
    elif change == "home lab admission":
        admission["runs-on"] = "anton-oss-light"
    elif change == "caller boolean":
        workflow[True]["workflow_call"]["inputs"]["trusted"] = {"type": "boolean", "default": True}
    elif change == "extra job":
        workflow["jobs"]["report"] = {"runs-on": "ubuntu-latest", "steps": []}
    else:
        execute["env"] = {"WORKFLOW_REF": EXECUTOR}
    return workflow


@pytest.mark.parametrize(
    "change",
    [
        "runner from caller",
        "ref from caller",
        "repository from caller",
        "no head check",
        "policy from the candidate",
        "persisted credentials",
        "home lab admission",
        "caller boolean",
        "extra job",
        "job env",
    ],
)
@pytest.mark.feature("runner-trust-executor-contract")
def test_executor_plants_are_red(change: str) -> None:
    assert CONTRACT in ci_runner_trust.check({"protected-execution.yml": plant(change)}, POLICY)


@pytest.mark.feature("runner-trust-executor-contract")
def test_executor_copy_under_another_name_cannot_allocate_the_admitted_runner() -> None:
    problems = ci_runner_trust.check({"copied-execution.yml": executor()}, POLICY)
    assert problems == [f"copied-execution.yml/execute: {UNGUARDED}"]


def test_loader_override_is_named_with_its_protected_actor_data() -> None:
    root = Path(__file__).resolve().parents[1]
    loader = yaml.safe_load((root / ".github/workflows/runner-trust.yml").read_text())
    loader["jobs"]["actors"]["steps"].append({"run": "true"})
    problems = ci_runner_trust.check({"runner-trust.yml": loader}, ACTORS)
    assert problems == ["runner-trust.yml: runner trust loader may not override protected actor data"]


def call(uses: str = EXECUTOR, inputs: dict[str, object] | None = None) -> dict[str, Any]:
    job = {"uses": uses, "secrets": "inherit", "with": inputs or {"pool": "standard", "command": "pytest"}}
    return {"on": {"pull_request": {}}, "jobs": {"unit": job}}


@pytest.mark.parametrize(
    "inputs", [{"pool": "standard", "command": "pytest"}, {"pool": "light", "command": "ruff check ."}]
)
@pytest.mark.feature("runner-trust-executor-calls")
def test_exact_executor_identity_call_passes(inputs: dict[str, object]) -> None:
    assert ci_runner_trust.check({"ci.yml": call(inputs=inputs)}, POLICY) == []


@pytest.mark.parametrize(
    "uses",
    [
        "./.github/workflows/protected-execution.yml",
        EXECUTOR.replace("@refs/heads/main", "@main"),
        EXECUTOR.replace("@refs/heads/main", "@dev"),
        EXECUTOR.replace("@refs/heads/main", "@refs/heads/dev"),
        EXECUTOR.replace("@refs/heads/main", "@" + "a" * 40),
        EXECUTOR.replace("the-cloud-clockwork", "The-Cloud-Clockwork"),
        EXECUTOR.replace("the-cloud-clockwork", "stranger"),
        EXECUTOR.replace("agentihooks", "agentibrain-kernel"),
    ],
)
@pytest.mark.feature("runner-trust-executor-calls")
def test_executor_lookalike_calls_are_red(uses: str) -> None:
    workflows = {"protected-execution.yml": executor(), "ci.yml": call(uses)}
    assert ci_runner_trust.check(workflows, POLICY) == [LOOKALIKE]


@pytest.mark.parametrize(
    "extra",
    [
        {"runner": "anton-oss"},
        {"ref": "${{ github.head_ref }}"},
        {"repository": "stranger/x"},
        {"trusted": True},
        {"timeout": 30},
    ],
)
@pytest.mark.feature("runner-trust-executor-calls")
def test_executor_call_with_undeclared_inputs_is_red(extra: dict[str, object]) -> None:
    candidate = call(inputs={"pool": "standard", "command": "pytest", **extra})
    assert ci_runner_trust.check({"ci.yml": candidate}, POLICY) == [LOOKALIKE]


@pytest.mark.feature("runner-trust-executor-calls")
def test_caller_workflow_cannot_target_a_home_lab_label_directly() -> None:
    candidate = {"on": {"pull_request": {}}, "jobs": {"unit": {"runs-on": "anton-oss", "steps": []}}}
    assert ci_runner_trust.check({"ci.yml": candidate}, POLICY) == [f"ci.yml/unit: {UNGUARDED}"]


@pytest.mark.feature("runner-trust-executor-calls")
def test_jobs_after_an_executor_call_are_still_graded() -> None:
    candidate = call()
    candidate["jobs"]["private"] = {"runs-on": "anton-oss", "steps": []}
    assert ci_runner_trust.check({"ci.yml": candidate}, POLICY) == [f"ci.yml/private: {UNGUARDED}"]


class Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body

    def __enter__(self) -> "Response":
        return self

    def __exit__(self, *details: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def admission_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": pull()}))
    for name, value in {**environ(), "GITHUB_EVENT_PATH": str(event), "GH_TOKEN": "app-token"}.items():
        monkeypatch.setenv(name, value)


@pytest.mark.feature("runner-trust-admit-command")
def test_admit_command_prints_the_admitted_runner_repository_and_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    admission_run(tmp_path, monkeypatch)
    tokens: list[str | None] = []

    def urlopen(request: Any, timeout: float) -> Response:
        tokens.append(request.get_header("Authorization"))
        return Response(204, b"")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert ci_runner_trust.main(["--admit"]) == 0
    assert capsys.readouterr() == (f"runner=anton-oss\nrepository={REPOSITORY}\ncommit={HEAD}\n", "")
    assert tokens == ["Bearer app-token"] * 3


@pytest.mark.feature("runner-trust-admit-command")
def test_admit_command_selects_hosted_when_github_cannot_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    admission_run(tmp_path, monkeypatch)

    def urlopen(request: Any, timeout: float) -> Response:
        raise urllib.error.URLError("no route")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert ci_runner_trust.main(["--admit"]) == 0
    assert capsys.readouterr() == (
        f"runner=ubuntu-latest\nrepository={REPOSITORY}\ncommit={HEAD}\n",
        "Admission refused: URLError('no route')\n",
    )


@pytest.mark.feature("runner-trust-admit-command")
def test_github_reader_sends_the_token_and_parses_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[object, ...]] = []

    def urlopen(request: Any, timeout: float) -> Response:
        headers = [request.get_header(name) for name in ("Authorization", "Accept", "X-github-api-version")]
        seen.append((request.full_url, *headers, timeout))
        return Response(204, b"") if request.full_url.endswith("/nestorcolt") else Response(200, b'{"id": 7}')

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    api = ci_runner_trust.github({"GH_TOKEN": "app-token"})
    assert api("orgs/the-cloud-clockwork/members/nestorcolt") == (204, None)
    assert api("users/x") == (200, {"id": 7})
    headers = ("Bearer app-token", "application/vnd.github+json", "2022-11-28", 10)
    assert seen == [
        ("https://api.github.com/orgs/the-cloud-clockwork/members/nestorcolt", *headers),
        ("https://api.github.com/users/x", *headers),
    ]


@pytest.mark.feature("runner-trust-admit-command")
def test_github_reader_answers_http_errors_with_their_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def urlopen(request: Any, timeout: float) -> Response:
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", Message(), None)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert ci_runner_trust.github({"GH_TOKEN": "app-token"})("orgs/the-cloud-clockwork/members/stranger") == (404, None)


@pytest.mark.feature("runner-trust-admit-command")
def test_github_reader_refuses_the_twenty_fifth_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: Response(200, b"{}"))
    api = ci_runner_trust.github({"GH_TOKEN": "app-token"})
    assert [api("users/x") for _ in range(24)] == [(200, {})] * 24
    with pytest.raises(RuntimeError, match=r"^admission spent its 24 GitHub API calls$"):
        api("users/x")
