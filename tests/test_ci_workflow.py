import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tomllib
from importlib.metadata import entry_points
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from _pytest.config import default_plugins

from scripts import ci_gate_queue
from tests import refresh_durations
from tests.refresh_durations import ci_run_ids, ci_samples, median_durations

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parent.parent
_EQUIVALENCE = _ROOT / "tests/swarm_ledger/equivalence.sh"


def _pytest_command() -> str:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    step = next(step for step in workflow["jobs"]["unit"]["steps"] if step.get("name") == "Run tests")
    return next(line for line in step["run"].splitlines() if "pytest.main" in line)


def _rearms_hung_test_dump(fixture: ast.FunctionDef) -> bool:
    autouse = any(
        isinstance(decorator, ast.Call)
        and any(keyword.arg == "autouse" and getattr(keyword.value, "value", False) for keyword in decorator.keywords)
        for decorator in fixture.decorator_list
    )
    return autouse and any(
        isinstance(node, ast.Attribute)
        and node.attr == "dump_traceback_later"
        and isinstance(node.value, ast.Name)
        and node.value.id == "faulthandler"
        for node in ast.walk(fixture)
    )


def _slowest_committed_test(skip_rearmed: bool = True, skip_own_timeout: bool = False) -> float:
    rearmed = {
        path.relative_to(_ROOT).as_posix()
        for path in (_ROOT / "tests").rglob("test_*.py")
        if skip_rearmed
        and any(
            isinstance(node, ast.FunctionDef) and _rearms_hung_test_dump(node)
            for node in ast.parse(path.read_text()).body
        )
        or skip_own_timeout
        and any(
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets)
            and any(isinstance(call, ast.Attribute) and call.attr == "timeout" for call in ast.walk(node.value))
            for node in ast.parse(path.read_text()).body
        )
    }
    return max(
        max(
            seconds
            for nodeid, seconds in json.loads(
                subprocess.check_output(["git", "show", f"HEAD:{name}"], cwd=_ROOT, text=True)
            ).items()
            if nodeid.split("::", 1)[0] not in rearmed
        )
        for name in (".test_durations", ".test_durations-3.12")
    )


@pytest.mark.parametrize("plugin", ["pytest-xdist", "pytest-split"])
def test_dev_extra_declares_test_plugin(plugin):
    dev = tomllib.loads((_ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]["dev"]
    assert any(dep.startswith(plugin) for dep in dev)


def test_workflow_runs_whole_suite_in_parallel() -> None:
    command = _pytest_command()
    assert command.strip().startswith(
        (
            "workers=$(",
            "start=$SECONDS && status=0 && workers=$(",
            'if [[ -n "${QUEUE_SHARDS:-}" ]]; then SHARD="${SHARD%/*}/$QUEUE_SHARDS"; fi; '
            "start=$SECONDS && status=0 && workers=$(",
        )
    )
    assert "workers=$(env -u CI_QUEUE_TOKEN python -m scripts.ci_cpu_quota)" in command
    assert "ci_cpu_quota) && env -u CI_QUEUE_TOKEN python -c " in command
    assert '-n "$workers"' in command
    assert "-n auto" not in command
    assert "tests/" in command
    assert "-m unit" not in command


def test_workflow_worker_count_stays_within_this_container() -> None:
    prefix, separator, _ = (
        _pytest_command().strip().removeprefix("run: ").partition(" && env -u CI_QUEUE_TOKEN python -c ")
    )
    assert separator
    result = subprocess.run(
        ["bash", "-e", "-c", f'{prefix} && echo "$workers"'], cwd=_ROOT, capture_output=True, text=True, check=True
    )
    workers = int(result.stdout)
    quota = re.search(r"cpu quota (\S+),", result.stderr).group(1)
    assert 1 <= workers <= len(os.sched_getaffinity(0))
    assert quota == "None" or workers <= max(1, int(float(quota)))


def test_workflow_keeps_xdist_groups_on_one_worker():
    assert "--dist loadgroup" in _pytest_command()


def test_unit_shards_measure_no_coverage() -> None:
    command = _pytest_command()
    assert "--cov" not in command
    assert "matrix.cov" not in command
    include = _workflow()["jobs"]["unit"]["strategy"]["matrix"].get("include", [])
    assert include in (
        [],
        "${{ fromJSON(github.event_name == 'merge_group' && format('[{0}]', needs.split.outputs.queue_312)"
        ' || needs.split.outputs.source != \'\' && \'[{"python-version":"3.12","shard":"copy"}]\' || \'[]\') }}',
    )
    _, step = _unit_step_index(lambda s: s.get("name") == "Run tests")
    assert "COVERAGE_CORE" not in step.get("env", {})


def test_unit_shards_block_only_real_plugins():
    blocked = set(re.findall(r"-p no:(\S+)", _pytest_command()))
    known = {entry.name for entry in entry_points(group="pytest11")} | set(default_plugins)
    assert blocked
    assert blocked <= known


def _setup_python_steps(job: str) -> list[dict]:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    return [s for s in workflow["jobs"][job]["steps"] if s.get("uses", "").startswith("actions/setup-python")]


def test_lint_setup_python_caches_pip_keyed_on_pyproject():
    (step,) = _setup_python_steps("lint")
    assert step["with"]["cache"] == "pip"
    assert step["with"]["cache-dependency-path"] == "pyproject.toml"
    assert step["env"]["SEGMENT_DOWNLOAD_TIMEOUT_MINS"] == "1"


def _tests_workflow_steps() -> list[dict]:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    steps = [step for job in workflow["jobs"].values() for step in job.get("steps", [])]
    actions = {
        step["uses"].split(".github/actions/")[1] for step in steps if ".github/actions/" in step.get("uses", "")
    }
    for action in actions:
        steps += yaml.safe_load((_ROOT / ".github/actions" / action / "action.yml").read_text())["runs"].get(
            "steps", []
        )
    return steps


def test_tests_workflow_cache_restores_bound_download_timeout():
    restores = [
        step
        for step in _tests_workflow_steps()
        if step.get("uses", "").startswith("actions/cache/restore") and not step.get("with", {}).get("lookup-only")
    ]
    assert len(restores) >= 19
    for step in restores:
        assert step.get("env", {}).get("SEGMENT_DOWNLOAD_TIMEOUT_MINS") == "1", step.get("name", step["with"]["path"])


def test_every_delivery_upload_uses_the_bounded_retry_action():
    action = yaml.safe_load((_ROOT / ".github/actions/retry-upload/action.yml").read_text())
    default = int(action["inputs"]["attempt-seconds"]["default"])
    assert 0 < default <= 120
    pending = []
    for path in (_ROOT / ".github/workflows").glob("*.y*ml"):
        workflow = yaml.safe_load(path.read_text())
        triggers = workflow.get("on", workflow.get(True, {}))
        push = triggers.get("push") or {}
        dev_push = (
            "push" in triggers
            and any(Path("dev").match(pattern) for pattern in push.get("branches", ["dev"]))
            and not any(Path("dev").match(pattern) for pattern in push.get("branches-ignore", []))
        )
        if any(event in triggers for event in ("pull_request", "pull_request_target", "merge_group")) or dev_push:
            pending.append(path)
    seen = set()
    plain = []
    uploads = []
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        workflow = yaml.safe_load(path.read_text())
        for name, job in workflow["jobs"].items():
            uses = job.get("uses", "")
            if uses.startswith("./.github/workflows/"):
                pending.append(_ROOT / uses)
            for step in job.get("steps", []):
                uses = step.get("uses", "")
                if uses.lower().startswith("actions/upload-artifact@"):
                    plain.append((path.name, name, step.get("name")))
                if uses.endswith("/.github/actions/retry-upload"):
                    uploads.append(step)
    assert not plain, plain
    assert uploads
    for step in uploads:
        assert 0 < int(step.get("with", {}).get("attempt-seconds", default)) <= 120


def test_nats_server_download_retries_fit_inside_every_step_timeout():
    action = yaml.safe_load((_ROOT / ".github/actions/nats-server/action.yml").read_text())
    lines = [line for step in action["runs"]["steps"] for line in step.get("run", "").splitlines()]
    curl = next(line.split() for line in lines if line.strip().startswith("curl "))
    flags = {flag: curl[i + 1] for i, flag in enumerate(curl[:-1]) if flag.startswith("--")}
    attempts = int(flags["--retry"]) + 1
    restores = [step for step in action["runs"]["steps"] if step.get("uses", "").startswith("actions/cache/restore")]
    restore_seconds = sum(int(step["env"]["SEGMENT_DOWNLOAD_TIMEOUT_MINS"]) * 60 for step in restores)
    budget = restore_seconds + attempts * (int(flags["--max-time"]) + int(flags["--retry-delay"]))
    assert int(flags["--connect-timeout"]) < int(flags["--max-time"])
    steps = [
        step
        for pattern in ("*.yml", "*.yaml")
        for workflow in (_ROOT / ".github/workflows").glob(pattern)
        for job in (yaml.safe_load(workflow.read_text()).get("jobs") or {}).values()
        for step in job.get("steps", [])
        if step.get("uses", "").endswith("/actions/nats-server")
    ]
    assert steps
    for step in steps:
        assert "timeout-minutes" in step, step
        assert budget < int(step["timeout-minutes"]) * 60, step


def _nats_server_steps() -> dict[str, dict]:
    action = yaml.safe_load((_ROOT / ".github/actions/nats-server/action.yml").read_text())
    return {step["name"]: step for step in action["runs"]["steps"]}


@pytest.mark.parametrize("version", ["matching", "different", "broken", "missing"])
def test_nats_server_reuses_only_the_exact_runner_version(tmp_path, version):
    step = _nats_server_steps()["Resolve the pinned nats server"]
    commands = tmp_path / "bin"
    commands.mkdir()
    (commands / "uname").symlink_to("/usr/bin/uname")
    if version != "missing":
        binary = commands / "nats-server"
        expected = step["env"]["NATS_SERVER_RELEASE"] if version in {"matching", "broken"} else "v0.0.0"
        binary.write_text(f"#!/bin/bash\necho 'nats-server: {expected}'\nexit {1 if version == 'broken' else 0}\n")
        binary.chmod(0o755)
    output = tmp_path / "output"
    required = tmp_path / "env"
    subprocess.run(
        ["/bin/bash", "-euo", "pipefail", "-c", step["run"]],
        env={
            **step["env"],
            "PATH": str(commands),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_ENV": str(required),
        },
        check=True,
        capture_output=True,
        text=True,
    )
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values.get("installed", "false") == ("true" if version == "matching" else "false")
    assert required.read_text() == "NATS_SERVER_REQUIRED=1\n" if version == "matching" else not required.exists()


def test_nats_server_skips_archive_work_when_the_runner_version_matches():
    steps = _nats_server_steps()
    for name in (
        "Restore the pinned nats server archive",
        "Install the pinned nats server",
        "Save the pinned nats server archive",
    ):
        assert "steps.pin.outputs.installed != 'true'" in steps[name]["if"]


def test_nats_server_archive_is_cached_on_its_pinned_release_and_checksum():
    steps = _nats_server_steps()
    names = list(steps)
    restore = steps["Restore the pinned nats server archive"]
    install = steps["Install the pinned nats server"]
    save = steps["Save the pinned nats server archive"]
    assert names.index("Resolve the pinned nats server") < names.index(restore["name"]) < names.index(install["name"])
    assert names.index(install["name"]) < names.index(save["name"])
    assert restore["uses"] == "actions/cache/restore@v4"
    assert restore["with"] == {
        "path": "${{ steps.pin.outputs.archive }}",
        "key": "${{ steps.pin.outputs.name }}-${{ steps.pin.outputs.sha }}",
    }
    assert install["env"]["CACHE_HIT"] == "${{ steps.cache.outputs.cache-hit }}"
    assert save["uses"] == "actions/cache/save@v4"
    assert (
        save["if"]
        == "steps.pin.outputs.installed != 'true' && steps.cache.outputs.cache-hit != 'true' && github.ref == 'refs/heads/main'"
    )
    assert save["with"] == {"path": restore["with"]["path"], "key": "${{ steps.cache.outputs.cache-primary-key }}"}


def _run_nats_install(tmp_path: Path, cache_hit: str, cached: str) -> list[str]:
    name = "nats-server-v0-linux-amd64"
    binary = tmp_path / "src" / name / "nats-server"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\necho nats-server: v0\n")
    binary.chmod(0o755)
    good = tmp_path / "good.tar.gz"
    with tarfile.open(good, "w:gz") as tar:
        tar.add(binary.parent, arcname=name)
    archive = tmp_path / "runner" / f"{name}.tar.gz"
    archive.parent.mkdir()
    if cached == "valid":
        archive.write_bytes(good.read_bytes())
    elif cached == "corrupt":
        archive.write_bytes(b"corrupt")
    calls = tmp_path / "curl.log"
    stub = tmp_path / "bin" / "curl"
    stub.parent.mkdir()
    stub.write_text(
        '#!/usr/bin/env bash\necho "$@" >> "$CURL_LOG"\n'
        'while [[ $# -gt 0 ]]; do [[ "$1" == -o ]] && cp "$GOOD" "$2"; shift; done\n'
    )
    stub.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "CURL_LOG": str(calls),
        "GOOD": str(good),
        "RUNNER_TEMP": str(archive.parent),
        "GITHUB_PATH": str(tmp_path / "path"),
        "GITHUB_ENV": str(tmp_path / "env"),
        "CACHE_HIT": cache_hit,
        "NATS_SERVER_RELEASE": "v0",
        "NATS_SERVER_NAME": name,
        "NATS_SERVER_SHA256": hashlib.sha256(good.read_bytes()).hexdigest(),
        "NATS_SERVER_ARCHIVE": str(archive),
    }
    run = _nats_server_steps()["Install the pinned nats server"]["run"]
    subprocess.run(["bash", "-c", run], env=env, check=True, capture_output=True, text=True)
    assert (tmp_path / "env").read_text() == "NATS_SERVER_REQUIRED=1\n"
    return calls.read_text().splitlines() if calls.exists() else []


def test_nats_server_install_skips_the_download_on_a_verified_cache_hit(tmp_path):
    assert _run_nats_install(tmp_path, "true", "valid") == []


def test_nats_server_install_downloads_on_a_cache_miss(tmp_path):
    assert len(_run_nats_install(tmp_path, "", "none")) == 1


def test_nats_server_install_downloads_again_when_the_cached_archive_fails_its_checksum(tmp_path):
    assert len(_run_nats_install(tmp_path, "true", "corrupt")) == 1


def test_unit_setup_python_restores_no_pip_cache():
    (step,) = _setup_python_steps("unit")
    assert "cache" not in step["with"]


def _unit_step_index(predicate) -> tuple[int, dict]:
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit"]["steps"]
    (index,) = [i for i, s in enumerate(steps) if predicate(s)]
    return index, steps[index]


_TEST_ENV_KEY = "./.github/actions/test-env-key"


def _test_env_key_step() -> dict:
    """Return the one step of the shared action that names the test environment key."""
    action = yaml.safe_load((_ROOT / ".github/actions/test-env-key/action.yml").read_text())
    (step,) = action["runs"]["steps"]
    return step


def test_unit_installs_extras_with_uv_and_no_uv_cache() -> None:
    uv_index, uv = _unit_step_index(lambda s: s.get("uses", "").endswith("/.github/actions/setup-uv"))
    install_index, install = _unit_step_index(lambda s: s.get("name") == "Install dependencies")
    assert uv["with"]["enable-cache"] is False
    assert uv_index < install_index
    assert install["env"] == {
        "SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS": "0.dev${{ github.run_number }}",
        "PYTHON_PATH": "${{ steps.python.outputs.python-path }}",
        "BAKED_VENV": "/opt/agentihooks-venv",
    }
    assert install["run"].strip().splitlines() == [
        'if [[ -x "$BAKED_VENV/bin/python" && "$("$BAKED_VENV/bin/python" -c \'import sys; print(sys.base_prefix)\')" == "$pythonLocation" ]]; then ln -s "$BAKED_VENV" "$HOME/venv"; else uv venv --python "$PYTHON_PATH" "$HOME/venv"; fi',
        'uv pip install --offline --no-index --find-links /opt/wheelhouse --exact --constraint .github/test-requirements.lock --python "$HOME/venv/bin/python" --excludes .github/test-excludes.txt -e ".[dev,all]" && { echo "::notice title=Wheelhouse hit::The runner wheelhouse served the install offline"; exit 0; }',
        'echo "::notice title=Wheelhouse miss::The runner wheelhouse cannot serve the install; fetching from PyPI"',
        'bash .github/scripts/pypi-retry.sh "Install dependencies" -- uv pip install --exact --constraint .github/test-requirements.lock --python "$HOME/venv/bin/python" --excludes .github/test-excludes.txt -e ".[dev,all]"',
    ]


def test_unit_restores_one_venv_per_interpreter_and_dependency_files() -> None:
    _, cache = _unit_step_index(lambda s: s.get("id") == "venv")
    _, python = _unit_step_index(lambda s: s.get("uses", "").startswith("actions/setup-python"))
    assert cache["with"]["path"] == "~/venv"
    assert cache["with"]["key"] == "${{ steps.day.outputs.key }}"
    _, day = _unit_step_index(lambda s: s.get("id") == "day")
    assert day["uses"] == _TEST_ENV_KEY
    assert day["with"] == {"python-version": f"${{{{ steps.{python['id']}.outputs.python-version }}}}"}
    step = _test_env_key_step()
    key = step["env"]["KEY_PREFIX"] + step["env"]["KEY_INPUTS"]
    assert "${{ runner.os }}" in key
    assert "${{ inputs.python-version }}" in key
    assert "${{ hashFiles('pyproject.toml', '.github/test-excludes.txt') }}" in key
    assert "${{ hashFiles('.github/test-requirements.lock') }}" in key
    assert step["run"].splitlines() == [
        "date=$(date -u +%F)",
        'echo "key=$KEY_PREFIX-$date-$KEY_INPUTS" >> "$GITHUB_OUTPUT"',
    ]


def test_records_name_the_test_environment_when_a_self_hosted_runner_skips_its_restore() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    jobs = workflow["jobs"]
    for name in ("collect", "test-count", "unit", "unit-selected"):
        restore = next(step for step in jobs[name]["steps"] if step.get("id") == "venv")
        assert restore["if"] == "runner.environment != 'self-hosted'"
    environments = [
        value
        for job in (jobs["collect"], jobs["test-count"], jobs["unit"], jobs["unit-selected"])
        for step in job.get("steps", [])
        for name, value in step.get("env", {}).items()
        if name in ("ENVIRONMENT", "TEST_COUNT_ENVIRONMENT")
    ]
    assert environments
    assert set(environments) == {"${{ steps.day.outputs.key }}"}


