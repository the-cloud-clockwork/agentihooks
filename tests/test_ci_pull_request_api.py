import ast
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from pathlib import Path

import pytest

from scripts import ci_test_plan
from tests import mutation_run, refresh_durations
from tests.helpers.workflow_yaml import load_yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
API_CALL = re.compile(r"\b_?gh\b(?!-)|api\.github\.com|GITHUB_API_URL")
MODULE = re.compile(r"\bpython3?\b[^\n;&|]*?\s-m\s+([\w.]+)")
BESIDE = re.compile(r"\$\(dirname \"\$0\"\)|\$\{?GITHUB_ACTION_PATH\}?")
WORKSPACE = re.compile(r"\$\{?GITHUB_WORKSPACE\}?")
# These API functions run only in local downloads or steps bound to the App token.
LOCAL_ONLY = {
    ROOT / "scripts/ci_budget/rate_limit.py": {"reset_wait", "budget"},
    ROOT / "scripts/ci_gate_dispatch.py": {
        "_api",
        "dispatch",
        "reserve",
        "start",
        "start_mutation",
        "start_release",
        "graded_all",
    },
    ROOT / "scripts/ci_stats_seed.py": {"api"},
    ROOT / "tests/refresh_durations.py": {"_gh", "ci_run_ids", "ci_download"},
    ROOT / "scripts/swarm/prompt.py": {"issue_step", "manual_ship"},
    ROOT / "scripts/ci_runner_trust.py": {"_github"},
}
METADATA_ONLY = {
    ROOT / "scripts/ci_reuse.py": {"paged_reuse_job"},
    ROOT / "scripts/ci_gate_queue.py": {"watcher"},
}
NAMED_ONLY = {ROOT / "scripts/ci_wall_clock.py": {"KNOWN_PROCESSOR_BOUNDS"}}
TOKEN = re.compile(
    r"github\s*(\.\s*token|\[\s*['\"]token['\"]\s*\])"
    r"|secrets\s*(\.|\[\s*['\"])\s*(github|gh)(_\w*|\w*(token|pat)(?![a-z]))"
    r"|\$\{\{(?:(?!\}\})[\s\S])*?(?<![\w.'\"-])(secrets|github)\s*(\)|\}\})",
    re.IGNORECASE,
)
APP_TOKEN = "${{ steps.app-token.outputs.token }}"
NO_TOKEN = "none"


def _workflow(name: str) -> dict:
    return load_yaml(ROOT / ".github/workflows" / name)


def _jobs() -> dict:
    release = {"release": _workflow("promote.yml")["jobs"]["promote"]}
    return {**_workflow("test.yml")["jobs"], **_workflow("lab-sandbox.yml")["jobs"], **mutation_run.jobs(), **release}


def _all_jobs():
    for name, job in _jobs().items():
        called = job.get("uses", "")
        yield name, job
        if called.startswith("./.github/workflows/"):
            for inner, inner_job in _workflow(Path(called).name)["jobs"].items():
                yield f"{name}/{inner}", inner_job


def _all_steps():
    for name, job in _all_jobs():
        for key in ("env", "with", "secrets"):
            values = {key: "${{ secrets }}"} if job.get(key) == "inherit" else job.get(key)
            if isinstance(values, dict) and TOKEN.search(_values(values)):
                yield name, {"name": f"job {key}", "env": values}, ROOT
        for step in job.get("steps", []):
            action = step.get("uses", "").replace("./.workflow-revision/", "./", 1)
            if action.startswith("./.github/actions/"):
                folder = ROOT / action
                for inner in load_yaml(folder / "action.yml")["runs"]["steps"]:
                    yield f"{name}/{folder.name}", inner, folder
            yield name, step, ROOT


def _values(mapping: dict | None) -> str:
    return "\n".join(map(str, (mapping or {}).values()))


def _holds_token(step: dict) -> bool:
    return bool(
        TOKEN.search(_values(step.get("env")))
        or TOKEN.search(_values(step.get("with")))
        or TOKEN.search(step.get("run", ""))
        or (
            step.get("uses", "").startswith("actions/github-script@")
            and (step.get("with") or {}).get("github-token") not in (APP_TOKEN, NO_TOKEN)
        )
    )


def _offends(step: dict) -> bool:
    on_app_quota = (step.get("env") or {}).get("GH_TOKEN") == APP_TOKEN
    return _holds_token(step) or (bool(API_CALL.search(step.get("run", ""))) and not on_app_quota)


def test_no_step_on_any_event_holds_the_workflow_token_or_calls_the_api() -> None:
    offenders = []
    for job, step, _ in _all_steps():
        if job == "select" and step.get("id") == "select":
            env = step.get("env") or {}
            assert env["GH_TOKEN"] == "${{ steps.app-token.outputs.token || github.token }}"
            step = {**step, "env": {key: value for key, value in env.items() if key != "GH_TOKEN"}}
        if _offends(step):
            offenders.append(f"{job}: {step.get('name') or step.get('uses')}")
    assert offenders == []