def test_a_restored_venv_skips_uv_and_the_install() -> None:
    _, cache = _unit_step_index(lambda s: s.get("id") == "venv")
    hit = f"steps.{cache['id']}.outputs.cache-hit != 'true'"
    for predicate in (
        lambda s: s.get("uses", "").endswith("/.github/actions/setup-uv"),
        lambda s: s.get("name") == "Install dependencies",
    ):
        _, step = _unit_step_index(predicate)
        assert step["if"] == hit


def test_unit_tests_run_from_the_venv():
    path_index, path = _unit_step_index(lambda s: s.get("name") == "Use the test environment")
    run_index, _ = _unit_step_index(lambda s: s.get("name") == "Run tests")
    assert path["run"].strip() == 'echo "$(readlink -f "$HOME/venv")/bin" >> "$GITHUB_PATH"'
    assert path_index < run_index


def test_only_the_first_shard_installs_the_pinned_codex_cli_and_requires_its_live_test():
    job = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit"]
    release = job["env"]["CODEX_RELEASE"]
    assert re.fullmatch(r"rust-v\d+\.\d+\.\d+", release)
    only = "matrix.python-version == '3.12' && matrix.shard == 1"
    restore_index, restore = _unit_step_index(lambda s: s.get("id") == "codex")
    install_index, install = _unit_step_index(lambda s: s.get("name") == "Install the Codex CLI")
    use_index, use = _unit_step_index(lambda s: s.get("name") == "Use the Codex CLI")
    run_index, _ = _unit_step_index(lambda s: s.get("name") == "Run tests")
    assert restore["if"] in (only, f"needs.split.outputs.source == '' && {only}")
    assert restore["uses"] == "actions/cache/restore@v4"
    assert restore["with"] == {"path": "~/codex", "key": "codex-${{ runner.os }}-${{ env.CODEX_RELEASE }}"}
    install_if = "steps.codex.outcome == 'success' && steps.codex.outputs.cache-hit != 'true'"
    assert install["if"] in (install_if, f"needs.split.outputs.source == '' && {install_if}")
    assert install["run"].startswith("set -o pipefail\n")
    assert "releases/download/${CODEX_RELEASE}/codex-x86_64-unknown-linux-musl.tar.gz" in install["run"]
    use_if = "steps.codex.outcome == 'success'"
    assert use["if"] in (use_if, f"needs.split.outputs.source == '' && {use_if}")
    assert use["run"].strip().splitlines() == [
        'echo "$HOME/codex" >> "$GITHUB_PATH"',
        'echo "CODEX_CLI_REQUIRED=1" >> "$GITHUB_ENV"',
    ]
    assert restore_index < install_index < use_index < run_index


def test_main_seeds_the_codex_cache_that_unit_shards_restore():
    workflows = _ROOT / ".github/workflows"
    jobs = yaml.safe_load((workflows / "test.yml").read_text())["jobs"]
    seed_workflow = yaml.safe_load((workflows / "codex-cache.yml").read_text())
    triggers = seed_workflow[True]
    assert "schedule" in triggers
    assert triggers["push"]["branches"] == ["main"]
    seed = seed_workflow["jobs"]["seed"]
    assert (
        seed["env"]["CODEX_RELEASE"]
        == jobs["unit"]["env"]["CODEX_RELEASE"]
        == jobs["unit-selected"]["env"]["CODEX_RELEASE"]
    )
    assert "'anton-oss'" in seed["runs-on"]
    restore = next(step for step in seed["steps"] if step.get("id") == "codex")
    assert restore["uses"] == "actions/cache@v4"
    assert restore["with"] == {"path": "~/codex", "key": "codex-${{ runner.os }}-${{ env.CODEX_RELEASE }}"}
    install = next(step for step in seed["steps"] if step.get("name") == "Install the Codex CLI")
    assert restore["if"] == "runner.environment == 'self-hosted'"
    assert install["if"] == "steps.codex.outcome == 'success' && steps.codex.outputs.cache-hit != 'true'"
    assert "releases/download/${CODEX_RELEASE}/codex-x86_64-unknown-linux-musl.tar.gz" in install["run"]


def test_main_seeds_the_nats_server_cache_that_unit_shards_restore():
    steps = yaml.safe_load((_ROOT / ".github/workflows/codex-cache.yml").read_text())["jobs"]["seed"]["steps"]
    names = [step.get("name") for step in steps]
    take = steps[names.index("Take the nats server action")]
    seed = steps[names.index("Seed the pinned nats server")]
    assert take["uses"] == "actions/checkout@v4"
    assert take["with"] == {"sparse-checkout": ".github/actions/nats-server"}
    assert seed["uses"] == "./.github/actions/nats-server"
    assert take["if"] == seed["if"] == "runner.environment == 'self-hosted'"
    assert steps.index(take) < steps.index(seed)


def test_unit_install_keeps_playwright_and_excludes_the_grpc_exporter():
    excludes = (_ROOT / ".github/test-excludes.txt").read_text().split()
    assert excludes == ["opentelemetry-exporter-otlp-proto-grpc"]


def test_queue_environment_matches_the_baked_browser_and_invalidates_old_venvs() -> None:
    workflow = _workflow()
    assert (_ROOT / ".github/test-constraints.txt").read_text().splitlines() == [
        "playwright==1.63.0",
        "pytest<9.2",
        "--constraint test-requirements.lock",
    ]
    assert "${{ hashFiles('.github/test-constraints.txt') }}" in _test_env_key_step()["env"]["KEY_INPUTS"]
    for job in ("collect", "test-count", "split", "unit"):
        assert workflow["jobs"][job]["env"]["UV_CONSTRAINT"] == "${{ github.workspace }}/.github/test-constraints.txt"
        cache = next(step for step in workflow["jobs"][job]["steps"] if step.get("id") == "venv")
        day = next(step for step in workflow["jobs"][job]["steps"] if step.get("id") == "day")
        assert cache["with"]["key"] == "${{ steps.day.outputs.key }}"
        assert day["uses"] == _TEST_ENV_KEY


def test_every_job_sharing_the_test_environment_installs_the_baked_browser_version() -> None:
    sharing, unpinned = [], []
    for path in sorted((_ROOT / ".github/workflows").glob("*.yml")):
        for name, job in (yaml.safe_load(path.read_text())["jobs"] or {}).items():
            if any(step.get("uses") == _TEST_ENV_KEY for step in job.get("steps", [])):
                sharing.append(f"{path.name}:{name}")
                if (job.get("env") or {}).get(
                    "UV_CONSTRAINT"
                ) != "${{ github.workspace }}/.github/test-constraints.txt":
                    unpinned.append(f"{path.name}:{name}")
    assert "count-record.yml:count-record" in sharing
    assert "test.yml:unit" in sharing
    assert unpinned == []


def test_every_test_environment_key_comes_from_the_shared_action() -> None:
    keyed, stray = set(), []
    for path in sorted((_ROOT / ".github/workflows").glob("*.yml")):
        text = path.read_text()
        if "venv-${{" in text:
            stray.append(path.name)
        for name, job in (yaml.safe_load(text)["jobs"] or {}).items():
            steps = job.get("steps", [])
            caches = [step for step in steps if (step.get("with") or {}).get("path") == "~/venv"]
            if not caches:
                continue
            day = next((step for step in steps if step.get("id") == "day"), None)
            python = next((step for step in steps if step.get("uses", "").startswith("actions/setup-python")), None)
            assert day and python, f"{path.name}:{name}"
            assert day.get("uses") == _TEST_ENV_KEY, f"{path.name}:{name}"
            assert day["with"] == {"python-version": f"${{{{ steps.{python['id']}.outputs.python-version }}}}"}
            for cache in caches:
                saves = cache["uses"].startswith("actions/cache/save")
                assert steps.index(day) < steps.index(cache), f"{path.name}:{name}"
                assert cache["with"]["key"] == (
                    "${{ steps.venv.outputs.cache-primary-key }}" if saves else "${{ steps.day.outputs.key }}"
                ), f"{path.name}:{name}"
            keyed.add(path.name)
    assert {"count-record.yml", "test.yml"} <= keyed
    assert stray == []


def test_queue_browser_setup_cannot_enter_the_downloading_action():
    steps = _workflow()["jobs"]["unit"]["steps"]
    install = next(step for step in steps if step.get("uses") == "./.github/actions/browser-cache")
    assert "github.event_name != 'merge_group'" in install["if"]
    offline = next(step for step in steps if "use-image.sh" in step.get("run", ""))
    assert (
        offline["if"]
        == "needs.split.outputs.source == '' && matrix.python-version == '3.12' && github.event_name == 'merge_group'"
    )
    assert steps.index(offline) < steps.index(next(step for step in steps if step.get("name") == "Run tests"))
    assert offline["env"]["PLAYWRIGHT_BROWSERS_PATH"] == "${{ github.workspace }}/.playwright"


def test_only_a_dev_push_saves_the_test_environment_after_installing_it() -> None:
    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    callers = {
        name: job["steps"] for name, job in jobs.items() if any(s.get("id") == "venv" for s in job.get("steps", []))
    }
    recorder_path = _ROOT / ".github/workflows/count-record.yml"
    if recorder_path.exists():
        recorder = yaml.safe_load(recorder_path.read_text())["jobs"]["count-record"]
        assert "count-record" not in jobs
        jobs["count-record"] = recorder
        callers["count-record"] = recorder["steps"]
    expected = {
        "collect",
        "count-record",
        "split",
        "test-count",
        "type-gate-tree",
        "unit",
        "unit-rerun",
        "unit-selected",
    }
    assert set(callers) == expected | ({"type-gate"} if "type-gate" in jobs else set())
    for name, steps in callers.items():
        restore = next(step for step in steps if step.get("id") == "venv")
        assert restore["uses"] == "actions/cache/restore@v4"
        saves = [
            step for step in steps if step.get("uses") == "actions/cache/save@v4" and step["with"]["path"] == "~/venv"
        ]
        guards = {
            "unit-selected": "github.event_name == 'pull_request'",
            "collect": "github.event_name != 'push'",
            "test-count": "github.event_name != 'push'",
            "type-gate": "github.event_name != 'push'",
        }
        if name in guards:
            assert guards[name] in jobs[name]["if"]
            assert saves == []
            continue
        [save] = saves
        install = next(step for step in steps if step.get("name") == "Install dependencies")
        assert save["name"] == "Save the test environment from dev"
        assert save["with"] == {"path": restore["with"]["path"], "key": "${{ steps.venv.outputs.cache-primary-key }}"}
        assert save["if"] == (
            "env.UNIT_SOURCE == '' && steps.venv.outcome == 'success' && steps.venv.outputs.cache-hit != 'true'"
            " && github.event_name == 'push' && github.ref == 'refs/heads/dev'"
        )
        assert steps.index(restore) < steps.index(install) < steps.index(save)
    assert not any(
        step.get("uses") == "actions/cache@v4" and "venv" in step.get("with", {}).get("path", "")
        for job in jobs.values()
        for step in job.get("steps", [])
    )


def test_unit_matrix_runs_one_shard_per_split() -> None:
    command = _pytest_command()
    assert '--shard "$SHARD"' in command
    _, step = _unit_step_index(lambda s: s.get("name") == "Run tests")
    split = r"^\$\{\{ matrix\.shard \}\}/\$\{\{ matrix\.python-version == '3\.12' && (\d+) \|\| (\d+) \}\}$"
    coverage_shards, plain_shards = (int(count) for count in re.search(split, step["env"]["SHARD"]).groups())
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    matrix = workflow["jobs"]["unit"]["strategy"]["matrix"]
    excluded = {(entry["python-version"], entry["shard"]) for entry in matrix.get("exclude", []) if "shard" in entry}
    assert matrix["python-version"] == ["3.12"]
    assert [shard for shard in matrix["shard"] if ("3.12", shard) not in excluded] == list(
        range(1, coverage_shards + 1)
    )
    assert coverage_shards >= plain_shards > 1
    merge = next(step for step in workflow["jobs"]["sonar"]["steps"] if step.get("name") == "Merge shard coverage")
    assert 'combine.sh --downloaded "$SHARDS" ' in merge["run"]
    assert merge["env"]["SHARDS"] == (
        f"${{{{ needs.select.outputs.scope == 'selected' && needs.select.outputs.count || {coverage_shards} }}}}"
    )
    assert "--splits" not in command


DIRECT_PUSH = "github.event_name == 'push' && needs.graded-base.outputs.graded_start != 'true'"
NOT_QUEUE_PUSH = "(github.event_name != 'push' || needs.graded-base.outputs.graded_start != 'true')"


@pytest.mark.feature("ci-direct-dev-push-fully-graded")
def test_a_dev_push_grades_the_gates_and_mutation_from_the_graded_revision_unless_it_starts_there() -> None:
    from scripts.ci_lab import expressions

    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    for name in ("lint", "lint-actions", "type-gate", "semgrep", "test-count"):
        assert NOT_QUEUE_PUSH in jobs[name]["if"]
    for name in ("mutation-plan", "mutation-stats", "mutation-refine", "mutation-shard", "mutation"):
        assert f"({DIRECT_PUSH})" in jobs[name]["if"]
    for name, job in jobs.items():
        if "needs.graded-base" in json.dumps(job):
            assert "graded-base" in job["needs"], name
    for graded_start, runs in (("true", False), ("false", True), ("", True)):
        context = {"github.event_name": "push", "needs.graded-base.outputs.graded_start": graded_start}
        assert expressions.evaluate(NOT_QUEUE_PUSH, context) is runs
        assert expressions.evaluate(DIRECT_PUSH, context) is runs
    graded, before = "g" * 40, "b" * 40
    for event, base in (("push", graded), ("pull_request", "origin/dev")):
        context = {
            "github.event_name": event,
            "github.base_ref": "dev" if event == "pull_request" else "",
            "github.event.before": before,
            "github.event.pull_request.base.sha": "",
            "github.event.merge_group.base_sha": "",
            "needs.graded-base.outputs.base": graded if event == "push" else "",
            "needs.reuse.outputs.grader": before,
            "inputs.base": "",
            "needs.mutation-plan.outputs.forwarded": "false",
        }
        plan = {step.get("name"): step for step in jobs["mutation-plan"]["steps"]}
        for name in (
            "Size mutation shards from stored timings",
            "Hold the planned mutation bases to the protected grader",
        ):
            assert expressions.interpolate(plan[name]["env"]["BASE"], context) == base
        for name in ("lint", "type-gate", "test-count"):
            steps = {step.get("name"): step for step in jobs[name]["steps"]}
            assert expressions.interpolate(steps["Check out the base revision"]["env"]["BASE"], context) == base
        assert expressions.interpolate(jobs["semgrep"]["with"]["base"], context) == base
        if event == "push":
            assert expressions.holds(plan["Check out the protected mutation grader"]["if"], context)
            for job in ("mutation-plan", "mutation-stats", "mutation-shard"):
                steps = {step.get("name"): step for step in jobs[job]["steps"]}
                assert (
                    expressions.interpolate(steps["Check out the protected mutation grader"]["env"]["GRADER"], context)
                    == graded
                )
            types = {step.get("name"): step for step in jobs["type-gate"]["steps"]}
            assert expressions.interpolate(types["Check out the protected grader"]["env"]["GRADER"], context) == graded
            shard = {step.get("name"): step for step in jobs["mutation-shard"]["steps"]}
            assert expressions.holds(shard["Mutate dispatched Python files"]["if"], context)


PUSH_GATES = (
    "lint",
    "lint-actions",
    "type-gate",
    "semgrep",
    "test-count",
    "mutation-plan",
    "mutation-stats",
    "mutation",
)


def _promotion_refusal() -> dict:
    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    ready = jobs["promotion-ready"]
    assert {"graded-base", *PUSH_GATES} <= set(ready["needs"])
    [refusal] = [step for step in ready["steps"] if "GRADED" in step.get("env", {})]
    return refusal


def _promotion_grade(refusal: dict, graded_start: str, results: dict[str, str], graded: str = "success") -> bool:
    from scripts.ci_lab import expressions

    context = {
        "needs.graded-base.result": graded,
        "needs.graded-base.outputs.graded_start": graded_start,
        "needs.mutation-plan.outputs.forwarded": "false",
        "needs.mutation-plan.outputs.collected": "false",
        "needs.mutation-plan.outputs.shards": "[0, 1]",
        "needs.mutation-plan.outputs.stats_parts": "[0, 1]",
        **{f"needs.{name}.result": results.get(name, "success") for name in PUSH_GATES},
    }
    return expressions.interpolate(refusal["env"]["GRADED"], context) == "true"


@pytest.mark.feature("ci-direct-dev-push-fully-graded")
def test_promotion_refuses_a_direct_push_whose_gate_or_mutation_did_not_pass() -> None:
    refusal = _promotion_refusal()
    for granted in (True, False):
        run = subprocess.run(["bash", "-c", refusal["run"]], env={"GRADED": str(granted).lower()}, capture_output=True)
        assert (run.returncode == 0) is granted
    assert _promotion_grade(refusal, "false", {}) is True
    for gate in PUSH_GATES:
        for result in ("skipped", "failure", "cancelled"):
            assert _promotion_grade(refusal, "false", {gate: result}) is False, (gate, result)
    assert _promotion_grade(refusal, "", {}, graded="failure") is False
    assert _promotion_grade(refusal, "", {}, graded="skipped") is False


@pytest.mark.feature("ci-direct-dev-push-fully-graded")
def test_promotion_accepts_a_queue_push_starting_at_the_graded_revision_with_its_gates_skipped() -> None:
    assert _promotion_grade(_promotion_refusal(), "true", dict.fromkeys(PUSH_GATES, "skipped")) is True


def test_a_hung_unit_shard_fails_near_twice_the_slowest_shard():
    slowest_shard_minutes = 336 / 60
    unit = _workflow()["jobs"]["unit"]
    steps = {step.get("name"): step for step in unit["steps"]}
    timeout = steps["Run tests"]["timeout-minutes"]
    assert 2 * slowest_shard_minutes <= timeout <= 3 * slowest_shard_minutes
    browser = steps["Install the browser that page tests drive"]["timeout-minutes"]
    assert unit["timeout-minutes"] >= browser + timeout + 2


def test_a_hung_unit_test_dumps_every_thread_stack_within_a_minute():
    command = _pytest_command()
    slowest_test = _slowest_committed_test()
    timeout = int(re.search(r"-o faulthandler_timeout=(\d+)", command).group(1))
    assert slowest_test < timeout <= 60
    assert _slowest_committed_test(skip_rearmed=False, skip_own_timeout=True) < int(
        re.search(r"--timeout=(\d+)", command).group(1)
    )
    assert "no:faulthandler" not in command
    assert "faulthandler_exit_on_timeout" not in command


def test_the_hung_test_bound_reads_the_committed_durations_not_the_downloaded_copy(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name in (".test_durations", ".test_durations-3.12"):
        (tmp_path / name).write_text(json.dumps({"tests/test_a.py::test_a": 1.0}))
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "d"], check=True
    )
    for name in (".test_durations", ".test_durations-3.12"):
        (tmp_path / name).write_text(json.dumps({"tests/test_a.py::test_a": 90.0}))
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    assert _slowest_committed_test() == 1.0


def test_the_hung_test_bound_skips_a_file_that_rearms_its_own_dump(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text("def test_a():\n    pass\n")
    (tmp_path / "tests/test_slow.py").write_text(
        "@pytest.fixture(autouse=True)\ndef rearm():\n    faulthandler.dump_traceback_later(250)\n"
    )
    durations = {"tests/test_a.py::test_a": 1.0, "tests/test_slow.py::test_slow": 90.0}
    for name in (".test_durations", ".test_durations-3.12"):
        (tmp_path / name).write_text(json.dumps(durations))
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "d"], check=True
    )
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    assert _slowest_committed_test() == 1.0
    (tmp_path / "tests/test_slow.py").write_text("def test_slow():\n    pass\n")
    assert _slowest_committed_test() == 90.0


def test_the_timeout_bound_skips_only_a_file_that_sets_its_own_timeout(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text("def test_a():\n    pass\n")
    (tmp_path / "tests/test_slow.py").write_text("pytestmark = pytest.mark.timeout(250)\n")
    durations = {"tests/test_a.py::test_a": 1.0, "tests/test_slow.py::test_slow": 90.0}
    for name in (".test_durations", ".test_durations-3.12"):
        (tmp_path / name).write_text(json.dumps(durations))
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "d"], check=True
    )
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    assert _slowest_committed_test(skip_rearmed=False, skip_own_timeout=True) == 1.0
    assert _slowest_committed_test(skip_rearmed=False) == 90.0
    (tmp_path / "tests/test_slow.py").write_text("@pytest.mark.timeout(250)\ndef test_other():\n    pass\n")
    assert _slowest_committed_test(skip_rearmed=False, skip_own_timeout=True) == 90.0


def test_tests_keep_dev_pull_request_and_integration_triggers():
    triggers = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())[True]
    assert set(triggers["pull_request"]["branches"]) in ({"dev", "main"}, {"dev"})
    assert triggers["push"]["branches"] == ["dev"]
    assert triggers["merge_group"] == {"types": ["checks_requested"]}


def test_ruff_runs_in_the_tests_workflow_only():
    workflows = sorted((_ROOT / ".github/workflows").glob("*.yml"))
    assert [w.name for w in workflows if "ruff" in w.read_text()] == ["test.yml"]


def _browser_install(steps):
    return next(
        step
        for step in steps
        if "playwright install --with-deps chromium" in step.get("run", "")
        or step.get("uses", "").endswith("/.github/actions/browser-cache")
    )


def _browser_setup_steps(steps):
    install = _browser_install(steps)
    if "uses" in install:
        action = yaml.safe_load((_ROOT / ".github/actions/browser-cache/action.yml").read_text())
        return action["runs"]["steps"]
    return steps


def test_lint_runs_the_artifact_sanity_checks_in_a_real_browser():
    steps = _workflow()["jobs"]["lint-actions"]["steps"]
    install = _browser_install(steps)
    check = next(s for s in steps if s.get("name") == "Artifact sanity checks")
    assert steps.index(install) < steps.index(check)
    assert {p.suffix for p in (_ROOT / "tests/fixtures/artifacts").iterdir()} == {".md", ".json", ".svg"}


def test_queued_merges_select_artifact_checks_against_the_queue_base():
    select = next(s for s in _workflow()["jobs"]["lint-actions"]["steps"] if s.get("id") == "artifacts")
    assert select["env"]["BASE"] == (
        "${{ github.event_name == 'pull_request' && github.base_ref == 'dev' && 'origin/dev'"
        " || github.event.pull_request.base.sha || github.event.merge_group.base_sha"
        " || needs.graded-base.outputs.base || github.event.before || inputs.base }}"
    )


def _mutation_workflow():
    separate = _ROOT / ".github/workflows/mutation.yml"
    path = separate if separate.is_file() else _ROOT / ".github/workflows/test.yml"
    return yaml.safe_load(path.read_text())


def test_mutation_job_installs_chromium_before_mutating():
    steps = _mutation_workflow()["jobs"]["mutation-shard"]["steps"]
    names = [s.get("name") for s in steps]
    install = _browser_install(steps)
    assert install["name"] == "Install the browser that page tests drive"
    if "run" in install:
        assert install["run"] == "python -m playwright install --with-deps chromium"
    assert names.index("Install dependencies") < steps.index(install) < names.index("Mutate changed Python files")


def test_mutation_browser_setup_is_selected_bounded_and_reports_failure():
    steps = _mutation_workflow()["jobs"]["mutation-shard"]["steps"]
    names = [step.get("name") for step in steps]
    assert "Select mutation tests before browser setup" not in names
    install = names.index("Install the browser that page tests drive")
    assert steps[install]["if"] == "needs.mutation-plan.outputs.browser == 'true'"
    assert steps[install]["id"] == "browser"
    assert steps[install]["timeout-minutes"] == 6
    job = _mutation_workflow()["jobs"]["mutation-shard"]
    assert job["env"]["PLAYWRIGHT_BROWSERS_PATH"] == "${{ github.workspace }}/.playwright"
    selection = next(step for step in steps if step.get("name") == "Download planned mutation test selection")
    assert selection["with"]["name"] == "mutation-selection"
    failure = next(step for step in steps if step.get("name") == "Report browser setup failure")
    assert failure["if"] == "failure() && steps.browser.outcome == 'failure'"
    assert "::error::" in failure["run"]
    assert "six minute" in failure["run"]
    assert "exit 1" in failure["run"]


def test_mutation_browser_dependencies_use_the_responsive_mirror():
    steps = _mutation_workflow()["jobs"]["mutation-shard"]["steps"]
    setup = _browser_setup_steps(steps)
    mirror = next(step for step in setup if step.get("name") == "Use the Ubuntu archive for browser dependencies")
    install = _browser_install(setup)
    assert setup.index(mirror) < setup.index(install)
    assert mirror["if"] in (
        "steps.selection.outputs.browser == 'true'",
        "steps.launch.outputs.ready != 'true'",
        "steps.launch.outputs.ready != 'true' && runner.environment == 'github-hosted'",
    )
    assert mirror["run"] in (
        r"sudo sed -i '/azure\.archive\.ubuntu\.com/d' /etc/apt/apt-mirrors.txt",
        r"timeout 60s sudo sed -i '/azure\.archive\.ubuntu\.com/d' /etc/apt/apt-mirrors.txt",
    )
    assert mirror.get("timeout-minutes") == 1 or mirror["run"].startswith("timeout 60s ")


def test_lint_and_equivalence_browser_installs_have_the_same_timeout():
    lint = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint-actions"]["steps"]
    equivalence = yaml.safe_load((_ROOT / ".github/workflows/equivalence.yml").read_text())["jobs"][
        "ledger-equivalence"
    ]["steps"]
    for steps in (lint, equivalence):
        assert _browser_install(steps)["timeout-minutes"] == 6


def test_lint_and_equivalence_browser_setup_uses_the_working_mirror():
    lint = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint-actions"]["steps"]
    equivalence = yaml.safe_load((_ROOT / ".github/workflows/equivalence.yml").read_text())["jobs"][
        "ledger-equivalence"
    ]["steps"]
    for steps in (lint, equivalence):
        setup = _browser_setup_steps(steps)
        mirror = next(step for step in setup if step.get("name") == "Use the Ubuntu archive for browser dependencies")
        assert setup.index(mirror) < setup.index(_browser_install(setup))
        assert mirror["run"] in (
            r"sudo sed -i '/azure\.archive\.ubuntu\.com/d' /etc/apt/apt-mirrors.txt",
            r"timeout 60s sudo sed -i '/azure\.archive\.ubuntu\.com/d' /etc/apt/apt-mirrors.txt",
        )
        assert mirror.get("timeout-minutes") == 1 or mirror["run"].startswith("timeout 60s ")
    install = _browser_install(lint)
    if "run" in install:
        mirror = next(step for step in lint if step.get("name") == "Use the Ubuntu archive for browser dependencies")
        assert "if" not in mirror
    else:
        assert install["if"] == "${{ !cancelled() && steps.artifacts.outputs.browser == 'true' }}"


def test_equivalence_runs_storage_then_page_replays_each_group_at_once():
    steps = _equivalence_steps()
    script = _EQUIVALENCE.read_text()
    store, pages = _equivalence_group("store"), _equivalence_group("page")
    assert store.count("repository_replay.py") == 3 and "page_replay.py" not in store
    assert pages.count("page_replay.py") == 3 and "repository_replay.py" not in pages
    for run in (store, pages):
        assert run.count(" &\n") == 3
        assert run.index(" &\n") < run.index("settle") < run.index("cmp ")
    assert "|| failed=1" in script and 'return "$failed"' in script
    assert 'cat "$RUNNER_TEMP/$name.log"' in script and "return 1" in script
    [store_step] = [step for step in steps if step.get("run", "").endswith(" store")]
    [page_step] = [step for step in steps if step.get("run", "").endswith(" page")]
    assert steps.index(store_step) < steps.index(_browser_install(steps)) < steps.index(page_step)
    assert "Path('head/" not in script


def test_equivalence_plants_each_fault_in_a_file_that_exists():
    script = _equivalence_group("plant").split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    loop = next(node for node in ast.walk(ast.parse(script)) if isinstance(node, ast.For))
    planted = [(ast.literal_eval(entry.elts[0].args[0]), ast.literal_eval(entry.elts[1])) for entry in loop.iter.elts]
    assert [path.split("/", 1)[0] for path, _ in planted] == ["fault-store", "fault-chat"]
    for path, needle in planted:
        assert (_ROOT / path.split("/", 1)[1]).read_text().count(needle) == 1


def test_equivalence_grades_with_the_base_copy():
    steps = _equivalence_steps()
    [base] = [step for step in steps if step.get("with", {}).get("path") == "base"]
    assert base["with"]["ref"] == "${{ steps.comparison-base.outputs.sha }}"
    [pick] = [step for step in steps if step.get("name") == "Pick the protected grader"]
    assert pick["run"].startswith("if [[ -f base/tests/swarm_ledger/equivalence.sh ]]; then\n")
    assert pick["run"].index('"GRADER=$PWD/base"') < pick["run"].index("else") < pick["run"].index('"GRADER=$PWD/head"')
    assert pick["run"].index("else") < pick["run"].index("::warning::")
    graded = [step for step in steps if "equivalence.sh" in step.get("run", "") and step is not pick]
    assert [step["run"] for step in graded] == [
        f'bash "$GRADER/tests/swarm_ledger/equivalence.sh" {group}' for group in ("plant", "store", "page")
    ]
    assert all(steps.index(base) < steps.index(pick) < steps.index(step) for step in graded)
    assert _browser_install(steps)["uses"] == "./base/.github/actions/browser-cache"
    for step in steps:
        run = step.get("run", "")
        assert "cmp " not in run and "_replay.py" not in run and "head/tests" not in run
        assert step is pick or "GITHUB_ENV" not in run
    script = _EQUIVALENCE.read_text()
    assert 'replays=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)' in script and "head/tests" not in script


def test_equivalence_compares_against_the_dev_parent_of_the_tested_merge(tmp_path):
    steps = _equivalence_steps()
    assert steps[0]["with"]["fetch-depth"] == 2
    [selector] = [step for step in steps if step.get("id") == "comparison-base"]
    head = tmp_path / "head"
    head.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid", "-c", "commit.gpgsign=false", *args],
            cwd=head,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q", "-b", "dev")
    git("commit", "-q", "--allow-empty", "-m", "event base")
    event_base = git("rev-parse", "HEAD")
    git("switch", "-q", "-c", "pr")
    git("commit", "-q", "--allow-empty", "-m", "pull request")
    git("switch", "-q", "dev")
    git("commit", "-q", "--allow-empty", "-m", "page change merged to dev later")
    dev = git("rev-parse", "HEAD")
    git("merge", "-q", "--no-ff", "pr", "-m", "tested merge")
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-e", "-c", selector["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    assert output.read_text() == f"sha={dev}\n"
    assert dev != event_base


def _equivalence_steps() -> list[dict]:
    return yaml.safe_load((_ROOT / ".github/workflows/equivalence.yml").read_text())["jobs"]["ledger-equivalence"][
        "steps"
    ]


def _equivalence_group(name: str) -> str:
    return _EQUIVALENCE.read_text().split(f"\n{name}() {{\n", 1)[1].split("\n}\n", 1)[0]


def test_equivalence_runs_only_on_ledger_pull_requests_without_a_body_marker():
    workflow = yaml.safe_load((_ROOT / ".github/workflows/equivalence.yml").read_text())
    job = workflow["jobs"]["ledger-equivalence"]
    assert "if" not in job
    assert all("pull_request.body" not in str(step.get("if", "")) for step in job["steps"])
    [head] = [step for step in job["steps"] if step.get("with", {}).get("path") == "head"]
    assert "ref" not in head["with"]
    assert workflow[True]["pull_request"] == {
        "branches": ["dev"],
        "paths": ["scripts/swarm_ledger/**", "tests/swarm_ledger/**", ".github/workflows/equivalence.yml"],
    }


def test_mutation_gate_plants_itself_whenever_its_code_changes():
    steps = _workflow()["jobs"]["lint-actions"]["steps"]
    [changed] = [step for step in steps if step.get("id") == "self-plant"]
    assert changed["if"] == "${{ !cancelled() && github.event_name == 'pull_request' }}"
    listed = changed["run"].split("for path in ", 1)[1].split("; do", 1)[0].replace("\\\n", " ").split()
    assert {"scripts/ci_mutation", "tests/mutation_self_plant", "hooks/context/conditions.py", "pyproject.toml"} <= set(
        listed
    )
    assert 'if ! git diff --quiet "$base" HEAD -- "$path"; then' in changed["run"]
    [grade] = [step for step in steps if "self-plant-$mode" in step.get("run", "")]
    assert grade["run"].startswith('grader="$RUNNER_TEMP/grader/tests/mutation_self_plant/plant.py"\n')
    assert "for mode in kill survive; do" in grade["run"] and " &\n" in grade["run"]
    assert 'exit "$failed"' in grade["run"]
    later = steps[steps.index(changed) + 1 : steps.index(grade) + 1]
    assert all("steps.self-plant.outputs.changed == 'true'" in step["if"] for step in later)
    names = [step.get("name") for step in steps]
    assert names.index("Check out the protected grader") < names.index(changed["name"])


@pytest.mark.parametrize("doc", ["README.md", "index.md"])
def test_workflow_badges_point_at_existing_workflows(doc):
    names = re.findall(r"actions/workflows/([\w.-]+\.yml)", (_ROOT / doc).read_text())
    assert names
    assert all((_ROOT / ".github/workflows" / name).is_file() for name in names), names


def _workflow() -> dict:
    return yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())


def test_shards_wait_only_on_the_durations_lookup() -> None:
    jobs = _workflow()["jobs"]
    assert "already-tested" not in jobs
    assert jobs["split"]["needs"] in (
        ["durations", "select", "reuse", "admission", "queue-order"],
        ["select", "reuse", "admission", "queue-order"],
        ["test-count", "select", "reuse", "admission", "queue-order"],
    )
    assert jobs["unit"]["needs"] == ["split", "select", "reuse", "admission", "lab-authority", "queue-order"]
    assert jobs["lint"]["needs"] == ["reuse", "admission", "lab-verdict", "graded-base"]


def test_full_suite_collection_starts_beside_selection_and_feeds_split():
    jobs = _workflow()["jobs"]
    collect = jobs["collect"]
    assert collect["needs"] == [*jobs["select"]["needs"][:-1], "graded-base", "queue-order"]
    assert "needs.select" not in collect["if"]
    assert collect["strategy"]["matrix"] == {"python-version": ["3.12"]}
    assert jobs["split"]["strategy"]["matrix"] == collect["strategy"]["matrix"]
    command = next(step["run"] for step in collect["steps"] if step.get("name") == "Collect the head's tests")
    assert "tests.duration_coverage import collected_tests" in command
    assert "collected_tests(Path.cwd())" in command
    upload = next(step for step in collect["steps"] if step.get("name") == "Upload the early collection")
    download = next(step for step in jobs["split"]["steps"] if step.get("name") == "Download the early collection")
    assert upload["with"]["if-no-files-found"] == "error"
    assert download["with"] == {
        "name": upload["with"]["name"],
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
    }
    assert "test-count" not in jobs["split"]["needs"]
    adopt = next(step for step in jobs["split"]["steps"] if step.get("name") == "Adopt latest dev durations")
    assert "--collection collected.json" in adopt["run"]
    assert "test-count" in jobs["gate-required"]["needs"]
    assert "split" in jobs["gate-required"]["needs"]
    assert "collect" in jobs["gate-required"]["needs"]


@pytest.mark.parametrize("result", ["success", "failure", "skipped", "cancelled"])
def test_split_rejects_a_failed_collection_before_reading_any_artifact(tmp_path, result):
    steps = _workflow()["jobs"]["split"]["steps"]
    guard = next(step for step in steps if step.get("name") == "Require successful early collection")
    download = next(step for step in steps if step.get("name") == "Download the early collection")
    assert guard["if"] == download["if"]
    assert guard["env"]["COLLECTION_JOB"] == "collect (${{ matrix.python-version }})"
    assert guard["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    mint = next(step for step in steps if step.get("id") == "app-token")
    assert steps.index(mint) < steps.index(guard)
    assert steps.index(guard) < steps.index(download)
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "gh").write_text(
        '#!/usr/bin/env bash\nprintf x >> "$CALLS"\n'
        'if [[ "$(wc -c < "$CALLS")" -lt 2 ]]; then echo "in_progress "; else echo "completed $RESULT"; fi\n'
    )
    (binary / "sleep").write_text("#!/usr/bin/env bash\n")
    for stub in binary.iterdir():
        stub.chmod(0o755)
    outcome = subprocess.run(
        ["bash", "-e", "-c", guard["run"]],
        env=dict(
            os.environ,
            PATH=f"{binary}:{os.environ['PATH']}",
            CALLS=str(tmp_path / "calls"),
            RESULT=result,
            GH_TOKEN="app",
            COLLECTION_JOB="collect (3.12)",
        ),
        capture_output=True,
        text=True,
    )
    assert (outcome.returncode == 0) == (result == "success")
    assert (tmp_path / "calls").read_text() == "xx"