@pytest.mark.parametrize("called", ["./.github/workflows/called.yml", "o/r/.github/workflows/called.yml@v1"])
@pytest.mark.parametrize(
    ("passed", "offenders"),
    [
        ({"with": {"token": "${{ github.token }}"}}, ["caller"]),
        ({"secrets": {"token": "${{ secrets.GITHUB_TOKEN }}"}}, ["caller"]),
        ({"secrets": "inherit"}, ["caller"]),
    ],
    ids=["with-input", "secrets-mapping", "secrets-inherit"],
)
def test_a_reusable_workflow_call_passing_the_workflow_token_is_an_offender(monkeypatch, called, passed, offenders):
    caller = {"uses": called, **passed}
    monkeypatch.setitem(globals(), "_jobs", lambda: {"caller": caller})
    monkeypatch.setitem(globals(), "_workflow", lambda name: {"jobs": {"inner": {"steps": []}}})
    assert [job for job, step, _ in _all_steps() if _offends(step)] == offenders


class _Probes:
    def __init__(self) -> None:
        self.paths: dict[Path, Path] = {}
        self.scripts: dict[Path, bool] = {}
        self.names: dict[tuple[str, Path], Path | None] = {}
        self.files: dict[str, bool] = {}

    def may_name_a_file(self, token: str) -> bool:
        if token not in self.files:
            self.files[token] = ".." in token.split("/") or os.path.isfile(os.path.join(ROOT, token))
        return self.files[token]

    def resolve(self, path: Path) -> Path:
        if path not in self.paths:
            self.paths[path] = path.resolve()
        return self.paths[path]

    def script(self, path: Path) -> bool:
        if path not in self.scripts:
            self.scripts[path] = path.is_file() and (path.suffix in {".sh", ".py"} or os.access(path, os.X_OK))
        return self.scripts[path]

    def named(self, token: str, here: Path) -> Path | None:
        if (token, here) not in self.names:
            path = self.resolve(ROOT / token)
            inside = path.is_relative_to(ROOT) or path.is_relative_to(self.resolve(here))
            self.names[token, here] = path if inside and self.script(path) else None
        return self.names[token, here]


def _called(text: str, here: Path, probes: _Probes | None = None) -> Iterator[Path]:
    probes = _Probes() if probes is None else probes
    text = WORKSPACE.sub(str(ROOT), BESIDE.sub(str(here), text))
    for module in MODULE.findall(text):
        base = ROOT / Path(*module.split("."))
        candidates = (base.with_suffix(".py"), base / "__main__.py")
        yield from (probes.resolve(path) for path in candidates if probes.script(path))
    for token in re.findall(r"[\w./-]+", text):
        if probes.may_name_a_file(token) and (path := probes.named(token, here)) is not None:
            yield path


def _api_calls(runs: Iterable[tuple[str, Path]], probes: _Probes | None = None) -> dict[Path, int]:
    probes = _Probes() if probes is None else probes
    pending = [path for run, here in runs for path in _called(run, here, probes)]
    seen: set[Path] = set()
    while pending:
        path = pending.pop()
        if path not in seen:
            seen.add(path)
            pending.extend(_called(_followed_source(path), path.parent, probes))
    return {path: len(API_CALL.findall(_reached_source(path))) for path in seen}


def _tables(path: Path) -> list[ast.Assign]:
    names = NAMED_ONLY.get(path, set())
    return [
        node
        for node in (ast.parse(path.read_text()).body if names else [])
        if isinstance(node, ast.Assign)
        and any(isinstance(name, ast.Name) and name.id in names for name in node.targets)
    ]


def _followed_source(path: Path) -> str:
    lines = path.read_text().splitlines()
    for node in _tables(path):
        end = node.end_lineno or node.lineno
        lines[node.lineno - 1 : end] = [""] * (end - node.lineno + 1)
    return "\n".join(lines)


def _reached_source(path: Path) -> str:
    lines = path.read_text().splitlines()
    exemptions = LOCAL_ONLY.get(path, set()) | METADATA_ONLY.get(path, set())
    for node in ast.parse("\n".join(lines)).body if exemptions else []:
        if isinstance(node, ast.FunctionDef) and node.name.removeprefix("x_").partition("__mutmut_")[0] in exemptions:
            lines[node.lineno - 1 : node.end_lineno] = [""] * (node.end_lineno - node.lineno + 1)
    return "\n".join(lines)


def _native_runs() -> list[tuple[str, Path]]:
    return [
        (f"{step.get('run', '')}\n{step.get('env', {}).get('BASH_ENV', '')}", here) for _, step, here in _all_steps()
    ]