@pytest.mark.feature("split-starts-on-the-early-collection-upload")
@pytest.mark.parametrize("status", ["in_progress", "completed"])
@pytest.mark.parametrize("upload", ["success", "failure", "skipped", None])
def test_split_starts_once_the_early_collection_upload_succeeds_while_the_collect_job_runs(
    tmp_path: Path, status: str, upload: str | None
) -> None:
    steps = _workflow()["jobs"]["split"]["steps"]
    guard = next(step for step in steps if step.get("name") == "Require successful early collection")
    named = guard["env"]["COLLECTION_STEP"]
    held = {"name": "Hold the base revision's test count", "conclusion": "success"}
    decoy = {"name": "select", "status": "completed", "conclusion": "success", "steps": [{**held, "name": named}]}
    first = (status, None) if status == "in_progress" else (status, "failure")
    for poll, (state, conclusion) in enumerate([first, ("completed", "failure")], start=1):
        count = {"name": "collect (3.12)", "status": state, "conclusion": conclusion}
        count["steps"] = [held, {"name": named, "conclusion": upload}]
        (tmp_path / f"{poll}.json").write_text(json.dumps({"jobs": [decoy, count]}))
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "gh").write_text(
        '#!/usr/bin/env bash\nprintf x >> "$CALLS"\nwhile [[ "$1" != --jq ]]; do shift; done\n'
        'jq -r "$2" "$PAGES/$(wc -c < "$CALLS").json"\n'
    )
    (binary / "sleep").write_text("#!/usr/bin/env bash\n")
    for stub in binary.iterdir():
        stub.chmod(0o755)
    outcome = subprocess.run(
        ["bash", "-e", "-c", guard["run"]],
        env=dict(
            os.environ,
            PATH=f"{binary}:{os.environ['PATH']}",
            CALLS=str(tmp_path / "calls"),
            PAGES=str(tmp_path),
            GH_TOKEN="app",
            COLLECTION_JOB="collect (3.12)",
            COLLECTION_STEP=named,
        ),
        capture_output=True,
        text=True,
    )
    early = status == "in_progress" and upload == "success"
    assert (outcome.returncode == 0) == early
    assert (tmp_path / "calls").read_text() == ("xx" if status == "in_progress" and not early else "x")


@pytest.mark.feature("split-starts-on-the-early-collection-upload")
def test_split_waits_on_the_collect_step_that_uploads_the_collection_it_downloads() -> None:
    jobs = _workflow()["jobs"]
    steps = jobs["split"]["steps"]
    guard = next(step for step in steps if step.get("name") == "Require successful early collection")
    download = next(step for step in steps if step.get("name") == "Download the early collection")
    upload = next(step for step in jobs["collect"]["steps"] if step.get("name") == guard["env"]["COLLECTION_STEP"])
    assert upload["uses"] == "./.github/actions/retry-upload"
    assert upload["with"]["name"] == download["with"]["name"]
    assert '\\"$COLLECTION_STEP\\"' in guard["run"]


def _await_steps():
    return yaml.safe_load((_ROOT / ".github/actions/await-download/action.yml").read_text())["runs"]["steps"]


def test_a_fork_split_waits_for_the_collection_instead_of_polling_without_a_token():
    jobs = _workflow()["jobs"]
    steps = jobs["split"]["steps"]
    guard = next(step for step in steps if step.get("name") == "Require successful early collection")
    download = next(step for step in steps if step.get("name") == "Download the early collection")
    fork = next(step for step in steps if step.get("name") == "Wait for the early collection on a fork")
    upload = next(step for step in jobs["collect"]["steps"] if step.get("name") == "Upload the early collection")
    mint = next(step for step in steps if step.get("id") == "app-token")
    same = " && (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository)"
    assert mint["if"] in (guard["if"], f"({guard['if']}) || needs.select.outputs.source != ''")
    assert guard["if"].endswith(same)
    assert fork["if"] == guard["if"].replace(
        same,
        " && github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name != github.repository",
    )
    assert fork["uses"] == "./.github/actions/await-download"
    assert fork["with"] == {"name": upload["with"]["name"]}
    assert (
        steps.index(download)
        < steps.index(fork)
        < steps.index(next(step for step in steps if step.get("name") == "Adopt latest dev durations"))
    )


def test_the_collection_wait_outlasts_the_count_job_timeout(tmp_path):
    attempts = [step for step in _await_steps() if step.get("uses")]
    waits = [step for step in _await_steps() if step.get("name", "").startswith("Wait ")]
    assert len(waits) == len(attempts) - 1
    assert all(step["uses"] == "actions/download-artifact@v8.0.2" for step in attempts)
    assert all(step["continue-on-error"] is True for step in attempts)
    assert all(step["with"] == {"name": "${{ inputs.name }}", "path": "${{ github.workspace }}"} for step in attempts)
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "sleep").write_text('#!/usr/bin/env bash\necho "$1" >> "$SLEPT"\n')
    (binary / "sleep").chmod(0o755)
    for wait in waits:
        subprocess.run(
            ["bash", "-e", "-c", wait["run"]],
            env=dict(os.environ, PATH=f"{binary}:{os.environ['PATH']}", SLEPT=str(tmp_path / "slept")),
            check=True,
        )
    slept = sum(int(line) for line in (tmp_path / "slept").read_text().split())
    jobs = _workflow()["jobs"]
    assert jobs["collect"]["timeout-minutes"] * 60 <= slept <= (jobs["split"]["timeout-minutes"] - 5) * 60


@pytest.mark.parametrize("ready", [0, 25, 400, None])
def test_the_collection_wait_downloads_once_the_artifact_lands_and_stays_red_when_it_never_does(tmp_path, ready):
    outcomes, clock, tried = {}, 0, []
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "sleep").write_text('#!/usr/bin/env bash\necho "$1" > "$SLEPT"\n')
    (binary / "sleep").chmod(0o755)
    env = dict(os.environ, PATH=f"{binary}:{os.environ['PATH']}", SLEPT=str(tmp_path / "slept"), ARTIFACT="x")
    final = None
    for step in _await_steps():
        match = re.fullmatch(r"steps\.(\w+)\.outcome == 'failure'", step.get("if", "steps.none.outcome == 'failure'"))
        assert match, step["if"]
        if "if" in step and outcomes.get(match.group(1)) != "failure":
            continue
        if step.get("uses"):
            tried.append(clock)
            outcomes[step["id"]] = "success" if ready is not None and clock >= ready else "failure"
            continue
        done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
        if step.get("name", "").startswith("Wait "):
            clock += int((tmp_path / "slept").read_text())
        else:
            final = done
    if ready is None:
        assert len(tried) == len([step for step in _await_steps() if step.get("uses")])
        assert final.returncode == 1
        assert "::error" in final.stdout
    else:
        assert final is None
        assert tried[-1] >= ready
        assert len(tried) == 1 or tried[-2] < ready


@pytest.mark.parametrize("floor", [0, 1], ids=["success", "failure"])
def test_the_count_floor_step_ends_with_the_exit_code_of_the_floor(tmp_path: Path, floor: int) -> None:
    base = tmp_path / "base" / "tests"
    base.mkdir(parents=True)
    (base / "count_floor.py").touch()
    commands = tmp_path / "commands"
    binary = tmp_path / "bin"
    binary.mkdir()
    python = binary / "python"
    python.write_text('#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" "$1" >> "$CALLS"\nexit "$FLOOR_EXIT"\n')
    python.chmod(0o755)
    step = next(
        step
        for step in _workflow()["jobs"]["test-count"]["steps"]
        if step.get("name") == "Hold the base revision's test count"
    )
    outcome = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=dict(
            os.environ,
            RUNNER_TEMP=str(tmp_path),
            GITHUB_WORKSPACE=str(tmp_path),
            PATH=f"{binary}:{os.environ['PATH']}",
            CALLS=str(commands),
            FLOOR_EXIT=str(floor),
        ),
        capture_output=True,
        text=True,
    )
    assert outcome.returncode == floor
    assert commands.read_text().splitlines() == ["-m"]


def test_promotion_shard_reports_use_the_pushed_grader_and_prs_keep_the_base():
    steps = _workflow()["jobs"]["shard-check"]["steps"]
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
    ref = checkout["with"]["ref"]
    assert "github.event_name == 'push' && github.sha" in ref
    assert "github.event_name == 'pull_request' && github.base_ref" in ref
    assert ref.index("github.event_name == 'push' && github.sha") < ref.index("github.event.before")


def test_shard_verification_starts_from_the_plan_and_prefetches_complete_reports():
    jobs = _workflow()["jobs"]
    job = jobs["shard-check"]
    needs = {"split", "select", "reuse", "admission", "unit", "unit-lost", "unit-rerun", "lab-verdict"}
    assert set(job["needs"]) == needs
    stream = next(step for step in job["steps"] if "python -m scripts.ci_gate_shards" in step.get("run", ""))
    assert stream["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    mint = next(step for step in job["steps"] if step.get("id") == "app-token")
    assert "if" not in mint
    assert mint["with"]["permission-actions"] == "read"
    assert (
        stream["env"]["QUEUE_PLAN"]
        == "${{ github.event_name == 'merge_group' && format('[{0}]', needs.split.outputs.queue_312) || '' }}"
    )
    assert f"seq 1 {len(jobs['unit']['strategy']['matrix']['shard'])}" in stream["run"]
    assert "jq -ce '[.[].shard]'" in stream["run"]
    check = next(
        step["run"]
        for step in job["steps"]
        if step.get("name") == "Check every collected test ran in exactly one shard"
    )
    assert (
        "tests.shard_check shard-reports/durations-*/durations.json --collected collected-data/collected.json" in check
    )
    assert "REUSED" in check
    assert job["timeout-minutes"] == "${{ github.event_name == 'merge_group' && 42 || 60 }}"
    assert job["permissions"] == {"contents": "read"}


def test_queue_verifier_and_shard_check_wait_for_the_units_instead_of_holding_a_runner() -> None:
    jobs = _workflow()["jobs"]
    assert jobs["queue-fail-fast"] == ci_gate_queue.watcher(jobs["gate-required"]["runs-on"], deferred=True, lab=True)
    condition = jobs["shard-check"]["if"]
    assert "(needs.unit-lost.result == 'success' || needs.unit-lost.result == 'skipped')" in condition
    assert "(needs.unit-rerun.result == 'success' || needs.unit-rerun.result == 'skipped')" in condition
    assert jobs["queue-fail-fast"]["if"].startswith("${{ !cancelled() ")


def test_queue_gate_is_the_early_verifier_and_the_standard_gate_summarizes_queue_runs() -> None:
    workflow = _workflow()
    jobs = workflow["jobs"]
    summary = jobs["gate-required"]
    assert summary["name"] == ci_gate_queue.SUMMARY_NAME
    assert jobs["queue-fail-fast"] == ci_gate_queue.watcher(summary["runs-on"], deferred=True, lab=True)
    normalized = ci_gate_queue.normalize({"test.yml": workflow})["test.yml"]["jobs"]
    assert normalized["gate-required"]["name"] == "Gate — Required"
    assert normalized["queue-fail-fast"]["name"] == "queue-fail-fast"
    labels = [job.get("name", key) for key, job in jobs.items()]
    assert sum("Gate — Required" in label for label in labels) == 2


def test_unit_shards_check_out_full_history_without_old_file_contents():
    steps = _workflow()["jobs"]["unit"]["steps"]
    checkouts = [s for s in steps if s.get("uses", "").startswith("actions/checkout")]
    assert checkouts
    for checkout in checkouts:
        assert {key: value for key, value in checkout["with"].items() if key != "ref"} == {
            "fetch-depth": 0,
            "filter": "blob:none",
        }
        assert checkout["with"].get("ref") in (None, "${{ github.sha }}")


@pytest.mark.feature("partial-clone-checkout-stall-bound")
def test_a_stalled_partial_clone_checkout_aborts_within_a_minute_and_retries_once_in_place() -> None:
    jobs = _workflow()["jobs"]
    checkouts = {
        name: [s for s in job.get("steps", []) if s.get("uses", "").startswith("actions/checkout")]
        for name, job in jobs.items()
    }
    partial = {name: found for name, found in checkouts.items() if any("filter" in s.get("with", {}) for s in found)}
    assert {"unit", "mutation-refine"} <= set(partial)
    for name, found in partial.items():
        assert len(found) == 2, name
        first, second = found
        steps = jobs[name]["steps"]
        assert steps.index(first) == 0 and steps.index(second) == 1
        for checkout in (first, second):
            assert checkout["uses"] == "actions/checkout@v4"
            assert checkout["env"] == {"GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "60"}
            assert checkout["with"] == first["with"]
        assert first["continue-on-error"] is True
        assert "if" not in first
        assert "continue-on-error" not in second
        assert second["if"] == f"steps.{first['id']}.outcome == 'failure'"


def test_unit_pins_an_exact_uv_version() -> None:
    _, uv = _unit_step_index(lambda s: s.get("uses", "").endswith("/.github/actions/setup-uv"))
    assert re.fullmatch(r"\d+\.\d+\.\d+", uv["with"]["version"])


def _collected_suite() -> tuple[list[str], str]:
    split = _ROOT / "collected.json"
    if split.exists():
        text = split.read_text()
        return json.loads(text), text
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "--collect-only", "-q", "-n", "0", "-o", "addopts="],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": ""},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return [line for line in result.stdout.splitlines() if line.startswith("tests/") and "::" in line], result.stdout


def _check_stored_durations(nodeids: list[str] | None = None):
    partial = nodeids is not None and not (_ROOT / "collected.json").exists()
    collected, output = (nodeids, "\n".join(nodeids)) if partial else _collected_suite()
    assert collected, output
    stored = json.loads((_ROOT / ".test_durations").read_text())
    # The queue split drops the tests its run reuses from the durations it hands the shards.
    reused = json.loads((_ROOT / "reused.json").read_text()) if (_ROOT / "reused.json").exists() else {}
    tests, files = set(reused.get("tests", ())), set(reused.get("files", ()))
    judged = [
        nodeid
        for nodeid in collected
        if nodeid.split("::", 1)[0] not in files and re.sub(r"@[^\[\]]*$", "", nodeid) not in tests
    ]
    missing = [nodeid for nodeid in judged if re.sub(r"@[^\[\]]*$", "", nodeid) not in stored]
    # A partial run holds every test its change adds, so its missing share is judged against the stored suite.
    suite = max(len(judged), len(stored)) if partial else len(judged)
    assert len(missing) * 10 <= suite, (
        f"{len(missing)} of {suite} tests have no stored duration; refresh them with: python -m tests.refresh_durations"
    )


def test_stored_durations_cover_the_collected_suite(request):
    _check_stored_durations(
        None if request.config.getoption("shard") else [item.nodeid for item in request.session.items]
    )


def test_unit_shards_read_the_suite_the_split_job_collected():
    jobs = _workflow()["jobs"]
    upload = next(step for step in jobs["split"]["steps"] if step.get("name") == "Upload collected tests")
    _, download = _unit_step_index(lambda s: s.get("name") == "Download the suite the split job collected")
    assert download["uses"] == "./.github/actions/retry-download"
    assert download["with"] == {
        "name": upload["with"]["name"],
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
    }
    assert "if" not in upload
    assert download["if"] == "needs.split.outputs.source == ''"


@pytest.mark.parametrize("missing", [0, 5, 10, 11, 100])
def test_stored_durations_allow_new_tests_concentrated_in_one_shard(tmp_path, monkeypatch, missing):
    nodeids = [f"tests/test_probe.py::test_{i}" for i in range(100)]
    (tmp_path / ".test_durations").write_text(json.dumps(dict.fromkeys(nodeids[: 100 - missing], 0.1)))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_probe.py").write_text("\n".join(f"def test_{i}(): pass" for i in range(100)))
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    monkeypatch.setenv("PYTEST_ADDOPTS", "--shard 1/4")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    if missing <= 10:
        _check_stored_durations()
    else:
        with pytest.raises(AssertionError, match=f"{missing} of 100 tests"):
            _check_stored_durations()


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("missing", [10, 11])
def test_stored_durations_read_the_split_jobs_collected_suite(tmp_path, monkeypatch, missing, selected):
    nodeids = [f"tests/test_probe.py::test_{i}" for i in range(100)]
    (tmp_path / ".test_durations").write_text(json.dumps(dict.fromkeys(nodeids[: 100 - missing], 0.1)))
    (tmp_path / "collected.json").write_text(json.dumps(nodeids))
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    selected_nodeids = nodeids[:1] if selected else None
    if missing <= 10:
        _check_stored_durations(selected_nodeids)
    else:
        with pytest.raises(AssertionError, match=f"{missing} of 100 tests"):
            _check_stored_durations(selected_nodeids)


@pytest.mark.parametrize(("reused", "unstored"), [(False, 0), (True, 0), (True, 8), (True, 9)])
def test_stored_durations_skip_the_tests_the_queue_reuses(tmp_path, monkeypatch, reused, unstored):
    kept = [f"tests/test_probe.py::test_{i}" for i in range(80)]
    by_test = [f"tests/test_probe.py::test_{i}" for i in range(80, 90)]
    by_file = [f"tests/test_cached.py::test_{i}" for i in range(10)]
    (tmp_path / ".test_durations").write_text(json.dumps(dict.fromkeys(kept[unstored:], 0.1)))
    (tmp_path / "collected.json").write_text(json.dumps(kept + by_test + by_file))
    if reused:
        (tmp_path / "reused.json").write_text(json.dumps({"tests": by_test, "files": ["tests/test_cached.py"]}))
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    if not reused:
        with pytest.raises(AssertionError, match="20 of 100 tests"):
            _check_stored_durations()
    elif unstored > 8:
        with pytest.raises(AssertionError, match=f"{unstored} of 80 tests"):
            _check_stored_durations()
    else:
        _check_stored_durations()


@pytest.mark.parametrize("missing", [0, 1, 2, 3, 10])
def test_stored_durations_judge_only_the_tests_a_selected_run_collected(tmp_path, monkeypatch, missing):
    ran = [f"tests/test_probe.py::test_{i}" for i in range(10)]
    (tmp_path / ".test_durations").write_text(json.dumps(dict.fromkeys(ran[missing:], 0.1)))
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("a selected run collected the suite"))
    if missing <= 1:
        _check_stored_durations(ran)
    else:
        with pytest.raises(AssertionError, match=f"{missing} of 10 tests"):
            _check_stored_durations(ran)


@pytest.mark.parametrize("stored", [99, 100])
def test_a_selected_run_judges_its_new_tests_against_the_stored_suite(tmp_path, monkeypatch, stored):
    new = [f"tests/test_new.py::test_{i}" for i in range(10)]
    (tmp_path / ".test_durations").write_text(json.dumps({f"tests/test_old.py::test_{i}": 0.1 for i in range(stored)}))
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    if stored >= 100:
        _check_stored_durations(new)
    else:
        with pytest.raises(AssertionError, match=f"10 of {stored} tests"):
            _check_stored_durations(new)


def test_a_selected_run_strips_the_xdist_group_suffix(tmp_path, monkeypatch):
    (tmp_path / ".test_durations").write_text(json.dumps({"tests/test_probe.py::test_0": 0.1}))
    monkeypatch.setattr(sys.modules[__name__], "_ROOT", tmp_path)
    _check_stored_durations(["tests/test_probe.py::test_0@ledger"])


def test_only_an_unsharded_session_hands_over_its_own_tests(monkeypatch):
    seen = []
    monkeypatch.setattr(sys.modules[__name__], "_check_stored_durations", seen.append)

    session = SimpleNamespace(items=[SimpleNamespace(nodeid="tests/test_probe.py::test_0")])

    def request(shard):
        return SimpleNamespace(config=SimpleNamespace(getoption=lambda name: shard), session=session)

    test_stored_durations_cover_the_collected_suite(request("1/4"))
    test_stored_durations_cover_the_collected_suite(request(None))
    assert seen == [None, ["tests/test_probe.py::test_0"]]


def test_dev_push_refreshes_stored_durations_unless_the_run_was_cancelled():
    job = _workflow()["jobs"]["refresh-durations"]
    assert job["needs"] == ["unit", "lint", "shard-check"]
    assert job["if"] == "${{ !cancelled() && github.event_name == 'push' }}"
    assert job["permissions"] == {"contents": "read"}
    steps = job["steps"]
    checkout = next(step for step in steps if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    restore = next(step for step in steps if step.get("name") == "Restore recent shard durations")
    download = next(step for step in steps if step.get("name") == "Download this run's shard durations")
    refresh = next(step for step in steps if step.get("name") == "Refresh measured durations")
    save = next(step for step in steps if step.get("name") == "Save recent shard durations")
    assert steps.index(restore) < steps.index(download) < steps.index(refresh) < steps.index(save)
    assert restore["uses"].startswith("actions/cache/restore@")
    assert restore["with"] == {
        "path": "~/durations-samples",
        "key": "durations-samples-${{ github.sha }}",
        "restore-keys": "durations-samples-",
    }
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"] == {"pattern": "durations-3.*", "path": "~/durations-samples/${{ github.run_id }}"}
    assert (
        refresh["run"]
        == 'python -m tests.refresh_durations --samples ~/durations-samples --ci-run "$GITHUB_RUN_ID" --ci 5\ntest -s .test_durations || { echo "::error::refresh durations: wrote no .test_durations"; exit 1; }\n'
    )
    assert "env" not in refresh
    assert save["uses"].startswith("actions/cache/save@")
    assert save["with"] == {"path": "~/durations-samples", "key": "durations-samples-${{ github.sha }}"}


def _sample(folder: Path, run: str, seconds: float) -> None:
    path = folder / run / "durations-3.12-1"
    path.mkdir(parents=True)
    (path / "durations.json").write_text(json.dumps({"t.py::a@g": seconds}))


def test_samples_refresh_keeps_the_newest_runs_and_never_calls_github(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    for run, seconds in [("8", 9.0), ("9", 9.0), ("10", 1.0), ("11", 2.0), ("12", 3.0)]:
        _sample(samples, run, seconds)

    def offline(*args):
        raise AssertionError("the samples refresh reached GitHub")

    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    monkeypatch.setattr(refresh_durations, "ci_run_ids", offline)
    monkeypatch.setattr(refresh_durations, "ci_download", offline)
    refresh_durations.main(["--samples", str(samples), "--ci-run", "12", "--ci", "3"])
    assert sorted(path.name for path in samples.iterdir()) == ["10", "11", "12"]
    assert json.loads((tmp_path / ".test_durations").read_text()) == {"t.py::a": 2.0}


def test_samples_refresh_keeps_a_rerun_older_than_the_newest_runs(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    for run, seconds in [("5", 4.0), ("10", 1.0), ("11", 2.0), ("12", 3.0)]:
        _sample(samples, run, seconds)
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    refresh_durations.main(["--samples", str(samples), "--ci-run", "5", "--ci", "3"])
    assert sorted(path.name for path in samples.iterdir()) == ["11", "12", "5"]
    assert json.loads((tmp_path / ".test_durations").read_text()) == {"t.py::a": 3.0}


def test_samples_under_the_run_limit_are_all_kept(tmp_path):
    samples = tmp_path / "samples"
    for run in ("3", "20", "100"):
        (samples / run).mkdir(parents=True)
    refresh_durations.keep_newest(samples, 5, "100")
    assert sorted(path.name for path in samples.iterdir()) == ["100", "20", "3"]


def test_a_foreign_folder_among_the_samples_never_fails_the_pruning(tmp_path):
    samples = tmp_path / "samples"
    for run in ("notes", "1", "2", "3"):
        (samples / run).mkdir(parents=True)
    refresh_durations.keep_newest(samples, 2, "3")
    assert sorted(path.name for path in samples.iterdir()) == ["2", "3", "notes"]


def test_samples_refresh_refuses_a_run_that_kept_no_durations(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    _sample(samples, "11", 1.0)
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    with pytest.raises(SystemExit, match="run 12 kept no durations"):
        refresh_durations.main(["--samples", str(samples), "--ci-run", "12", "--ci", "5"])


def test_refresh_durations_names_missing_shards_from_the_push_unit_matrix():
    workflow = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    matrix = workflow["jobs"]["unit"]["strategy"]["matrix"]
    assert matrix["python-version"] == list(refresh_durations.VERSIONS)
    assert matrix["shard"] == list(range(1, refresh_durations.SHARDS + 1))


def test_samples_refresh_keeps_earlier_durations_for_the_tests_of_a_failed_shard(tmp_path, monkeypatch):
    samples = tmp_path / "samples"
    for run, shard, durations in [
        ("11", 1, {"t.py::a@g": 1.0}),
        ("11", 2, {"t.py::b@g": 4.0, "t.py::gone@g": 5.0}),
        ("12", 1, {"t.py::a@g": 3.0}),
    ]:
        path = samples / run / f"durations-3.12-{shard}"
        path.mkdir(parents=True)
        (path / "durations.json").write_text(json.dumps(durations))
    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a", "t.py::b"])
    refresh_durations.main(["--samples", str(samples), "--ci-run", "12", "--ci", "5"])
    for name in (".test_durations", ".test_durations-3.12"):
        assert json.loads((tmp_path / name).read_text()) == {"t.py::a": 2.0, "t.py::b": 4.0}


def test_refreshed_durations_take_the_median_so_one_slow_run_does_not_move_a_test():
    runs = [{"a": 0.1, "b": 1.0}, {"a": 2.5, "b": 1.2}, {"a": 0.2, "b": 1.1}]
    assert median_durations(runs) == {"a": 0.2, "b": 1.1}


def test_unit_shards_store_the_durations_they_measure():
    command = _pytest_command()
    assert "--store-durations --durations-path durations.json" in command
    assert "no:pytest-split" not in command


def test_unit_shards_upload_their_durations_for_the_refresh() -> None:
    upload_index, upload = _unit_step_index(lambda s: s.get("name") == "Upload durations")
    run_index, _ = _unit_step_index(lambda s: s.get("name") == "Run tests")
    job = _workflow()["jobs"]["unit"]
    between = [
        step
        for step in job["steps"][run_index + 1 : upload_index]
        if not step["name"].endswith((", wait before attempt 2", ", attempt 2"))
    ]
    assert [step["name"] for step in between] == [
        "Cancel an obsolete queue run after the execution check",
        "Mint the token that restores queue unit artifacts",
        "Restore every queue leg",
        "Restore torn queue legs again",
        "Check the queue legs restored again",
        "Lay out every push leg from its queue leg",
        "Check and summarize every push leg's coverage",
        "Upload every push leg",
    ]
    torn = ("Restore torn queue legs again", "Check the queue legs restored again")
    conditions = {
        "Cancel an obsolete queue run after the execution check": (
            "failure() && github.event_name == 'merge_group' && steps.tests.outputs.current == 'false'"
        ),
        **dict.fromkeys(torn, _UNFINISHED_QUEUE_LEGS),
    }
    for step in between:
        assert step["if"] == conditions.get(step["name"], "needs.split.outputs.source != ''")
    assert upload["if"] == "${{ always() && hashFiles('durations.json', 'cpu.jsonl', 'leg-evidence/*') != '' }}"
    assert upload["uses"] == "./.github/actions/retry-upload" or upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["name"] == "durations-${{ matrix.python-version }}-${{ matrix.shard }}"
    assert upload["with"]["path"].split() == [
        "durations.json",
        "cpu.json",
        "cpu.jsonl",
        "leg-evidence/",
        "durations.sha256",
        "elapsed.json",
    ]


_UNFINISHED_QUEUE_LEGS = (
    "needs.split.outputs.source != ''"
    " && steps.restore-queue-legs.outputs.download-path == ''"
    " && steps.restore-queue-legs-attempt-2.outputs.download-path == ''"
)


@pytest.mark.parametrize(
    ("restored", "code", "said"),
    [("", 1, "::error::"), ("/home/runner/_work/agentihooks/agentihooks", 0, "::warning::")],
    ids=["unfinished-again", "restored-again"],
)
def test_a_queue_restore_that_stopped_before_it_finished_is_restored_again(restored: str, code: int, said: str) -> None:
    steps = _workflow()["jobs"]["unit"]["steps"]
    names = [step["name"] for step in steps]
    first = steps[names.index("Restore every queue leg")]
    retried = steps[names.index("Restore every queue leg, attempt 2")]
    again = steps[names.index("Restore torn queue legs again")]
    again_retried = steps[names.index("Restore torn queue legs again, attempt 2")]
    check = steps[names.index("Check the queue legs restored again")]
    assert (
        names.index(retried["name"])
        < names.index(again["name"])
        < names.index(again_retried["name"])
        < names.index(check["name"])
        < names.index("Lay out every push leg from its queue leg")
    )
    assert (first["id"], retried["id"]) == ("restore-queue-legs", "restore-queue-legs-attempt-2")
    assert first["if"] == "needs.split.outputs.source != ''"
    assert again["if"] == check["if"] == _UNFINISHED_QUEUE_LEGS
    assert again["continue-on-error"] is True
    assert again["with"] == again_retried["with"] == first["with"]
    assert (again["id"], again_retried["id"]) == ("restore-torn-queue-legs", "restore-torn-queue-legs-attempt-2")
    assert "continue-on-error" not in check
    assert check["env"] == {
        "RESTORED": "${{ steps.restore-torn-queue-legs.outputs.download-path }}"
        "${{ steps.restore-torn-queue-legs-attempt-2.outputs.download-path }}"
    }
    result = subprocess.run(
        ["bash", "-e", "-c", check["run"]],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "RESTORED": restored},
    )
    assert result.returncode == code
    assert result.stdout.startswith(said)
    assert "queue leg" in result.stdout


@pytest.mark.feature("dev-push-copies-reused-unit-results-in-one-job")
def test_the_copy_job_restores_every_queue_leg_in_one_download() -> None:
    steps = _workflow()["jobs"]["unit"]["steps"]
    restores = [step for step in steps if step.get("with", {}).get("run-id") == "${{ needs.split.outputs.source }}"]
    assert [step["name"] for step in restores] == [
        "Restore every queue leg",
        "Restore every queue leg, attempt 2",
        "Restore torn queue legs again",
        "Restore torn queue legs again, attempt 2",
    ]
    assert all(step["uses"] == "actions/download-artifact@v8.0.2" for step in restores)
    assert restores[0]["with"] == {
        "pattern": "{durations,flakes,coverage}-${{ matrix.python-version }}-*",
        "path": "${{ runner.temp }}/queue-legs",
        "run-id": "${{ needs.split.outputs.source }}",
        "github-token": "${{ steps.unit-token.outputs.token }}",
    }


def test_unit_shards_retry_coverage_upload_without_changing_the_artifact() -> None:
    _, upload = _unit_step_index(lambda s: s.get("name") == "Upload coverage")
    assert upload["uses"] == "./.github/actions/retry-upload"
    assert upload["if"] == "needs.split.outputs.source == '' && matrix.python-version == '3.12'"
    assert upload["with"] == {
        "name": "coverage-${{ matrix.python-version }}-${{ matrix.shard }}",
        "path": ".coverage\njs-coverage/\ndep-inputs/\nreused-coverage/\n",
        "include-hidden-files": True,
        "if-no-files-found": "error",
        "retention-days": 7,
    }


@pytest.mark.parametrize("status", [0, 3])
def test_unit_step_records_elapsed_time_and_preserves_pytest_status(tmp_path: Path, status: int) -> None:
    import json

    _, step = _unit_step_index(lambda item: item.get("name") == "Run tests")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "__init__.py").touch()
    (scripts / "ci_cpu_quota.py").write_text("print(1)\n")
    (tmp_path / "pytest.py").write_text(
        f"def main(args):\n    open('durations.json', 'w').write('{{}}')\n    return {status}\n"
    )
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "PYTEST_ADDOPTS": "", "GITHUB_EVENT_NAME": "pull_request"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == status, result.stdout + result.stderr
    assert (tmp_path / "durations.json").is_file()
    elapsed = json.loads((tmp_path / "elapsed.json").read_text())
    assert isinstance(elapsed["seconds"], (int, float))
    assert elapsed["seconds"] >= 0


def test_unit_shards_upload_elapsed_time_after_failed_pytest() -> None:
    _, upload = _unit_step_index(lambda step: step.get("name") == "Upload durations")
    assert upload["if"] == "${{ always() && hashFiles('durations.json', 'cpu.jsonl', 'leg-evidence/*') != '' }}"
    assert upload["with"]["after-cancel"] == "true"
    assert "elapsed.json" in upload["with"]["path"].split()


@pytest.mark.parametrize("status", [0, 3])
def test_selected_legs_record_elapsed_time_and_their_job_and_preserve_pytest_status(tmp_path, status):
    steps = _workflow()["jobs"]["unit-selected"]["steps"]
    step = next(item for item in steps if item.get("name") == "Run the selected tests")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "__init__.py").touch()
    (scripts / "ci_cpu_quota.py").write_text("print(1)\n")
    (tmp_path / "pytest.py").write_text(
        f"def main(args):\n    open('durations.json', 'w').write('{{}}')\n    return {status}\n"
    )
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "PYTEST_ADDOPTS": "", "FILES": "tests/test_a.py", "GITHUB_JOB": "unit-selected"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == status, result.stdout + result.stderr
    elapsed = json.loads((tmp_path / "elapsed.json").read_text())
    assert elapsed["job"] == "unit-selected"
    assert elapsed["seconds"] >= 0


def test_selected_legs_upload_elapsed_time_beside_their_durations() -> None:
    steps = _workflow()["jobs"]["unit-selected"]["steps"]
    upload = next(step for step in steps if step.get("name") == "Upload selected test records")
    assert {"durations.json", "elapsed.json"} <= set(upload["with"]["path"].split())


def _selected_step(name: str) -> dict:
    return next(step for step in _workflow()["jobs"]["unit-selected"]["steps"] if step.get("name") == name)


def test_selected_legs_size_workers_by_the_container_cpu_quota():
    run = _selected_step("Run the selected tests")["run"]
    assert "workers=$(python -m scripts.ci_cpu_quota)" in run
    assert '-n "$workers"' in run
    assert "-n auto" not in run


def test_selected_legs_check_out_only_the_graded_commit_and_fetch_dev_on_every_leg() -> None:
    steps = _workflow()["jobs"]["unit-selected"]["steps"]
    checkouts = [step for step in steps if step.get("uses", "").startswith("actions/checkout")]
    assert [checkout["with"] for checkout in checkouts] == [{"ref": "${{ github.sha }}", "fetch-depth": 1}]
    fetch = _selected_step("Fetch the protected grader's dev head")
    assert "if" not in fetch
    names = [step.get("name") for step in steps]
    assert (
        names.index("Wait for the early collection")
        < names.index(fetch["name"])
        < names.index("Adopt the reused tests from the protected grader")
        < names.index("Run the selected tests")
    )


def test_the_grader_fetch_gives_a_shallow_leg_the_dev_head(tmp_path):
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always"]
    upstream = tmp_path / "upstream"
    subprocess.run([*git, "init", "-q", "-b", "dev", str(upstream)], check=True)
    for message in ("one", "two"):
        subprocess.run([*git, "-C", str(upstream), "commit", "-q", "--allow-empty", "-m", message], check=True)
    subprocess.run([*git, "-C", str(upstream), "branch", "head"], check=True)
    leg = tmp_path / "leg"
    url = upstream.as_uri()
    subprocess.run(
        [*git, "clone", "-q", "--depth=1", "--no-tags", "-b", "head", "--single-branch", url, str(leg)], check=True
    )
    run = _selected_step("Fetch the protected grader's dev head")["run"]
    subprocess.run(["bash", "-e", "-c", run], cwd=leg, check=True, capture_output=True)
    rev = ["git", "-C", str(leg), "rev-parse"]
    dev = subprocess.run([*rev, "origin/dev"], check=True, capture_output=True, text=True).stdout
    assert (
        dev
        == subprocess.run(
            ["git", "-C", str(upstream), "rev-parse", "dev"], check=True, capture_output=True, text=True
        ).stdout
    )
    assert (
        subprocess.run([*rev, "--is-shallow-repository"], check=True, capture_output=True, text=True).stdout == "true\n"
    )


def test_selected_legs_download_the_nats_server_while_setup_runs_and_fall_back_to_the_action():
    names = [step.get("name") for step in _workflow()["jobs"]["unit-selected"]["steps"]]
    start = _selected_step("Start the pinned nats server download")
    use = _selected_step("Use the pinned nats server download")
    fallback = _selected_step("Install the pinned nats server for the bus backend tests")
    assert names.index(start["name"]) == 1
    assert names.index("Adopt latest dev durations") < names.index(use["name"]) < names.index(fallback["name"])
    assert names.index(fallback["name"]) < names.index("Run the selected tests")
    assert start["continue-on-error"] is True and use["continue-on-error"] is True
    assert use["if"] == f"steps.{start['id']}.outcome == 'success'"
    assert fallback["if"] == f"steps.{use['id']}.outcome != 'success'"
    assert fallback["uses"] == "./.github/actions/nats-server"
    assert fallback["timeout-minutes"] == 3
    assert use["timeout-minutes"] == 3


def _run_background_nats(tmp_path: Path, curl_works: bool) -> subprocess.CompletedProcess:
    name = "nats-server-v0-linux-amd64"
    binary = tmp_path / "src" / name / "nats-server"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\necho nats-server: v0\n")
    binary.chmod(0o755)
    good = tmp_path / "good.tar.gz"
    with tarfile.open(good, "w:gz") as tar:
        tar.add(binary.parent, arcname=name)
    action = (_ROOT / ".github/actions/nats-server/action.yml").read_text()
    action = re.sub(r"NATS_SERVER_RELEASE: v[0-9.]+", "NATS_SERVER_RELEASE: v0", action)
    action = re.sub(
        r"NATS_SERVER_SHA256_AMD64: [0-9a-f]{64}",
        f"NATS_SERVER_SHA256_AMD64: {hashlib.sha256(good.read_bytes()).hexdigest()}",
        action,
    )
    workspace = tmp_path / "workspace"
    (workspace / ".github/actions/nats-server").mkdir(parents=True)
    (workspace / ".github/actions/nats-server/action.yml").write_text(action)
    stub = tmp_path / "bin" / "curl"
    stub.parent.mkdir()
    copy = 'while [[ $# -gt 0 ]]; do [[ "$1" == -o ]] && cp "$GOOD" "$2"; shift; done\n' if curl_works else "exit 22\n"
    stub.write_text(f'#!/usr/bin/env bash\necho "$@" >> "$CURL_LOG"\n{copy}')
    stub.chmod(0o755)
    runner = tmp_path / "runner"
    runner.mkdir()
    env = {
        **os.environ,
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "CURL_LOG": str(tmp_path / "curl.log"),
        "GOOD": str(good),
        "RUNNER_TEMP": str(runner),
        "GITHUB_PATH": str(tmp_path / "path"),
        "GITHUB_ENV": str(tmp_path / "env"),
    }
    for step in ("Start the pinned nats server download", "Use the pinned nats server download"):
        result = subprocess.run(
            ["bash", "-e", "-c", _selected_step(step)["run"]], cwd=workspace, env=env, capture_output=True, text=True
        )
        if result.returncode:
            return result
    return result


def test_the_background_nats_download_puts_the_verified_pinned_server_on_the_path(tmp_path):
    result = _run_background_nats(tmp_path, curl_works=True)
    assert result.returncode == 0, result.stdout + result.stderr
    server = tmp_path / "runner/nats-bg/nats-server"
    assert (
        subprocess.run([str(server), "--version"], check=True, capture_output=True, text=True).stdout
        == "nats-server: v0\n"
    )
    assert (tmp_path / "path").read_text() == f"{server.parent}\n"
    assert (tmp_path / "env").read_text() == "NATS_SERVER_REQUIRED=1\n"
    assert "releases/download/v0/nats-server-v0-linux-amd64.tar.gz" in (tmp_path / "curl.log").read_text()


def test_a_failed_background_nats_download_leaves_the_install_to_the_action(tmp_path):
    result = _run_background_nats(tmp_path, curl_works=False)
    assert result.returncode != 0
    assert not (tmp_path / "path").exists()
    assert not (tmp_path / "env").exists()


def test_the_nats_wait_stops_at_once_when_the_background_download_died_without_a_status(tmp_path):
    dead = subprocess.Popen(["true"])
    dead.wait()
    (tmp_path / "nats-bg.pid").write_text(f"{dead.pid}\n")
    (tmp_path / "nats-bg.log").write_text("")
    env = {
        **os.environ,
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_PATH": str(tmp_path / "path"),
        "GITHUB_ENV": str(tmp_path / "env"),
    }
    run = _selected_step("Use the pinned nats server download")["run"]
    result = subprocess.run(["bash", "-e", "-c", run], env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert not (tmp_path / "path").exists()


def test_every_shard_records_the_hash_of_the_durations_it_splits_on() -> None:
    jobs = _workflow()["jobs"]
    adopt = next(s for s in jobs["split"]["steps"] if s.get("name") == "Adopt latest dev durations")
    upload = next(s for s in jobs["split"]["steps"] if s.get("name") == "Upload the chosen durations")
    assert " --hash durations.sha256 " in adopt["run"]
    assert upload["with"]["path"].split() == [".test_durations", "durations.sha256", "queue-plan.txt"]
    assert upload["with"]["include-hidden-files"] is True
    _, download = _unit_step_index(lambda s: s.get("name") == "Download the durations this run splits on")
    assert download["with"] == {
        "name": upload["with"]["name"],
        "verify": '[[ "$(sha256sum .test_durations | cut -d \' \' -f 1)" == "$(< durations.sha256)" ]]',
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
    }
    _, store = _unit_step_index(lambda s: s.get("name") == "Upload durations")
    assert "durations.sha256" in store["with"]["path"].split()


def test_ci_samples_are_one_per_shard_file_without_the_xdist_group_suffix(tmp_path):
    shards = {
        "durations-3.12-1": {"t.py::a@group": 1.0},
        "durations-3.12-2": {"t.py::a@group": 3.0, "t.py::b[x@y]": 2.0},
    }
    for name, durations in shards.items():
        (tmp_path / "7" / name).mkdir(parents=True)
        (tmp_path / "7" / name / "durations.json").write_text(json.dumps(durations))
    assert ci_samples(tmp_path) == [{"t.py::a": 1.0}, {"t.py::a": 3.0, "t.py::b[x@y]": 2.0}]


def test_ci_refresh_reads_the_newest_distinct_runs_that_kept_durations():
    calls = []

    def gh(args):
        calls.append(args)
        return "9\n9\n5\n3\n"

    assert ci_run_ids(2, gh) == ["9", "5"]
    assert "actions/artifacts?name=durations-3.12-1" in calls[0][1]


def test_ci_refresh_lists_same_repository_runs_newest_first():
    def artifact(run, created, head_repository=1, expired=False):
        return {
            "expired": expired,
            "created_at": created,
            "workflow_run": {"id": run, "repository_id": 1, "head_repository_id": head_repository},
        }

    listing = {
        "artifacts": [
            artifact(3, "2026-10-08T01:00:00Z"),
            artifact(9, "2026-10-08T09:00:00Z"),
            artifact(7, "2026-10-08T08:00:00Z", head_repository=2),
            artifact(8, "2026-10-08T08:30:00Z", expired=True),
            artifact(5, "2026-10-08T05:00:00Z"),
        ]
    }

    def gh(args):
        jq = args[args.index("--jq") + 1]
        return subprocess.run(
            ["jq", "-r", jq], input=json.dumps(listing), capture_output=True, text=True, check=True
        ).stdout

    assert ci_run_ids(5, gh) == ["9", "5", "3"]


def test_ci_refresh_stores_the_median_of_the_downloaded_shard_files(tmp_path, monkeypatch):
    def download(run_ids, folder):
        for run, seconds in zip(run_ids, (1.0, 5.0, 2.0)):
            path = folder / run / "durations-3.12-1"
            path.mkdir(parents=True)
            (path / "durations.json").write_text(json.dumps({"t.py::a@g": seconds}))

    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    monkeypatch.setattr(refresh_durations, "ci_run_ids", lambda limit: ["1", "2", "3"][:limit])
    monkeypatch.setattr(refresh_durations, "ci_download", download)
    refresh_durations.main(["--ci", "3"])
    assert json.loads((tmp_path / ".test_durations").read_text()) == {"t.py::a": 2.0}


def test_ci_refresh_can_use_the_exact_run_that_passed_the_dev_tree(tmp_path, monkeypatch):
    def download(run_ids, folder):
        assert run_ids == ["42"]
        path = folder / "42" / "durations-3.12-1"
        path.mkdir(parents=True)
        (path / "durations.json").write_text(json.dumps({"t.py::a": 3.0}))

    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    monkeypatch.setattr(refresh_durations, "ci_download", download)
    refresh_durations.main(["--ci-run", "42"])
    assert json.loads((tmp_path / ".test_durations").read_text()) == {"t.py::a": 3.0}
    assert json.loads((tmp_path / ".test_durations-3.12").read_text()) == {"t.py::a": 3.0}


def test_ci_refresh_takes_the_median_over_recent_runs_for_the_tests_of_the_passed_run(tmp_path, monkeypatch):
    measured = {
        "42": {"t.py::a": 9.0, "t.py::new": 4.0},
        "41": {"t.py::a": 1.0, "t.py::gone": 7.0},
        "40": {"t.py::a": 2.0, "t.py::gone": 7.0},
    }

    def download(run_ids, folder):
        assert run_ids == ["42", "41", "40"]
        for run in run_ids:
            path = folder / run / "durations-3.12-1"
            path.mkdir(parents=True)
            (path / "durations.json").write_text(json.dumps(measured[run]))

    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    monkeypatch.setattr(refresh_durations, "ci_run_ids", lambda limit: ["42", "41", "40", "39"][:limit])
    monkeypatch.setattr(refresh_durations, "ci_download", download)
    refresh_durations.main(["--ci-run", "42", "--ci", "3"])
    assert json.loads((tmp_path / ".test_durations-3.12").read_text()) == {"t.py::a": 2.0, "t.py::new": 4.0}
    assert json.loads((tmp_path / ".test_durations").read_text()) == {"t.py::a": 2.0, "t.py::new": 4.0}


def test_ci_refresh_counts_the_passed_run_within_its_run_limit(tmp_path, monkeypatch):
    downloads = []

    def download(run_ids, folder):
        downloads.extend(run_ids)
        for run in run_ids:
            (folder / run / "durations-3.12-1").mkdir(parents=True)
            (folder / run / "durations-3.12-1" / "durations.json").write_text(json.dumps({"t.py::a": 1.0}))

    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    monkeypatch.setattr(refresh_durations, "ci_run_ids", lambda limit: ["42", "41", "40"][:limit])
    monkeypatch.setattr(refresh_durations, "ci_download", download)
    refresh_durations.main(["--ci-run", "39", "--ci", "3"])
    assert downloads == ["39", "42", "41"]


def test_ci_refresh_refuses_a_passed_run_that_kept_no_durations(tmp_path, monkeypatch):
    def download(run_ids, folder):
        (folder / "41" / "durations-3.12-1").mkdir(parents=True)
        (folder / "41" / "durations-3.12-1" / "durations.json").write_text(json.dumps({"t.py::a": 1.0}))

    monkeypatch.setattr(refresh_durations, "_ROOT", tmp_path)
    monkeypatch.setattr(refresh_durations, "collected_tests", lambda root: ["t.py::a"])
    monkeypatch.setattr(refresh_durations, "ci_run_ids", lambda limit: ["41"][:limit])
    monkeypatch.setattr(refresh_durations, "ci_download", download)
    with pytest.raises(SystemExit, match="run 42 kept no durations"):
        refresh_durations.main(["--ci-run", "42", "--ci", "2"])
    assert not (tmp_path / ".test_durations").exists()


def test_credential_parameters_have_readable_timing_identifiers():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/handoff/test_check.py",
            "--collect-only",
            "-q",
            "-n",
            "0",
            "-o",
            "addopts=",
        ],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": ""},
    )
    identifiers = [line for line in result.stdout.splitlines() if "::test_a_credential_value_is_refused[" in line]
    assert identifiers == [
        "tests/handoff/test_check.py::test_a_credential_value_is_refused[github]",
        "tests/handoff/test_check.py::test_a_credential_value_is_refused[aws]",
    ]