def test_no_script_a_step_runs_calls_the_api() -> None:
    calls = _api_calls(_native_runs())
    expected = [
        ".github/actions/browser-cache/select-artifacts.sh",
        ".github/actions/browser-cache/verify.sh",
        ".github/actions/retry-upload/beside.sh",
        ".github/actions/retry-upload/find.sh",
        ".github/actions/retry-upload/watchdog.sh",
        ".github/coverage/combine.sh",
        ".github/coverage/flatten.py",
        ".github/coverage/parallel_xml.py",
        ".github/coverage/proxy.py",
        ".github/coverage/sonar-retry.sh",
        ".github/scripts/brain-package.sh",
        ".github/scripts/pypi-retry.sh",
        ".github/scripts/semgrep-concurrency.sh",
        ".github/scripts/semgrep-guarded.sh",
        ".github/scripts/semgrep-parallel.sh",
        "deploy/helm/agentihooks-swarm/ci/kind-smoke.sh",
        "docker/swarm-node/base-copy.sh",
        "docker/swarm-node/pull-base.sh",
        "docker/swarm-node/smoke.sh",
        "hooks/__main__.py",
        "hooks/context/conditions.py",
        "hooks/context/context_recycle.py",
        "hooks/hook_manager.py",
        "scripts/brain-smoke",
        "scripts/ci_batch_runner_ceiling.py",
        "scripts/ci_budget/__main__.py",
        "scripts/ci_budget/jobs.py",
        "scripts/ci_budget/rate_limit.py",
        "scripts/ci_changed_tests.py",
        "scripts/ci_cpu_quota.py",
        "scripts/ci_dependency_audit.py",
        "scripts/ci_for_substitution.py",
        "scripts/ci_gate_dispatch.py",
        "scripts/ci_gate_summary.py",
        "scripts/ci_hive_nats_grants.py",
        "scripts/ci_input_key.py",
        "scripts/ci_lab_smoke.py",
        "scripts/ci_lab_verdict.py",
        "scripts/ci_queue_order.py",
        "scripts/ci_marker_vectors.py",
        "scripts/ci_persona_room.py",
        "scripts/ci_mutation/__main__.py",
        "scripts/ci_mutation/arrival.py",
        "scripts/ci_mutation/evidence.py",
        "scripts/ci_mutation/identity.py",
        "scripts/ci_mutation/measured.py",
        "scripts/ci_mutation/merge.py",
        "scripts/ci_mutation/plan.py",
        "scripts/ci_mutation/probe.py",
        "scripts/ci_mutation/probed.py",
        "scripts/ci_mutation/regrade.py",
        "scripts/ci_release.sh",
        "scripts/ci_semgrep_floors.py",
        "scripts/ci_stats_seed.py",
        "scripts/ci_test_time_bound.py",
        "scripts/ci_thread_patches.py",
        "scripts/ci_unit_rerun.py",
        "scripts/ci_wiring.py",
        "scripts/events/lab_names.py",
        "scripts/feature_checks/compaction_first_install.py",
        "scripts/feature_map.py",
        "scripts/gates/build.py",
        "scripts/tick_pattern.py",
        "scripts/swarm/claim_hold.py",
        "scripts/swarm/dispatcher.py",
        "scripts/swarm/ledger_events.py",
        "scripts/swarm/profile_choice.py",
        "scripts/swarm/prompt.py",
        "scripts/swarm/tick.py",
        "scripts/tick/steps/budgets.py",
        "scripts/hive/nats_grant.py",
        "scripts/hive/admission.py",
        "scripts/hive/rollout.py",
        "scripts/packaging/compose-effort-drill.sh",
        "scripts/packaging/compose-hive-smoke.sh",
        "scripts/packaging/compose-master-drill.sh",
        "scripts/packaging/compose-recovery-drill.sh",
        "scripts/packaging/compose-task-smoke.sh",
        "scripts/packaging/hive-join-smoke.sh",
        "scripts/packaging/hive-launch-attestation-proof.sh",
        "scripts/packaging/hive-launch-smoke.sh",
        "scripts/packaging/master-reservation-smoke.sh",
        "scripts/packaging/owned-label.sh",
        "scripts/packaging/workstation-failover-drill.sh",
        "scripts/packaging/failover_drill.py",
        "tests/swarm/master_reservation_probe.py",
        "scripts/packaging/pull-runtime-image.sh",
        "scripts/packaging/scheduler-cache-smoke.sh",
        "tests/ci_lab/scheduler_cache_probe.py",
        "scripts/packaging/stability-smoke.sh",
        "scripts/packaging/swarm-image-clients.sh",
        "scripts/packaging/swarm-init-smoke.sh",
        "scripts/packaging/swarm-smoke.sh",
        "scripts/packaging/swarm-smoke-parallel.sh",
        "scripts/dead_code.py",
        "scripts/design_rules.py",
        "scripts/docs_sanity.py",
        "scripts/fastmcp_lint.py",
        "scripts/lifecycle/artifact_move.py",
        "scripts/inbox/channel.py",
        "scripts/kept_steps.py",
        "scripts/locked_tests.py",
        "scripts/no_comments.py",
        "scripts/no_ledger_write_doctrine.py",
        "scripts/no_whole_ledger.py",
        "scripts/size_limits.py",
        "scripts/swallowed_exceptions.py",
        "scripts/threshold_pins.py",
        "scripts/swarm_ledger/artifact_sanity.py",
        "scripts/swarm_ledger/ledger_server.py",
        "tests/chart_api.py",
        "tests/chart_controller_rollout.py",
        "tests/chart_examples.py",
        "tests/chart_github_auth.py",
        "tests/chart_hive_capabilities.py",
        "tests/chart_hive_home.py",
        "tests/chart_hive_join.py",
        "tests/chart_hive_only.py",
        "tests/chart_hive_pinned.py",
        "tests/chart_hive_rollout.py",
        "tests/chart_hub.py",
        "tests/chart_keeper.py",
        "tests/chart_ledger_rollout.py",
        "tests/chart_nats.py",
        "tests/chart_network.py",
        "tests/chart_records.py",
        "tests/chart_scheduler_state.py",
        "tests/chart_scratch_swarms.py",
        "tests/chart_secrets.py",
        "tests/chart_state_buckets.py",
        "tests/chart_workers.py",
        "tests/ci_charts/api_checker_mutation.py",
        "tests/ci_charts/api_rollout.py",
        "tests/ci_charts/box_settings.py",
        "tests/ci_charts/chart_pod_templates.py",
        "tests/ci_charts/chart_timers.py",
        "tests/ci_charts/runners.py",
        "tests/count_floor.py",
        "scripts/coverage_check.py",
        "tests/coverage_grade.py",
        "tests/coverage_baseline.py",
        "tests/coverage_ratchet.py",
        "tests/coverage_summary.py",
        "scripts/dep_manifest.py",
        "tests/dep_child.py",
        "tests/dep_git.py",
        "tests/dev_durations.py",
        "tests/features/front_door_token_rule.py",
        "tests/fixtures/ci_for_substitution/red.sh",
        "tests/flake_budget.py",
        "tests/integration/herdr_remote/run_in_worker_image.sh",
        "tests/integration/herdr_remote/run_remote_proof.sh",
        "tests/integration/swarm_node/run_health_proof.sh",
        "tests/js_lcov.py",
        "tests/kind_request.py",
        "tests/ledger_load/budget.py",
        "tests/ledger_load/gate.py",
        "tests/ledger_load/hierarchy_paired.py",
        "tests/ledger_load/hierarchy_probe.py",
        "tests/ledger_load/median.py",
        "tests/ledger_load/memory.py",
        "tests/ledger_load/paired.py",
        "tests/ledger_load/shard.py",
        "tests/ledger_load/source_guard_probe.py",
        "tests/ledger_load/streams.py",
        "tests/mutation_self_plant/plant.py",
        "tests/refresh_durations.py",
        "scripts/reused_coverage.py",
        "tests/shard_budget.py",
        "tests/shard_check.py",
        "tests/shard_summary.py",
        "tests/tick_scale/gate.py",
        "tests/chaos/gate.py",
        "scripts/ci_select.py",
        "tests/__init__.py",
        "tests/browser_coverage.py",
        "tests/flake_ledger.py",
        "tests/pass_record.py",
        "tests/dep_inputs.py",
        "tests/routing/test_codex_api.py",
        "tests/shards.py",
        "scripts/shard_sizing.py",
        "tests/ci_leg_evidence.py",
        "scripts/ci_leg_evidence.py",
        "scripts/ci_test_processes.py",
        "tests/swarm_ledger/test_postgres_writer_lock.py",
        "tests/swarm_ledger/test_postgres_outbox.py",
        "tests/swarm_ledger/test_postgres_writer_floor.py",
        "tests/swarm_ledger/test_postgres_repository.py",
        "tests/test_memory_postgres_parity.py",
        "tests/swarm_ledger/test_warm_writer_parity.py",
        ".github/scripts/base-only-deps.sh",
        ".github/scripts/on-records.sh",
        "scripts/inbox/record_client.py",
        "tests/test_no_redis_client.py",
        "tests/ci_lab/test_sandbox.py",
        "tests/ci_lab/test_run_static.py",
        "tests/ci_lab/test_run_tests.py",
        "hooks/__init__.py",
        "scripts/__init__.py",
        "tests/test_suite_speed.py",
        "scripts/ci_reuse.py",
        "scripts/ci_runner_classes.py",
        "scripts/ci_lab/discovery_parity.py",
    ]
    if (ROOT / "scripts/ci_runner_trust.py").exists():
        expected.extend(("scripts/ci_runner_trust.py", "scripts/gate_protected.py"))
    if (ROOT / "scripts/ci_wall_clock.py").exists():
        expected.append("scripts/ci_wall_clock.py")
    expected.append("scripts/ci_double_patch.py")
    expected.append("scripts/ci_memory_room.py")
    routing_contracts = [
        "tests/test_ci_anton_runners.py",
        "tests/test_ci_runner_classes.py",
        "tests/test_ci_runner_trust.py",
    ]
    expected += [
        name
        for name in ("scripts/ci_gate_shards.py", "scripts/ci_gate_queue.py", "scripts/type_gate.py")
        if ROOT / name in calls
    ]
    found = {str(path.relative_to(ROOT)) for path in calls}
    allowed = [
        {*expected, *routing, *shards}
        for routing in ([], routing_contracts)
        for shards in ([], ["tests/queue_shards.py"])
    ]
    nearest = min(allowed, key=lambda names: len(names ^ found))
    assert (sorted(nearest - found), sorted(found - nearest)) == ([], []), "names missing, names too many"
    assert {path: count for path, count in calls.items() if count} == {}