def test_tests_mutation_refines_shards_and_merges_split_units() -> None:
    jobs = _mutation_workflow()["jobs"]
    refine, shard, merged = jobs["mutation-refine"], jobs["mutation-shard"], jobs["mutation"]
    assert refine["needs"] == ["mutation-plan", "mutation-stats", "admission", "graded-base"]
    assert "needs.mutation-plan.outputs.stats_parts != '[0]'" in refine["if"]
    assert "needs.mutation-plan.outputs.forwarded != 'true'" in refine["if"]
    assert refine["outputs"]["shards"] == "${{ steps.refine.outputs.shards }}"
    steps = {step.get("name"): step for step in refine["steps"]}
    run = steps["Refine mutation shards from measured statistics"]
    assert run["run"] == 'python -m scripts.ci_mutation.measured --bases "$BASES" --stats .mutation-stats'
    assert run["env"]["MUTATION_SHARD_CPU_QUOTA"] == "3"
    upload = steps["Upload the measured mutation plan"]
    assert upload["with"]["name"] == "mutation-measured-plan"
    assert upload["with"]["path"] == ".mutation-stats/plan.json"
    assert shard["strategy"]["matrix"]["shard"] == (
        "${{ fromJSON(needs.mutation-replan.outputs.shards || needs.mutation-refine.outputs.shards"
        " || needs.mutation-plan.outputs.shards) }}"
    )
    assert "needs.mutation-refine.result == 'success'" in shard["if"]
    names = [step.get("name") for step in shard["steps"]]
    plan = shard["steps"][names.index("Download the measured mutation plan")]
    assert plan["with"]["name"] == "mutation-measured-plan"
    assert plan["with"]["path"] == ".mutation-stats"
    assert names.index("Download the measured mutation plan") < names.index("Mutate changed Python files")
    assert merged["needs"] == [
        "mutation-plan",
        "mutation-stats",
        "mutation-refine",
        "mutation-probe",
        "mutation-replan",
        "mutation-shard",
        "admission",
        "lab-verdict",
        "graded-base",
    ]
    assert "strategy" not in merged
    steps = {step.get("name"): step for step in merged["steps"]}
    assert steps["Download every mutation shard report"]["with"]["pattern"] == "mutation-report-*"
    assert "--prefix mutation-report- --shards" in steps["Merge the shard reports"]["run"]
    assert steps["Merge the shard reports"]["env"]["SHARDS"] == (
        "${{ needs.mutation-replan.outputs.shards || needs.mutation-refine.outputs.shards"
        " || needs.mutation-plan.outputs.shards }}"
    )
    finish = steps["Fail when a shard did not finish"]
    assert "needs.mutation-shard.result != 'success'" in finish["if"]
    assert "exit 1" in finish["run"]


def test_tests_mutation_carries_kill_memory_to_the_next_plan() -> None:
    jobs = _mutation_workflow()["jobs"]
    restore = "Restore the tests that killed this branch's earlier mutants"
    key = "mutation-killers-v1-${{ runner.os }}-${{ github.ref_name }}-${{ github.run_id }}-${{ github.run_attempt }}"
    prefix = "mutation-killers-v1-${{ runner.os }}-${{ github.ref_name }}-"
    for name, before in (
        ("mutation-stats", "Mutate the only shard in the statistics job"),
        ("mutation-refine", "Refine mutation shards from measured statistics"),
        ("mutation-shard", "Mutate changed Python files"),
        ("mutation", "Merge the shard reports"),
    ):
        names = [step.get("name") for step in jobs[name]["steps"]]
        step = jobs[name]["steps"][names.index(restore)]
        assert step["uses"] == "actions/cache/restore@v4"
        assert step["with"] == {"path": ".mutation-stats/killers", "key": key, "restore-keys": prefix}
        assert step["env"] == {"SEGMENT_DOWNLOAD_TIMEOUT_MINS": "1"}
        assert names.index(restore) < names.index(before)
    shard = {step.get("name"): step for step in jobs["mutation-shard"]["steps"]}
    forwarded = "needs.mutation-plan.outputs.forwarded != 'true'"
    assert shard[restore]["if"] == forwarded
    assert "if" not in {step.get("name"): step for step in jobs["mutation-refine"]["steps"]}[restore]
    collect = shard["Collect the tests that killed mutants"]
    assert collect["if"] == f"always() && {forwarded}"
    assert "find .mutation-gate -path '*/killers/*' -type f -exec cp {} .mutation-killers/ \\;" in collect["run"]
    source = (_ROOT / ".github/workflows/test.yml").read_text()
    assert "killers" in source and "cp -t" not in source
    upload = shard["Upload the tests that killed mutants"]
    assert upload["if"] == f"always() && {forwarded}"
    assert upload["with"]["name"] == "mutation-killers-${{ matrix.shard }}"
    assert upload["with"]["path"] == ".mutation-killers/"
    merged = [step.get("name") for step in jobs["mutation"]["steps"]]
    steps = {step.get("name"): step for step in jobs["mutation"]["steps"]}
    assert steps[restore]["if"] == forwarded
    download = steps["Download the tests that killed mutants"]
    assert download["if"] == forwarded
    assert download["continue-on-error"] is True
    retry = steps["Download the tests that killed mutants, attempt 2"]
    assert retry["if"] == "steps.download-the-tests-that-killed-mutants.outcome == 'failure'"
    assert retry["with"] == download["with"]
    assert download["with"] == {
        "pattern": "mutation-killers-*",
        "path": ".mutation-stats/killers",
        "merge-multiple": True,
    }
    keep = steps["Keep the tests that killed mutants for this branch's next plan"]
    assert keep["uses"] == "actions/cache/save@v4"
    assert keep["with"] == {"path": ".mutation-stats/killers", "key": key}
    assert keep["if"] == "${{ !cancelled() && " + forwarded + " && hashFiles('.mutation-stats/killers/*') != '' }}"
    assert merged.index(download["name"]) < merged.index(keep["name"]) < merged.index("Merge the shard reports")


def test_the_pull_request_tests_run_is_the_only_mutation_source() -> None:
    workflows = sorted((_ROOT / ".github/workflows").glob("*.yml"))
    assert not (_ROOT / ".github/workflows/mutation-preflight.yml").exists()
    named = [path.name for path in workflows if re.search("mutation.preflight", path.read_text(), re.IGNORECASE)]
    assert named == []
    for path in workflows:
        events = yaml.safe_load(path.read_text()).get(True) or {}
        if isinstance(events, (str, list)):
            events = dict.fromkeys([events] if isinstance(events, str) else events)
        push = events.get("push") if "push" in events else {"branches": []}
        branches = push.get("branches", ["*"]) if isinstance(push, dict) else ["*"]
        if "scripts.ci_mutation" in path.read_text():
            assert all(branch == "dev" or branch.startswith("diffcheck/") for branch in branches), path.name
    refine = {step.get("name"): step for step in _mutation_workflow()["jobs"]["mutation-refine"]["steps"]}
    assert not [name for name in refine if "preflight" in str(name)]
    assert "Waiting for an earlier preflight" not in (_ROOT / ".github/workflows/test.yml").read_text()
    assert not (_ROOT / "scripts/ci_mutation/reuse.py").exists()


def test_mutation_job_runs_independently_and_keeps_its_evidence():
    spec = _mutation_workflow()
    job = spec["jobs"]["mutation-shard"]
    assert job["needs"] == [
        "mutation-plan",
        "mutation-stats",
        "mutation-refine",
        "mutation-probe",
        "mutation-replan",
        "admission",
        "graded-base",
    ]
    assert job["timeout-minutes"] == 26
    steps = job["steps"]
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    run = next(step for step in steps if step.get("name") == "Mutate changed Python files")
    assert run["env"]["BASES"] == "${{ needs.mutation-plan.outputs.bases }}"
    assert (
        run["run"]
        == 'python -m scripts.ci_mutation --bases "$BASES" --budget 1080 --shard "$SHARD" --shards "$SHARDS"'
        + " --stats .mutation-stats"
    )
    artifact = next(step for step in steps if step.get("name") == "Upload complete mutation evidence")
    assert artifact["if"] == "always() && needs.mutation-plan.outputs.forwarded != 'true'"
    assert artifact["with"]["include-hidden-files"] is True
    assert artifact["with"]["name"] == "mutation-report-${{ matrix.shard }}"
    assert artifact["with"]["path"] == (
        "${{ job.status == 'success' && '.mutation-gate/report.json' || '.mutation-gate/' }}"
    )


GRADER_FALLBACK = (
    '[[ -d "$grader" ]] || { echo "::error::The protected mutation grader is not checked out."; exit 1; }\n'
    '[[ -f "$grader/scripts/ci_mutation/regrade.py" ]] || grader="$GITHUB_WORKSPACE"'
)


def test_the_protected_grader_holds_the_planned_mutation_bases() -> None:
    steps = _mutation_workflow()["jobs"]["mutation-plan"]["steps"]
    names = [step.get("name") for step in steps]
    dispatch = steps[names.index("Check out the protected mutation grader")]
    held = steps[names.index("Hold the planned mutation bases to the protected grader")]
    assert dispatch["if"] == "github.event_name == 'workflow_dispatch' || github.event_name == 'push'"
    assert dispatch["env"] == {
        "GRADER": "${{ github.event_name == 'push' && needs.graded-base.outputs.base || (inputs.base == 'origin/dev' && 'dev' || inputs.base) }}"
    }
    assert "if" not in held
    assert held["env"] == {
        "BASE": "${{ github.event_name == 'push' && needs.graded-base.outputs.base || inputs.base || 'origin/dev' }}",
        "BASES": "${{ steps.plan.outputs.bases }}",
        "GH_TOKEN": "${{ steps.app-token.outputs.token }}",
    }
    assert held["run"] == (
        f'grader="$RUNNER_TEMP/grader"\n{GRADER_FALLBACK}\n'
        'PYTHONPATH="$grader" python -P -m scripts.ci_mutation.regrade bases . "$BASE" "$BASES"\n'
    )
    order = [
        "Check out the protected grader",
        "Size mutation shards from stored timings",
        dispatch["name"],
        held["name"],
    ]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    assert names.index(held["name"]) < names.index("Grade the empty change set")


@pytest.mark.parametrize(
    ("job", "mutate", "upload", "guard"),
    [
        (
            "mutation-shard",
            "Mutate changed Python files",
            "Upload complete mutation evidence",
            "needs.mutation-plan.outputs.forwarded != 'true'",
        ),
        (
            "mutation-stats",
            "Mutate the only shard in the statistics job",
            "Upload complete inline mutation evidence",
            "needs.mutation-plan.outputs.shards == '[0]' && needs.mutation-plan.outputs.stats_parts == '[0]'"
            " && needs.mutation-plan.outputs.forwarded != 'true'",
        ),
    ],
)
def test_mutation_shards_grade_their_rows_with_the_protected_grader(
    job: str, mutate: str, upload: str, guard: str
) -> None:
    steps = _mutation_workflow()["jobs"][job]["steps"]
    names = [step.get("name") for step in steps]
    checkout = steps[names.index("Check out the protected mutation grader")]
    grade = steps[names.index("Grade the shard report from the protected grader")]
    assert checkout["env"] == {
        "GRADER": "${{ github.event.pull_request.base.sha || github.event_name == 'push' && needs.graded-base.outputs.base || (inputs.base == 'origin/dev' && 'dev' || inputs.base) }}"
    }
    assert checkout["run"] == (
        'git fetch --no-tags origin "$GRADER"\ngit worktree add --detach "$RUNNER_TEMP/grader" FETCH_HEAD\n'
    )
    assert checkout["if"] == guard
    assert grade["if"] == steps[names.index(upload)]["if"]
    assert grade["env"] == {"BASES": "${{ needs.mutation-plan.outputs.bases }}"}
    assert grade["run"] == (
        'grader="$RUNNER_TEMP/grader"\n'
        f"{GRADER_FALLBACK}\n"
        'PYTHONPATH="$grader" python -P -m scripts.ci_mutation.regrade report .mutation-gate/report.json . "$BASES"\n'
    )
    assert names.index(checkout["name"]) < names.index(mutate) < names.index(grade["name"]) < names.index(upload)