def test_a_table_left_out_holds_only_the_names_of_tests() -> None:
    for path, names in NAMED_ONLY.items():
        tables = _tables(path)
        assert len(tables) == len(names)
        for table in tables:
            rows = ast.literal_eval(table.value)
            assert all(file.startswith("tests/") and case.startswith("test_") for file, case in rows)


def test_each_local_only_exemption_names_a_function_that_calls_the_api():
    for path, names in LOCAL_ONLY.items():
        source = path.read_text()
        functions = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
        assert all(API_CALL.search(ast.get_source_segment(source, functions[name])) for name in names)


def test_the_reuse_factory_exemption_contains_only_command_replacements():
    for path, names in METADATA_ONLY.items():
        source = path.read_text()
        defined = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)]
        functions = {node.name: node for node in defined if "__mutmut_" not in node.name}
        functions |= {
            node.name.removeprefix("x_").removesuffix("__mutmut_orig"): node
            for node in defined
            if node.name.endswith("__mutmut_orig")
        }
        for name in names:
            if path == ROOT / "scripts/ci_gate_queue.py":
                assert name == "watcher"
                assert len(functions[name].body) == 1
                assert isinstance(functions[name].body[0], ast.Return)
                assert isinstance(functions[name].body[0].value, ast.Dict)
                assert not any(isinstance(node, ast.Call) for node in ast.walk(functions[name]))
                continue
            calls = [
                node
                for node in ast.walk(functions[name])
                if isinstance(node, ast.Call) and API_CALL.search(ast.get_source_segment(source, node))
            ]
            assert calls
            assert all(isinstance(node.func, ast.Attribute) and node.func.attr == "replace" for node in calls)


def test_the_budget_reader_runs_only_on_the_app_token():
    reader = ROOT / "scripts/ci_budget/jobs.py"
    probes = _Probes()
    steps = [step for _, step, here in _all_steps() if reader in _called(step.get("run", ""), here, probes)]
    assert steps
    assert all(step.get("env", {}).get("GH_TOKEN") == APP_TOKEN and not _holds_token(step) for step in steps)


@pytest.mark.parametrize(
    ("call", "script"),
    [
        ("bash .github/coverage/combine.sh --downloaded 8 || status=$?", ".github/coverage/combine.sh"),
        ("timeout 60s python -m tests.shard_check --shards 8", "tests/shard_check.py"),
        ("python -m scripts.ci_mutation report", "scripts/ci_mutation/__main__.py"),
        ("./scripts/brain-smoke --no-color", "scripts/brain-smoke"),
        (".github/coverage/combine.sh --downloaded 8", ".github/coverage/combine.sh"),
        ("bash -x .github/coverage/combine.sh", ".github/coverage/combine.sh"),
        ('"./scripts/brain-smoke"', "scripts/brain-smoke"),
        ("python -I -m tests.shard_check", "tests/shard_check.py"),
        ("python -W ignore -m tests.shard_check", "tests/shard_check.py"),
        ('bash "${GITHUB_WORKSPACE}/.github/coverage/combine.sh"', ".github/coverage/combine.sh"),
        ("bash missing-folder/../.github/coverage/combine.sh", ".github/coverage/combine.sh"),
    ],
    ids=[
        "bash-path",
        "python-module",
        "python-package",
        "executable",
        "bare-path",
        "interpreter-flag",
        "quoted-executable",
        "python-flag",
        "python-option-value",
        "workspace-path",
        "through-a-missing-folder",
    ],
)
def test_each_way_a_step_runs_a_script_is_read(call, script):
    assert list(_called(call, ROOT)) == [ROOT / script]


def test_a_script_outside_the_caller_is_not_read(tmp_path):
    (tmp_path / "outer.sh").write_text("gh api rate_limit\n")
    (tmp_path / "action").mkdir()
    assert list(_called('bash "$GITHUB_ACTION_PATH/../outer.sh"', tmp_path / "action")) == []


@pytest.mark.parametrize("exemptions", [LOCAL_ONLY, METADATA_ONLY])
def test_an_api_call_outside_the_exempt_functions_is_counted(tmp_path, monkeypatch, exemptions):
    script = tmp_path / "durations.py"
    script.write_text('def fetch():\n    return gh(["api"])\n\n\ndef merge():\n    return 1\n')
    monkeypatch.setitem(exemptions, script.resolve(), {"fetch"})
    run = [('bash "$GITHUB_ACTION_PATH/durations.py"', tmp_path)]
    assert _api_calls(run) == {script.resolve(): 0}
    script.write_text(script.read_text().replace("return 1", 'return urlopen("https://api.github.com/x")'))
    assert _api_calls(run) == {script.resolve(): 1}


@pytest.mark.parametrize(
    "call",
    ['python "$(dirname "$0")/helper.py" 42 8', 'timeout 10s bash "$GITHUB_ACTION_PATH/helper.py"'],
    ids=["script-sibling", "action-sibling"],
)
def test_a_script_run_beside_its_caller_is_read(tmp_path, call):
    (tmp_path / "helper.py").write_text("")
    assert list(_called(call, tmp_path)) == [(tmp_path / "helper.py").resolve()]