def test_mutation_shards_come_from_a_plan_sized_on_stored_timings():
    jobs = _mutation_workflow()["jobs"]
    plan, mutation = jobs["mutation-plan"], jobs["mutation-shard"]
    assert plan["needs"] == ["admission", "graded-base"]
    assert (plan["if"], mutation["if"]) in (
        (
            "${{ (github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' }}",
            "${{ (github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' }}",
        ),
        (
            "${{ !cancelled() && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && ((github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' || (github.event_name == 'push' && needs.graded-base.outputs.graded_start != 'true')) }}",
            "${{ !cancelled() && needs.mutation-plan.result == 'success' && (needs.mutation-plan.outputs.shards != '[0]' || needs.mutation-plan.outputs.stats_parts != '[0]') && (needs.mutation-stats.result == 'success' || needs.mutation-plan.outputs.collected == 'true') && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && ((github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' || (github.event_name == 'push' && needs.graded-base.outputs.graded_start != 'true')) && (needs.mutation-refine.result == 'success' || needs.mutation-refine.result == 'skipped' && (needs.mutation-plan.outputs.stats_parts == '[0]' || needs.mutation-plan.outputs.collected == 'true')) && (needs.mutation-replan.result == 'success' || needs.mutation-probe.result == 'skipped') }}",
        ),
    )
    step = next(step for step in plan["steps"] if step.get("id") == "plan")
    assert "if" not in step
    assert step["run"] == (
        'python -I "$RUNNER_TEMP/workflow/.github/scripts/peak_memory.py" mutation-plan -- '
        "python -m scripts.ci_mutation." + 'plan --base "$BASE" --repository "$GITHUB_REPOSITORY"'
    )
    assert step["env"] == {
        "BASE": "${{ github.event_name == 'push' && needs.graded-base.outputs.base || inputs.base || 'origin/dev' }}",
        "GH_TOKEN": "${{ steps.app-token.outputs.token }}",
        "MUTATION_SHARD_CPU_QUOTA": "3",
        "PYTHONUNBUFFERED": "1",
    }
    names = [item.get("id") for item in plan["steps"]]
    mint = plan["steps"][names.index("app-token")]
    assert names.index("app-token") < names.index("plan")
    assert "if" not in mint
    assert mint["uses"] == "actions/create-github-app-token@v3.2.0"
    assert mint["with"] == {
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
        "repositories": "${{ github.event.repository.name }}",
        "permission-actions": "read",
    }
    assert "permissions" not in plan
    assert plan["outputs"]["bases"] == "${{ steps.plan.outputs.bases }}"
    assert plan["outputs"]["browser"] == "${{ steps.plan.outputs.browser }}"
    for job in (mutation, jobs["mutation-stats"]):
        selection = next(
            step for step in job["steps"] if step.get("name") == "Download planned mutation test selection"
        )
        assert selection["with"]["name"] == "mutation-selection"
        assert not any(step.get("id") == "selection" for step in job["steps"])
    checkout = next(step for step in plan["steps"] if step.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"] == {"fetch-depth": 0, "ref": "${{ github.event.pull_request.head.sha }}"}
    assert mutation["strategy"] == {
        "fail-fast": False,
        "matrix": {
            "shard": "${{ fromJSON(needs.mutation-replan.outputs.shards || needs.mutation-refine.outputs.shards"
            " || needs.mutation-plan.outputs.shards) }}"
        },
    }
    for name in ("Mutate changed Python files", "Mutate dispatched Python files"):
        run = next(step for step in mutation["steps"] if step.get("name") == name)
        assert run["env"]["SHARD"] == "${{ matrix.shard }}"
        assert run["env"]["SHARDS"] == "${{ strategy.job-total }}"
        assert run["env"]["BASES"] == "${{ needs.mutation-plan.outputs.bases }}"
        assert run["run"] == (
            'python -m scripts.ci_mutation --bases "$BASES" --budget 1080 --shard "$SHARD" --shards "$SHARDS"'
            " --stats .mutation-stats"
        )


def test_mutation_shards_reuse_stats_collected_once_in_planned_parts() -> None:
    jobs = _mutation_workflow()["jobs"]
    plan, stats, mutation = jobs["mutation-plan"], jobs["mutation-stats"], jobs["mutation-shard"]
    assert plan["outputs"]["stats_parts"] == "${{ steps.plan.outputs.stats_parts }}"
    assert stats["needs"] == ["mutation-plan", "admission", "graded-base"]
    assert (stats["if"], mutation["if"]) in (
        (
            "${{ (github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' }}",
            "${{ (github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' }}",
        ),
        (
            "${{ !cancelled() && needs.mutation-plan.result == 'success' && needs.mutation-plan.outputs.forwarded != 'true' && needs.mutation-plan.outputs.collected != 'true' && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && ((github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' || (github.event_name == 'push' && needs.graded-base.outputs.graded_start != 'true')) }}",
            "${{ !cancelled() && needs.mutation-plan.result == 'success' && (needs.mutation-plan.outputs.shards != '[0]' || needs.mutation-plan.outputs.stats_parts != '[0]') && (needs.mutation-stats.result == 'success' || needs.mutation-plan.outputs.collected == 'true') && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && ((github.event_name == 'pull_request' && github.base_ref == 'dev') || github.event_name == 'workflow_dispatch' || (github.event_name == 'push' && needs.graded-base.outputs.graded_start != 'true')) && (needs.mutation-refine.result == 'success' || needs.mutation-refine.result == 'skipped' && (needs.mutation-plan.outputs.stats_parts == '[0]' || needs.mutation-plan.outputs.collected == 'true')) && (needs.mutation-replan.result == 'success' || needs.mutation-probe.result == 'skipped') }}",
        ),
    )
    assert stats["strategy"] == {
        "fail-fast": False,
        "matrix": {"part": "${{ fromJSON(needs.mutation-plan.outputs.stats_parts) }}"},
    }
    setup = [step for step in mutation["steps"] if not str(step.get("name", "")).startswith(("Mutate", "Upload"))]
    downloads = (
        "Download the shared mutation stats",
        "Download the reused preflight report",
        "Download every part's test stats cache",
        "Download the measured mutation plan",
        "Download the probed mutation plan",
    )
    setup = [
        step
        for step in setup
        if not str(step.get("name", "")).startswith(
            (
                *downloads,
                "Check every mutation stats producer's part arrived",
                "Download the missing mutation stats parts",
                "Fail on a mutation stats producer whose part never arrived",
                "Cap the merged test stats",
                "Check for merged test stats",
                "Check out the protected mutation grader",
                "Grade the shard report from the protected grader",
                "Restore the tests that killed this branch's earlier mutants",
                "Collect the tests that killed mutants",
            )
        )
        and step.get("with", {}).get("path") != ".mutation-stats-cache"
        and step.get("name") != "Restore latest dev durations"
    ]
    stats_steps = [
        step
        for step in stats["steps"]
        if step.get("with", {}).get("path") != ".mutation-stats-cache"
        and step.get("name") != "Restore latest dev durations"
    ]
    assert stats_steps[: len(setup)] == setup
    collect = stats_steps[len(setup)]
    cache_steps = [step for step in stats["steps"] if step.get("with", {}).get("path") == ".mutation-stats-cache"]
    if cache_steps:
        restore, save = cache_steps
        assert restore["uses"] == "actions/cache/restore@v4"
        assert save["uses"] == "actions/cache/save@v4"
        assert restore["with"]["key"] == save["with"]["key"]
        assert restore["if"] == "needs.mutation-plan.outputs.forwarded != 'true'"
        assert save["if"] == "strategy.job-total == 1 && needs.mutation-plan.outputs.forwarded != 'true'"
        assert stats["steps"].index(restore) < stats["steps"].index(collect) < stats["steps"].index(save)
        assert stats["env"]["MUTATION_STATS_CACHE"] == "${{ github.workspace }}/.mutation-stats-cache"
    assert collect["env"]["BASES"] == "${{ needs.mutation-plan.outputs.bases }}"
    assert collect["env"]["PART"] == "${{ matrix.part }}"
    assert collect["env"]["PARTS"] == "${{ strategy.job-total }}"
    assert collect["run"] == (
        'mkdir -p .mutation-stats && touch ".mutation-stats/collected-$PART" && python -m scripts.ci_mutation'
        ' --bases "$BASES" --budget 1080 --stats .mutation-stats --stats-part "$PART" --stats-parts "$PARTS"'
    )
    upload = stats_steps[len(setup) + 1]
    assert upload["uses"] == "./.workflow-revision/.github/actions/retry-upload"
    assert upload["with"]["name"] == "mutation-stats-${{ matrix.part }}"
    assert upload["with"]["path"] == ".mutation-stats/"
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["if-no-files-found"] == "error"
    evidence = next(step for step in stats_steps if step.get("name") == "Upload stats evidence")
    assert evidence["if"] == "failure()"
    assert evidence["with"]["name"] == "mutation-evidence-stats-${{ matrix.part }}"
    assert evidence["uses"] == "./.workflow-revision/.github/actions/retry-upload"
    names = [step.get("name") for step in mutation["steps"]]
    download = mutation["steps"][names.index("Download the shared mutation stats")]
    assert names.index("Download the shared mutation stats") < names.index("Mutate changed Python files")
    assert download["uses"] == "./.workflow-revision/.github/actions/pattern-download"
    assert download["with"] == {"pattern": "mutation-stats-*", "path": ".mutation-stats"}


def test_a_one_part_one_shard_plan_mutates_inside_the_statistics_job():
    jobs = _mutation_workflow()["jobs"]
    stats, mutation = jobs["mutation-stats"], jobs["mutation"]
    single = "needs.mutation-plan.outputs.shards == '[0]' && needs.mutation-plan.outputs.stats_parts == '[0]'"
    assert (
        "(needs.mutation-plan.outputs.shards != '[0]' || needs.mutation-plan.outputs.stats_parts != '[0]')"
        in mutation["if"]
    )
    assert jobs["gate-required"]["steps"][0]["env"]["INLINE"] == "${{ " + single + " }}"
    names = [step.get("name") for step in stats["steps"]]
    mutate = stats["steps"][names.index("Mutate the only shard in the statistics job")]
    assert mutate["id"] == "mutate"
    assert mutate["if"] == f"{single} && needs.mutation-plan.outputs.forwarded != 'true'"
    assert mutate["env"]["BASES"] == "${{ needs.mutation-plan.outputs.bases }}"
    assert mutate["run"] == (
        'python -m scripts.ci_mutation --bases "$BASES" --budget 1080 --shard 0 --shards 1 --stats .mutation-stats'
    )
    assert names.index("Upload mutation stats part") < names.index(mutate["name"])
    report = stats["steps"][names.index("Upload complete inline mutation evidence")]
    assert report["if"] == "always() && steps.mutate.outcome != 'skipped'"
    assert report["with"]["name"] == "mutation-report-0"
    assert (
        report["with"]["path"] == "${{ job.status == 'success' && '.mutation-gate/report.json' || '.mutation-gate/' }}"
    )
    assert names.index(mutate["name"]) < names.index(report["name"])


def test_the_inline_statistics_shard_restores_this_branch_kill_memory_before_it_mutates() -> None:
    stats = _mutation_workflow()["jobs"]["mutation-stats"]["steps"]
    names = [step.get("name") for step in stats]
    restore = stats[names.index("Restore the tests that killed this branch's earlier mutants")]
    mutate = "Mutate the only shard in the statistics job"
    assert restore["uses"] == "actions/cache/restore@v4"
    assert restore["with"] == {
        "path": ".mutation-stats/killers",
        "key": "mutation-killers-v1-${{ runner.os }}-${{ github.ref_name }}-${{ github.run_id }}-${{ github.run_attempt }}",
        "restore-keys": "mutation-killers-v1-${{ runner.os }}-${{ github.ref_name }}-",
    }
    assert restore["if"] == stats[names.index(mutate)]["if"]
    assert names.index(restore["name"]) < names.index(mutate)


def test_every_pull_request_stats_part_restores_one_merged_cache_saved_once_after_all_parts_finish():
    jobs = _mutation_workflow()["jobs"]
    skipped = "needs.mutation-plan.outputs.forwarded != 'true'"
    key = "mutation-test-stats-v2-${{ runner.os }}-${{ github.run_id }}-${{ github.run_attempt }}"
    cached = {
        "path": ".mutation-stats-cache",
        "key": key,
        "restore-keys": "mutation-test-stats-v2-${{ runner.os }}-",
    }
    steps = jobs["mutation-stats"]["steps"]
    names = [step.get("name") for step in steps]
    restore = steps[names.index("Restore compatible test stats")]
    assert restore["uses"] == "actions/cache/restore@v4"
    assert restore["if"] == skipped
    assert restore["with"] == cached
    single = steps[names.index("Save the merged test stats")]
    assert single["uses"] == "actions/cache/save@v4"
    assert single["if"] == f"strategy.job-total == 1 && {skipped}"
    assert single["with"] == {"path": ".mutation-stats-cache", "key": key}
    fresh = steps[names.index("Keep only the test stats this part wrote")]
    assert fresh["if"] == skipped
    assert fresh["env"] == {"PART": "${{ matrix.part }}"}
    assert fresh["run"] == (
        "mkdir -p .mutation-stats-cache .mutation-stats-fresh && find .mutation-stats-cache -maxdepth 1 -type f"
        ' -newer ".mutation-stats/collected-$PART" -exec cp -p {} .mutation-stats-fresh/ \\;'
    )
    part = steps[names.index("Upload this part's test stats cache")]
    assert part["if"] == skipped
    assert part["uses"] == "./.workflow-revision/.github/actions/retry-upload"
    assert part["with"] == {
        "name": "mutation-test-stats-cache-${{ matrix.part }}",
        "path": ".mutation-stats-fresh/",
        "include-hidden-files": True,
        "if-no-files-found": "ignore",
        "retention-days": 7,
    }
    stats_part = steps[names.index("Upload mutation stats part")]
    assert stats_part["if"] == skipped
    assert stats_part["uses"] == part["uses"]
    assert stats_part["with"] == {
        "name": "mutation-stats-${{ matrix.part }}",
        "path": ".mutation-stats/",
        "include-hidden-files": True,
        "if-no-files-found": "error",
        "retention-days": 1,
    }
    actions = steps[names.index("Take the local actions from the workflow revision")]
    assert actions["if"] == skipped
    assert names.index(actions["name"]) < names.index(stats_part["name"])
    order = [
        restore["name"],
        "Collect one stats part for every mutation shard",
        single["name"],
        fresh["name"],
        part["name"],
    ]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    assert [step for step in steps if step.get("uses", "").startswith("actions/cache/save")] == [single]
    first = f"strategy.job-index == 0 && needs.mutation-plan.outputs.stats_parts != '[0]' && {skipped}"
    mutation = jobs["mutation-shard"]["steps"]
    mutation_names = [step.get("name") for step in mutation]
    base = mutation[mutation_names.index("Restore compatible test stats")]
    assert base["uses"] == "actions/cache/restore@v4"
    assert base["if"] == first
    assert base["with"] == cached
    download = mutation[mutation_names.index("Download every part's test stats cache")]
    assert download["if"] == first
    assert download["uses"] == "actions/download-artifact@v8.0.2"
    assert download["with"] == {
        "pattern": "mutation-test-stats-cache-*",
        "path": ".mutation-stats-cache",
        "merge-multiple": True,
    }
    merged = mutation[mutation_names.index("Save the merged test stats")]
    assert merged["uses"] == "actions/cache/save@v4"
    assert merged["if"] == f"{first} && steps.merged-stats.outputs.found == 'true'"
    assert merged["with"] == {"path": ".mutation-stats-cache", "key": key}
    capped = mutation[mutation_names.index("Cap the merged test stats")]
    assert capped["if"] == first
    assert capped["run"] == (
        "python -c 'import sys; from pathlib import Path; from scripts.ci_mutation.stats_dependencies import cap;"
        ' print(f"Mutation stats cache dropped {cap(Path(sys.argv[1]))} records past the cap")\' .mutation-stats-cache'
    )
    assert mutation_names.index(base["name"]) == 1
    order = [
        base["name"],
        download["name"],
        capped["name"],
        merged["name"],
        "Install dependencies",
        "Mutate changed Python files",
    ]
    assert [mutation_names.index(name) for name in order] == sorted(mutation_names.index(name) for name in order)


PLANNER_PACKAGES = {"mutmut": "mutmut", "pytest": "pytest", "pyyaml": "yaml", "tomlkit": "tomlkit"}


def _planner_imports(path: Path) -> set[str]:
    found, pending = set(), [ast.parse(path.read_text())]
    while pending:
        for child in ast.iter_child_nodes(pending.pop()):
            if isinstance(child, ast.Import):
                found |= {alias.name for alias in child.names}
            elif isinstance(child, ast.ImportFrom) and child.level == 0:
                found |= {child.module} | {f"{child.module}.{alias.name}" for alias in child.names}
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # A function's own third party import loads only when it runs; its first party ones decide what else the planner reads.
                found |= {
                    node.module
                    for node in ast.walk(child)
                    if isinstance(node, ast.ImportFrom)
                    and node.level == 0
                    and node.module.split(".")[0] in ("scripts", "tests")
                }
            elif not (
                isinstance(child, ast.If) and isinstance(child.test, ast.Name) and child.test.id == "TYPE_CHECKING"
            ):
                pending.append(child)
    return found


def _planner_third_party() -> set[str]:
    seen, third, queue = set(), set(), ["scripts.ci_mutation.plan", "scripts.ci_mutation.__main__"]
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        base = _ROOT.joinpath(*name.split("."))
        path = next((p for p in (base.with_suffix(".py"), base / "__init__.py") if p.is_file()), None)
        for dep in _planner_imports(path) if path else ():
            parts = dep.split(".")
            if parts[0] in ("scripts", "tests"):
                queue += [".".join(parts[:i]) for i in range(1, len(parts) + 1)]
            elif parts[0] not in sys.stdlib_module_names:
                third.add(parts[0])
    return third


def test_mutation_plan_installs_only_what_the_planner_imports_at_the_project_pins() -> None:
    plan = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["mutation-plan"]
    (install,) = [step for step in plan["steps"] if step.get("name") == "Install dependencies"]
    lock = (_ROOT / ".github/test-requirements.lock").read_text().splitlines()
    pinned = dict(line.split(" ", 1)[0].split("==", 1) for line in lock if "==" in line and not line.startswith("#"))
    specs = [f"{name}=={pinned[name]}" for name in sorted(PLANNER_PACKAGES)]
    assert (
        install["run"]
        == 'bash "$RUNNER_TEMP/workflow/.github/scripts/pypi-retry.sh" "Install dependencies" -- uv pip install --system --constraint "$RUNNER_TEMP/workflow/.github/test-requirements.lock" '
        + " ".join(f'"{spec}"' for spec in specs)
    )
    assert _planner_third_party() == set(PLANNER_PACKAGES.values())


def test_pull_request_mutation_plans_its_own_head_with_no_reuse_verdict() -> None:
    jobs = _mutation_workflow()["jobs"]
    plan, stats, mutation = jobs["mutation-plan"], jobs["mutation-stats"], jobs["mutation-shard"]
    assert "reused" not in plan["outputs"]
    names = [step.get("name") for step in plan["steps"]]
    grader = plan["steps"][names.index("Check out the protected grader")]
    assert grader["if"] == "github.event_name == 'pull_request'"
    assert grader["env"] == {"GRADER": "${{ github.event.pull_request.base.sha }}"}
    assert 'git worktree add --detach "$RUNNER_TEMP/grader" FETCH_HEAD' in grader["run"]
    assert not [step for step in plan["steps"] if "ci_mutation.reuse" in step.get("run", "")]
    assert "reuse" not in [step.get("id") for step in plan["steps"]]
    assert plan["outputs"]["forwarded"] == "${{ steps.plan.outputs.changed == '0' && 'true' || 'false' }}"
    empty = plan["steps"][names.index("Grade the empty change set")]
    assert empty["if"] == "steps.plan.outputs.changed == '0'"
    assert empty["env"] == {"BASES": "${{ steps.plan.outputs.bases }}"}
    assert empty["run"] == (
        'python -m scripts.ci_mutation --bases "$BASES" --budget 1080\n'
        'grader="$RUNNER_TEMP/grader"\n'
        f"{GRADER_FALLBACK}\n"
        'PYTHONPATH="$grader" python -P -m scripts.ci_mutation.regrade report .mutation-gate/report.json . "$BASES"\n'
    )
    upload = plan["steps"][names.index("Forward the empty mutation report")]
    assert upload["if"] == "always() && steps.plan.outputs.changed == '0'"
    assert upload["with"]["name"] == "mutation-report-0"
    assert upload["with"]["path"] == ".mutation-gate/"
    assert upload["with"]["if-no-files-found"] == "error"
    assert names[-2:] == ["Grade the empty change set", "Forward the empty mutation report"]
    order = ["app-token", "plan"]
    ids = [step.get("id") for step in plan["steps"]]
    assert [ids.index(name) for name in order] == sorted(ids.index(name) for name in order)
    install = plan["steps"][names.index("Install dependencies")]
    assert "if" not in install
    skipped = "needs.mutation-plan.outputs.forwarded != 'true'"
    unguarded = (
        "needs.mutation-plan.outputs.browser == 'true'",
        "failure() && steps.browser.outcome == 'failure'",
        "failure()",
        f"github.event_name == 'pull_request' && {skipped}",
        f"github.event_name == 'pull_request' && {skipped} && needs.mutation-plan.outputs.durations != ''",
        f"(github.event_name == 'workflow_dispatch' || github.event_name == 'push') && {skipped}",
        f"always() && {skipped}",
        f"{skipped} && needs.mutation-plan.outputs.selection == 'true'",
        f"strategy.job-total == 1 && {skipped}",
        f"strategy.job-total != 1 && {skipped}",
        f"strategy.job-index == 0 && needs.mutation-plan.outputs.stats_parts != '[0]' && {skipped}",
        f"strategy.job-index == 0 && needs.mutation-plan.outputs.stats_parts != '[0]' && {skipped}"
        " && steps.merged-stats.outputs.found == 'true'",
        f"needs.mutation-plan.outputs.shards == '[0]' && needs.mutation-plan.outputs.stats_parts == '[0]' && {skipped}",
        "always() && steps.mutate.outcome != 'skipped'",
        "needs.mutation-refine.result == 'success'",
        "needs.mutation-refine.result == 'success' || (needs.mutation-plan.outputs.collected == 'true'"
        " && needs.mutation-plan.outputs.stats_parts != '[0]')",
        "needs.mutation-replan.result == 'success'",
        "steps.stats-arrival.outputs.missing != ''",
    )
    for job in (stats, mutation):
        guarded = {step.get("id") for step in job["steps"] if step["if"] == skipped or step["if"] in unguarded}
        assert all(
            step["if"] == skipped
            or step["if"] in unguarded
            or (retry := re.fullmatch(r"steps\.(.+)\.outcome == 'failure'", step["if"])) is not None
            and retry[1] in guarded
            for step in job["steps"]
        )
    steps = {step.get("name"): step for step in mutation["steps"]}
    assert steps["Mutate changed Python files"]["if"] == f"github.event_name == 'pull_request' && {skipped}"
    assert (
        steps["Mutate dispatched Python files"]["if"]
        == f"(github.event_name == 'workflow_dispatch' || github.event_name == 'push') && {skipped}"
    )
    assert "Download the reused preflight report" not in steps
    assert steps["Upload complete mutation evidence"]["if"] == f"always() && {skipped}"


def test_jobs_on_the_pull_request_head_run_local_actions_from_the_workflow_revision() -> None:
    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    head = "${{ github.event.pull_request.head.sha }}"
    local = {
        name: [step for step in job["steps"] if step.get("uses", "").startswith("./.")]
        for name, job in jobs.items()
        if name.startswith("mutation") and any(s.get("with", {}).get("ref") == head for s in job.get("steps", []))
    }
    assert {
        "mutation-plan",
        "mutation-stats",
        "mutation-refine",
        "mutation-probe",
        "mutation-replan",
        "mutation-shard",
        "mutation",
    } == set(local)
    upload = "./.workflow-revision/.github/actions/retry-upload"
    download = "./.workflow-revision/.github/actions/pattern-download"
    uv = "./.workflow-revision/.github/actions/setup-uv"
    for name, taken, used in (
        ("mutation-refine", "Take the upload and download actions from the workflow revision", {upload, download, uv}),
        ("mutation", "Take the upload action from the workflow revision", {upload}),
    ):
        steps = jobs[name]["steps"]
        names = [step.get("name") for step in steps]
        take = steps[names.index(taken)]
        assert {step["uses"] for step in local[name]} == used
        assert all(steps.index(take) < steps.index(step) for step in local[name])
    refine = jobs["mutation-refine"]["steps"]
    take = next(
        step for step in refine if step.get("name") == "Take the upload and download actions from the workflow revision"
    )
    assert take["run"].splitlines() == [
        "mkdir -p .workflow-revision",
        'git archive "$GITHUB_SHA" .github/actions/setup-uv .github/actions/retry-upload .github/actions/pattern-download | tar -x -C .workflow-revision',
    ]
    plan = jobs["mutation-plan"]["steps"]
    take = next(step for step in plan if step.get("name") == "Take the upload action from the workflow revision")
    assert take["run"].splitlines() == [
        'git fetch --no-tags origin "$GITHUB_SHA"',
        "mkdir -p .workflow-revision",
        'git archive "$GITHUB_SHA" .github/actions/setup-uv .github/actions/retry-upload | tar -x -C .workflow-revision',
    ]
    assert all(plan.index(take) < plan.index(step) for step in local["mutation-plan"])
    for name in ("mutation-stats", "mutation-shard"):
        steps = jobs[name]["steps"]
        names = [step.get("name") for step in steps]
        take = steps[names.index("Take the local actions from the workflow revision")]
        assert take["if"] == "needs.mutation-plan.outputs.forwarded != 'true'"
        assert take["run"].splitlines() == [
            "mkdir -p .workflow-revision",
            'git archive "$GITHUB_SHA" .github/actions | tar -x -C .workflow-revision',
        ]
        assert names.index("Take the helper scripts from the workflow revision") < steps.index(take)
        assert {step["uses"] for step in local[name]} == {
            "./.workflow-revision/.github/actions/nats-server",
            "./.workflow-revision/.github/actions/browser-cache",
            upload,
            uv,
            *([download] if name == "mutation-shard" else []),
        }
        assert all(steps.index(take) < steps.index(step) for step in local[name])
        assert all("hashFiles" not in step.get("if", "") for step in local[name])


def test_a_head_that_predates_the_local_actions_gets_them_from_the_workflow_revision(tmp_path: Path) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t"}
    env["GIT_COMMITTER_EMAIL"] = "t@t"

    def git(*args: str) -> str:
        command = ["git", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(command, cwd=tmp_path, env=env, check=True, capture_output=True, text=True).stdout

    git("init", "-q", "-b", "dev")
    (tmp_path / "README").write_text("old\n")
    git("add", ".")
    git("commit", "-qm", "head without the actions")
    head = git("rev-parse", "HEAD").strip()
    for action in ("nats-server", "browser-cache", "retry-upload", "setup-uv"):
        (tmp_path / ".github/actions" / action).mkdir(parents=True)
        (tmp_path / ".github/actions" / action / "action.yml").write_text(f"name: {action}\n")
    git("add", ".")
    git("commit", "-qm", "workflow revision")
    workflow_sha = git("rev-parse", "HEAD").strip()
    git("checkout", "-q", "--detach", head)
    assert not (tmp_path / ".github/actions").exists()

    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["mutation-stats"]["steps"]
    take = next(s for s in steps if s.get("name") == "Take the local actions from the workflow revision")
    run_env = {**env, "GITHUB_SHA": workflow_sha}
    subprocess.run(["bash", "-euo", "pipefail", "-c", take["run"]], cwd=tmp_path, env=run_env, check=True)

    for step in steps:
        if step.get("uses", "").startswith("./."):
            assert (tmp_path / step["uses"] / "action.yml").read_text() == f"name: {Path(step['uses']).name}\n"
    assert git("status", "--porcelain", "--", ".github") == ""


@pytest.mark.parametrize("failure", ["", "revision", "archive"])
def test_antoncore_app_rest_retains_all_checker_inputs_when_git_is_refused(tmp_path, failure):
    step = next(s for s in _workflow()["jobs"]["lint-actions"]["steps"] if s.get("id") == "antoncore-checkout")
    source = tmp_path / "source"
    inputs = {
        "scripts/swarm_dashboard_columns.py": "checker",
        "stacks/observability/provisioning/dashboards/Swarm/dashboard.json": "dashboard",
        "k8s/values-overlays/agentihooks-swarm-nats/values.yaml": "values",
        "k8s/values-overlays/agentihooks-swarm-nats/users.yaml": "users",
        "k8s/values-overlays/agentihooks-swarm-nats/trust.yaml": "trust",
        "k8s/charts/arc-runners-oss/values-oss-batch.yaml": "batch",
    }
    for path, value in {**inputs, "unselected.txt": "excluded"}.items():
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(value)
    archive = tmp_path / "source.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(source, arcname="antoncore-revision")
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in {
        "git": 'echo "git refused" >> "$CALLS"; exit 128\n',
        "gh": (
            '[[ "$GH_TOKEN" == fixture-app ]]\n'
            'echo "$*" >> "$CALLS"\n'
            'case "$*" in\n'
            '  *commits/dev*) [[ "$FAILURE" != revision ]]; echo trusted-revision ;;\n'
            '  *tarball/trusted-revision*) [[ "$FAILURE" != archive ]]; cat "$ARCHIVE" ;;\n'
            "  *) exit 1 ;;\n"
            "esac\n"
        ),
    }.items():
        tool = tools / name
        tool.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body)
        tool.chmod(0o755)
    calls = tmp_path / "calls"
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        cwd=tmp_path,
        env={
            **os.environ,
            **{key: value for key, value in step["env"].items() if key != "GH_TOKEN"},
            "PATH": f"{tools}:{os.environ['PATH']}",
            "GH_TOKEN": "fixture-app",
            "GITHUB_OUTPUT": str(output),
            "CALLS": str(calls),
            "ARCHIVE": str(archive),
            "FAILURE": failure,
        },
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    if failure:
        assert not output.exists()
    else:
        for path, value in inputs.items():
            assert (tmp_path / ".antoncore" / path).read_text() == value
        assert not (tmp_path / ".antoncore/unselected.txt").exists()
        assert output.read_text() == "revision=trusted-revision\n"
    assert calls.read_text().splitlines() == (
        ["api repos/the-cloud-clockwork/antoncore/commits/dev --jq .sha"]
        + ([] if failure == "revision" else ["api repos/the-cloud-clockwork/antoncore/tarball/trusted-revision"])
    )


def test_lint_keeps_the_pinned_archive_on_the_same_antoncore_app():
    steps = _workflow()["jobs"]["lint-actions"]["steps"]
    checkout = next(s for s in steps if s.get("id") == "antoncore-checkout")
    assert "steps.app-token.outcome == 'success'" in checkout["if"]
    assert checkout["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    assert checkout["env"]["REPOSITORY"] == "the-cloud-clockwork/antoncore"
    assert checkout["env"]["REF"] == "dev"
    assert "git " not in checkout["run"]
    check = next(s for s in steps if s.get("name", "").startswith("Run every Swarm Ledger dashboard query"))
    assert check["env"]["ANTONCORE_REVISION"] == "${{ steps.antoncore-checkout.outputs.revision }}"
    assert 'echo "$ANTONCORE_REVISION"' in check["run"]


@pytest.mark.feature("queue-shards-balance-cpu-seconds")
def test_unit_shards_record_cpu_seconds_and_upload_them_beside_their_durations() -> None:
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit"]["steps"]
    run = next(step for step in steps if step.get("name") == "Run tests")["run"]
    upload = next(step for step in steps if step.get("name") == "Upload durations")
    assert "--store-durations --durations-path durations.json -p tests.cpu_record --cpu-path cpu.json " in run
    assert "cpu.json" in upload["with"]["path"].split()