@pytest.mark.parametrize(
    "plant",
    [
        "gh api rate_limit",
        'curl "$GITHUB_API_URL/rate_limit"',
        'urlopen("https://api.github.com/rate_limit")',
        "gh run download 42 --dir out",
    ],
    ids=["gh-api", "api-url", "api-host", "gh-run-download"],
)
@pytest.mark.parametrize("planted", ["outer.sh", "inner.py"])
def test_an_api_call_planted_in_a_called_script_is_counted(tmp_path, plant, planted):
    (tmp_path / "outer.sh").write_text('python "$(dirname "$0")/inner.py" 8\n')
    (tmp_path / "inner.py").write_text("print('merged')\n")
    with (tmp_path / planted).open("a") as script:
        script.write(f"{plant}\n")
    calls = _api_calls([('timeout 60s bash "$GITHUB_ACTION_PATH/outer.sh"', tmp_path)])
    assert calls == {(tmp_path / name).resolve(): int(name == planted) for name in ("outer.sh", "inner.py")}


def _counted(
    probes: list[tuple[str, str]],
    name: str,
    probe: Callable[..., object],
    path: object,
    *args: object,
    **options: object,
) -> object:
    probes.append((name, str(path)))
    return probe(path, *args, **options)


def _counting(patch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    probes: list[tuple[str, str]] = []
    for name in ("stat", "lstat", "access"):
        patch.setattr(os, name, partial(_counted, probes, name, getattr(os, name)))
    return probes


def _scanned_with_repeats(
    tmp_path: Path,
) -> tuple[dict[Path, int], Counter[tuple[str, str]], dict[Path, int], Counter[tuple[str, str]]]:
    (tmp_path / "outer.sh").write_text('python "$(dirname "$0")/inner.py" missing-token\n')
    (tmp_path / "inner.py").write_text("print('merged')\n")
    run = 'bash "$GITHUB_ACTION_PATH/outer.sh" missing-token'
    with pytest.MonkeyPatch.context() as patch:
        probes = _counting(patch)
        once = _api_calls([(run, tmp_path)])
        once_probes = Counter(probes)
        probes.clear()
        repeated = _api_calls([("\n".join([run] * 20), tmp_path), (run, tmp_path)])
        repeated_probes = Counter(probes)
    return once, once_probes, repeated, repeated_probes


@pytest.mark.feature("workflow-api-scan-probes-each-path-once")
def test_a_repeated_token_keeps_the_result_and_the_probed_paths(tmp_path: Path) -> None:
    once, once_probes, repeated, repeated_probes = _scanned_with_repeats(tmp_path)
    expected = {(tmp_path / name).resolve(): 0 for name in ("outer.sh", "inner.py")}
    assert repeated == once == expected
    assert set(repeated_probes) == set(once_probes)
    assert {str(ROOT / "missing-token"), *map(str, expected)} <= {path for _, path in once_probes}


@pytest.mark.feature("workflow-api-scan-probes-each-path-once")
def test_a_repeated_token_probes_no_path_again(tmp_path: Path) -> None:
    _, once_probes, _, repeated_probes = _scanned_with_repeats(tmp_path)
    assert repeated_probes == once_probes


@pytest.mark.feature("workflow-api-scan-probes-each-path-once")
def test_a_word_that_names_no_file_is_asked_for_once_and_never_resolved(tmp_path: Path) -> None:
    _, once_probes, _, _ = _scanned_with_repeats(tmp_path)
    missing = str(ROOT / "missing-token")
    assert {name: count for (name, path), count in once_probes.items() if path == missing} == {"stat": 1}


@pytest.mark.feature("workflow-api-scan-probes-each-path-once")
def test_a_second_native_scan_in_the_same_memory_probes_nothing() -> None:
    runs = _native_runs()
    memory = _Probes()
    once = _api_calls(runs, memory)
    with pytest.MonkeyPatch.context() as patch:
        probes = _counting(patch)
        again = _api_calls(runs, memory)
    assert again == once
    assert probes == []


def _step_probes(runs: list[tuple[str, Path]]) -> tuple[list[Path], Counter[tuple[str, str]]]:
    memory = _Probes()
    with pytest.MonkeyPatch.context() as patch:
        probes = _counting(patch)
        called = [path for text, here in runs for path in _called(text, here, memory)]
    return called, Counter(probes)


@pytest.mark.feature("workflow-api-scan-probes-each-path-once")
def test_repeated_native_steps_probe_the_same_paths_once() -> None:
    runs = _native_runs()
    once, once_probes = _step_probes(runs)
    twice, twice_probes = _step_probes(runs + runs)
    assert twice == once + once
    assert twice_probes == once_probes
    assert str(ROOT / "python") in {path for _, path in once_probes}


@pytest.mark.parametrize(
    ("step", "offends"),
    [
        ({"env": {"GH_TOKEN": APP_TOKEN}, "run": 'gh api "repos/$GITHUB_REPOSITORY/actions/runs"'}, False),
        ({"env": {"GH_TOKEN": APP_TOKEN, "BASE_SHA": "x"}, "run": "gh api rate_limit"}, False),
        ({"env": {"GH_TOKEN": APP_TOKEN, "OTHER": "${{ github.token }}"}, "run": "gh api rate_limit"}, True),
        ({"env": {"GH_TOKEN": "${{ github.token }}"}, "run": "gh api rate_limit"}, True),
        ({"env": {"GH_TOKEN": APP_TOKEN}, "run": "echo ${{ github.token }}"}, True),
    ],
    ids=[
        "app-token",
        "app-token-with-extra-env",
        "app-token-with-workflow-token-env",
        "workflow-token",
        "app-token-beside-workflow-token",
    ],
)
def test_only_an_api_step_on_the_app_token_alone_stays_off_the_shared_quota(step, offends):
    assert _offends(step) is offends


@pytest.mark.parametrize(
    ("binding", "offends"),
    [
        (APP_TOKEN, False),
        (NO_TOKEN, False),
        ("${{ github.token }}", True),
        ("", True),
        ("${{ secrets.OTHER_TOKEN }}", True),
    ],
)
def test_github_script_requires_the_explicit_app_token(binding, offends):
    step = {"uses": "actions/github-script@v7", "with": {"github-token": binding}}
    assert _offends(step) is offends


@pytest.mark.parametrize(
    "plant",
    [
        {"run": "gh --repo o/r api rate_limit"},
        {"run": 'curl "$GITHUB_API_URL/rate_limit"'},
        {"env": {"GITHUB_TOKEN": "${{ secrets.GITHUB_TOKEN }}"}},
        {"uses": "actions/github-script@v7", "with": {"github-token": "${{ github.token }}"}},
        {"run": "echo ${{ github.token }}"},
        {"uses": "actions/github-script@v7"},
        {"env": {"TOKEN": "${{ secrets.GH_PAT }}"}},
        {"run": 'gh api "repos/$GITHUB_REPOSITORY/actions/artifacts"'},
        {"run": "gh run download 42 --dir out"},
        {"run": "curl https://api.github.com/rate_limit"},
        {"uses": "actions/download-artifact@v4", "with": {"github-token": "${{ secrets.GITHUB_TOKEN }}"}},
        {"env": {"GH_TOKEN": "${{ secrets['GITHUB_TOKEN'] }}"}},
        {"env": {"GH_TOKEN": '${{ secrets["GH_PAT"] }}'}},
        {"env": {"GH_TOKEN": "${{ secrets [ 'github_token' ] }}"}},
        {"env": {"GH_TOKEN": "${{ secrets['GITHUB_TOKEN'] }} \"quoted\""}},
        {"with": {"token": "${{ secrets\n  .GITHUB_TOKEN }}"}},
        {"run": "echo ${{ github['token'] }}"},
        {"with": {"github-token": '${{ github["token"] }}'}},
        {"env": {"ALL": "${{ toJSON(secrets) }}"}},
        {"run": "echo '${{ tojson( github ) }}'"},
        {"env": {"ALL": "${{ secrets }}"}},
        {"env": {"GH_TOKEN": "${{ secrets.GHCR_TOKEN }}"}},
        {"with": {"token": "${{ secrets['GITHUBTOKEN'] }}"}},
        {"env": {"KEY": "${{ secrets.GH_API_KEY }}"}},
        {"env": {"GH_TOKEN": "${{ secrets.GHCR_TOKEN_V2 }}"}},
    ],
    ids=[
        "gh-with-flags",
        "api-url",
        "github-token-env",
        "action-input",
        "token-in-run",
        "script-default",
        "pat",
        "gh-api",
        "gh-run-download",
        "api-host",
        "cross-run-download",
        "secret-in-brackets",
        "secret-in-double-quoted-brackets",
        "secret-in-spaced-brackets",
        "secret-in-brackets-beside-double-quotes",
        "secret-across-lines",
        "github-token-in-brackets",
        "github-token-in-double-quoted-brackets",
        "secrets-context-to-json",
        "github-context-to-json",
        "whole-secrets-context",
        "ghcr-secret",
        "github-secret-without-separator",
        "gh-secret-not-named-token",
        "ghcr-secret-with-suffix",
    ],
)
def test_each_way_of_reaching_the_api_is_an_offender(plant):
    assert _holds_token(plant) or API_CALL.search(plant.get("run", ""))


@pytest.mark.parametrize(
    "value",
    [
        "${{ github.event_name }}",
        "${{ github['event_name'] }}",
        "${{ toJSON(github.event) }}",
        "${{ secrets.SONAR_TOKEN }}",
        "${{ secrets['SONAR_TOKEN'] }}",
        "${{ secrets.GHOST_KEY }}",
        "${{ contains(github.ref, 'github') }}",
        "https://github.com/the-cloud-clockwork/agentihooks",
        'case "$host" in github) exit 0;; esac',
        "see (the docs on github)",
    ],
    ids=[
        "event-name",
        "bracketed-event-name",
        "event-to-json",
        "other-secret",
        "bracketed-other-secret",
        "gh-prefixed-other-secret",
        "quoted-word",
        "url",
        "shell-case-label",
        "prose-in-parentheses",
    ],
)
def test_a_value_without_the_workflow_token_holds_none(value):
    assert not _holds_token({"env": {"VALUE": value}, "run": f"echo '{value}'"})


def test_sonar_takes_this_runs_coverage_through_the_runtime_token_as_the_shards_upload_it() -> None:
    sonar = _jobs()["sonar"]
    assert sonar["needs"] == [
        "select",
        "admission",
        "lab-authority",
        "unit",
    ]
    steps = sonar["steps"]
    arrivals = next(step for step in steps if step.get("name") == "Take each shard's coverage as it lands")
    merge = next(step for step in steps if step.get("name") == "Merge shard coverage")
    assert merge["if"] == "needs.select.outputs.scope != 'none'"
    assert arrivals["if"] == f"{merge['if']} && steps.source.outputs.test_only != 'true'"
    assert arrivals["uses"].startswith("actions/github-script@")
    assert arrivals["with"]["github-token"] == NO_TOKEN
    assert not _holds_token(arrivals)
    assert steps.index(arrivals) < steps.index(merge)
    shards = {
        "SHARDS": "${{ needs.select.outputs.scope == 'selected' && needs.select.outputs.count || 20 }}",
        "SCOPE": "${{ needs.select.outputs.scope }}",
    }
    assert merge["env"] == shards
    assert arrivals["env"] == {**shards, "ARRIVALS": "${{ github.workspace }}/.github/coverage/arrivals.py"}
    assert 'bash .github/coverage/combine.sh --downloaded "$SHARDS" ||' in merge["run"]
    assert not API_CALL.search((ROOT / ".github/coverage/arrivals.py").read_text())


def test_every_reader_of_the_unit_shard_count_matches_the_matrix() -> None:
    jobs = _jobs()
    shards = jobs["unit"]["strategy"]["matrix"]["shard"]
    count = len(shards)
    assert shards == list(range(1, count + 1))
    run = next(step for step in jobs["unit"]["steps"] if step.get("name") == "Run tests")
    assert (
        run["env"]["SHARD"]
        == f"${{{{ matrix.shard }}}}/${{{{ matrix.python-version == '3.12' && {count} || {count} }}}}"
    )
    floor = [entry for entry in jobs["unit"]["strategy"]["matrix"]["exclude"] if "shard" in entry]
    assert [entry["shard"] for entry in floor] == shards[12:]
    assert ci_test_plan.UNIT_JOBS == {f"unit (3.12, {shard})" for shard in shards}
    assert ci_test_plan.COVERAGE == {f"coverage-3.12-{shard}" for shard in shards}
    assert refresh_durations.SHARDS == count
    workflow = (ROOT / ".github/workflows/test.yml").read_text()
    assert re.findall(r"--shards (\d+) \\", workflow) == [str(count)] * 2
    assert f"\n          shards={count}\n" in workflow
    assert f"needs.select.outputs.count || {count} }}}}" in workflow


@pytest.mark.parametrize("job", ["unit", "shard-check", "test-count", "lint"])
def test_a_dev_push_runs_every_step_of_the_job_itself(job):
    steps = _jobs()[job]["steps"]
    assert steps[0]["uses"] == "actions/checkout@v4"
    assert "if" not in steps[0]
    assert [step.get("name") for step in steps if "skip" in step.get("if", "")] == []


@pytest.mark.parametrize("job", sorted(_jobs()))
def test_no_job_is_granted_the_actions_api(job: str) -> None:
    permissions = _jobs()[job].get("permissions") or {}
    if job == "select":
        assert permissions in ({"contents": "read"}, {"contents": "read", "actions": "read"})
    else:
        assert "actions" not in permissions


def test_no_job_skips_on_a_tree_another_run_passed():
    jobs = _jobs()
    assert "record-pass" not in jobs
    assert "outputs" not in jobs["lint"]
    assert "steps.lookup" not in (ROOT / ".github/workflows/test.yml").read_text()


def _steps_reading_the_dev_head(steps: list[dict]) -> list[str]:
    dev_head = re.compile(r"refs/heads/dev|origin[ /]\+?dev\b|:dev\b|github\.event\.after")
    push_to_dev = "github.ref == 'refs/heads/dev'"
    hazards = []
    for step in steps:
        scoped = dict(step)
        for field in ("if", "timeout-minutes"):
            if isinstance(scoped.get(field), str):
                scoped[field] = scoped[field].replace(push_to_dev, "")
        scoped["run"] = step.get("run", "").replace('"$GITHUB_REF" == refs/heads/dev', "")
        inputs = scoped.get("with", {})
        if step.get("uses", "").startswith("actions/checkout@") and isinstance(inputs.get("fetch-depth"), str):
            scoped["with"] = {**inputs, "fetch-depth": inputs["fetch-depth"].replace(push_to_dev, "")}
        if dev_head.search(json.dumps(scoped)):
            hazards.append(step.get("name", step.get("uses")))
    return hazards


def test_sonar_scans_the_graded_revision_without_reading_the_dev_head() -> None:
    steps = _jobs()["sonar"]["steps"]
    assert _steps_reading_the_dev_head(steps) == []
    checkout = steps[0]
    assert checkout["uses"] == "actions/checkout@v4"
    for ref in ("refs/heads/dev", "${{ github.ref == 'refs/heads/dev' && github.ref || github.sha }}"):
        moved = {**checkout, "with": {**checkout["with"], "ref": ref}}
        assert _steps_reading_the_dev_head([moved]) == ["actions/checkout@v4"]
    assert all("steps.current" not in step.get("if", "") for step in steps)
    scan = next(step for step in steps if step.get("name") == "SonarQube Scan")
    gate = next(step for step in steps if step.get("name") == "SonarQube Quality Gate")
    assert "if" not in scan
    assert "if" not in gate
