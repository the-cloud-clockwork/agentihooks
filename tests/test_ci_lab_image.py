"""The CI lab worker image: its Dockerfile, offline smoke and build workflow."""

import json
import os
import py_compile
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_lanes, ci_runner_classes, ci_runner_trust
from scripts.ci_lab import executors, venvs
from scripts.swarm_dev_images import LAB_INPUTS
from tests.carried_jobs import carried

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "docker/ci-lab/Dockerfile"
SMOKE = ROOT / "docker/ci-lab/smoke.sh"
WORKFLOW = ROOT / ".github/workflows/ci-lab-image.yml"
IMAGE = "ghcr.io/the-cloud-clockwork/agentihooks-ci-lab-worker"
VENV_DIGEST = "cat .github/test-requirements.lock .github/test-excludes.txt | sha256sum | cut -d ' ' -f 1"
FAKE_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$DOCKER_LOG"
case " $* " in *" -i "*) cat >> "$DOCKER_STDIN" ;; esac
exit "${DOCKER_EXIT:-0}"
"""
START_RUN = (
    "run --rm -i --network none --user 1001:1001 --read-only --cap-drop ALL --security-opt no-new-privileges "
    "--memory 8g --tmpfs /work:mode=0777 --tmpfs /tmp:mode=1777 "
    "-e CI_LAB_SCHEDULER_URL=http://127.0.0.1:9 -e CI_LAB_SLOTS=1 -e CI_LAB_GIT_MIRROR=/cache/git/agentihooks.git "
    "-e UV_CACHE_DIR=/cache/uv -e CI_LAB_WORK_ROOT=/work "
    "-e CI_LAB_FLAKES=/work/flakes.jsonl -e CI_LAB_MUTATION_CACHE=/work/mutation-cache -e CI_LAB_KILLERS=/work/killers "
    "-e CI_LAB_MUTATION_BUDGET=1800 -e CI_LAB_MUTATION_CAP=1 --entrypoint bash worker:candidate -s"
)
UNIT_PATH = "PATH=/opt/agentihooks-venv/bin:/usr/local/bin:/bin:/usr/bin"
LEASE_LINE = 'echo "ci-lab worker: lease call failed, retrying in 1s: URLError()" >&2\n'
EMPTIES = (
    'chmod -R u+rwx "$CI_LAB_WORK_ROOT"\n'
    'rm -rf "${CI_LAB_WORK_ROOT:?}"/*\n'
    'mkdir "$CI_LAB_WORK_ROOT/runs" "$CI_LAB_WORK_ROOT/venvs"\n'
)
STOPS = "trap 'exit 0' TERM\n"
LOOPS = "while true; do sleep 0.1; done\n"


def _instructions() -> list[tuple[str, str]]:
    joined = DOCKERFILE.read_text().replace("\\\n", " ")
    found: list[tuple[str, str]] = []
    for line in joined.splitlines():
        if line.strip():
            instruction, _, rest = line.strip().partition(" ")
            found.append((instruction, " ".join(rest.split())))
    return found


def _runs_as(user: str) -> list[str]:
    current = ""
    runs: list[str] = []
    for instruction, rest in _instructions():
        if instruction == "USER":
            current = rest
        elif instruction == "RUN" and current == user:
            runs.append(rest)
    return runs


def _workflow() -> dict[Any, Any]:
    return carried(yaml.safe_load(WORKFLOW.read_text()))


def _fake_docker(tmp_path: Path, exit_code: int = 0) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DOCKER_LOG": str(tmp_path / "docker.log"),
        "DOCKER_STDIN": str(tmp_path / "docker.stdin"),
        "DOCKER_EXIT": str(exit_code),
    }


def _smoke(tmp_path: Path, *args: str, exit_code: int = 0) -> subprocess.CompletedProcess[str]:
    env = _fake_docker(tmp_path, exit_code)
    return subprocess.run(["bash", str(SMOKE), *args], env=env, capture_output=True, text=True, check=False)


def test_the_worker_image_builds_on_the_dev_runner_image() -> None:
    assert _instructions()[0] == ("FROM", "ghcr.io/the-cloud-clockwork/arc-runner:dev")


def test_the_root_step_adds_bubblewrap_and_removes_sudo_with_every_sudoers_file() -> None:
    (root,) = _runs_as("root")
    assert "apt-get install -y --no-install-recommends bubblewrap tini" in root
    assert "SUDO_FORCE_REMOVE=yes apt-get purge -y sudo" in root
    assert "gpasswd -d runner sudo" in root
    assert "rm -rf /etc/sudoers /etc/sudoers.d /var/lib/apt/lists/*" in root


def test_the_venv_installs_against_the_lock_whose_digest_it_records() -> None:
    (install,) = _runs_as("runner")
    assert "--constraint .github/test-requirements.lock --excludes .github/test-excludes.txt" in install
    assert '"agentihooks[dev,all] @ file://$(ls /tmp/agentihooks-wheel/agentihooks-*.whl)"' in install
    recorded = f"{VENV_DIGEST} > /opt/agentihooks-venv/lockfile.sha256"
    assert recorded in install
    assert install.index("--constraint .github/test-requirements.lock") < install.index(recorded)


@pytest.mark.feature("test-install-inputs-cache-keys")
def test_the_baked_marker_and_the_smoke_digest_are_the_digest_a_unit_selects_its_venv_by() -> None:
    printed = subprocess.run(["bash", "-c", VENV_DIGEST], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert printed.strip() == executors.lockfile_digest(ROOT)


def test_the_build_context_carries_the_lock_the_digest_names() -> None:
    allowed = (ROOT / "docker/ci-lab/Dockerfile.dockerignore").read_text().splitlines()
    assert allowed[0] == "**"
    assert {"!.github/test-requirements.lock", "!.github/test-excludes.txt", "!pyproject.toml"} <= set(allowed)


@pytest.mark.feature("lab-count-base-only-packages")
def test_the_image_carries_the_script_that_picks_what_only_the_base_needs() -> None:
    script = ".github/scripts/base-only-deps.sh"
    assert ("COPY", f"{script} {venvs.BASE_ONLY}") in _instructions()
    assert f"!{script}" in (ROOT / "docker/ci-lab/Dockerfile.dockerignore").read_text().splitlines()
    assert script in _workflow()[True]["push"]["paths"]
    assert f"bash {venvs.BASE_ONLY} " in SMOKE.read_text()


@pytest.mark.feature("lab-installs-ci-tool-packages-offline")
def test_the_image_carries_every_package_the_dashboard_checker_installs() -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint-actions"]["steps"]
    [line] = [row for step in steps for row in str(step.get("run", "")).splitlines() if "(python -m venv" in row]
    pins = {word.lower() for word in line.partition(";")[0].split() if "==" in word}
    (install,) = _runs_as("runner")
    download = next(step for step in install.split(";") if "pip download" in step)
    locks = [word for word in download.split() if word.startswith(".github/ci-tools/")]
    held = {row.split()[0] for lock in locks for row in (ROOT / lock).read_text().splitlines() if "==" in row}
    assert pins and pins <= held
    assert "PIP_CONFIG_FILE=/dev/null" in download and "--dest /opt/ci-tools-wheels" in download
    (root,) = _runs_as("root")
    assert r"printf '[global]\nno-index = true\nfind-links = /opt/ci-tools-wheels\n' > /etc/pip.conf" in root
    ignored = (ROOT / "docker/ci-lab/Dockerfile.dockerignore").read_text().splitlines()
    assert {f"!{lock}" for lock in locks} <= set(ignored)
    assert set(locks) <= set(_workflow()[True]["push"]["paths"]) & set(LAB_INPUTS)
    [smoked] = [row for row in SMOKE.read_text().splitlines() if "-m pip install" in row]
    assert smoked.partition("-m pip install")[2] == line.partition(";")[0].partition("-m pip install")[2]
    assert ("COPY", f"{' '.join(sorted(locks))} /opt/ci-lab/.github/ci-tools/") in _instructions()


@pytest.mark.feature("lab-worker-image-holds-the-pinned-github-client")
def test_the_image_carries_the_github_client_at_the_pin_of_the_swarm_image() -> None:
    [pin] = [line for line in (ROOT / "Dockerfile").read_text().splitlines() if "/gh_" in line and "ADD" in line]
    _, checksum, url, _ = pin.split()
    archive = url.rsplit("/", 1)[1].removesuffix(".tar.gz")
    assert ("ADD", f"{checksum} {url} /opt/ci-lab/gh.tar.gz") in _instructions()
    (root,) = _runs_as("root")
    unpack = f"tar -xzf /opt/ci-lab/gh.tar.gz -C /usr/local/bin --strip-components=2 --no-same-owner {archive}/bin/gh"
    assert unpack in root
    version = archive.split("_")[1]
    assert f'"${{unit[@]}}" gh version | grep -F "gh version {version} "' in SMOKE.read_text().splitlines()


def test_the_image_runs_the_lab_worker_as_the_runner_user() -> None:
    instructions = _instructions()
    assert instructions[-1] == ("ENTRYPOINT", '["/usr/bin/tini", "--", "agentihooks", "ci-lab-worker"]')
    assert ("ENV", "PATH=/opt/agentihooks-venv/bin:$PATH") in instructions
    assert [rest for name, rest in instructions if name == "USER"][-1] == "runner"


@pytest.mark.feature("lab-worker-sigterm-at-start")
def test_the_worker_runs_under_tini_so_a_sigterm_before_its_handler_ends_it_instead_of_being_dropped() -> None:
    [(_, entrypoint)] = [(name, rest) for name, rest in _instructions() if name == "ENTRYPOINT"]
    assert json.loads(entrypoint)[:2] == ["/usr/bin/tini", "--"]
    (root,) = _runs_as("root")
    assert " tini " in f"{root} "
    assert "/usr/bin/tini --version" in SMOKE.read_text()


def test_the_smoke_runs_the_self_test_and_the_image_checks_with_no_network(tmp_path: Path) -> None:
    result = _smoke(tmp_path, "worker:candidate", "ab12")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "docker.log").read_text().splitlines() == [
        "run --rm --network none worker:candidate --self-test",
        "run --rm -i --network none -e LOCK_DIGEST=ab12 --entrypoint bash worker:candidate -s",
        START_RUN,
    ]
    checks = (tmp_path / "docker.stdin").read_text()
    assert "bwrap --version\n" in checks
    assert 'if [[ "$(cat /opt/agentihooks-venv/lockfile.sha256)" != "$LOCK_DIGEST" ]]; then\n' in checks
    assert "if [[ -e /etc/sudoers || -e /etc/sudoers.d ]]; then\n" in checks
    assert "/opt/agentihooks-venv/bin/python -m scripts.ci_lab_smoke pytest xdist nats yaml boto3\n" in checks


@pytest.mark.feature("lab-worker-image-holds-bytecode")
def test_the_whole_environment_is_compiled_after_its_last_install() -> None:
    (install,) = _runs_as("runner")
    assert "python -m compileall -q -j 0 /opt/agentihooks-venv/lib;" in install.split("uv pip install")[-1]


@pytest.mark.feature("lab-worker-image-holds-bytecode")
@pytest.mark.parametrize(("compiled", "code"), [(True, 0), (False, 1)])
def test_the_image_checks_refuse_packages_without_bytecode(tmp_path: Path, compiled: bool, code: int) -> None:
    (line,) = [line for line in SMOKE.read_text().splitlines() if "without bytecode" in line]
    command = shlex.split(line)[1:3]
    package = tmp_path / "planted"
    package.mkdir()
    (package / "__init__.py").touch()
    if compiled:
        py_compile.compile(str(package / "__init__.py"))
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    env.pop("PYTHONPYCACHEPREFIX", None)
    result = subprocess.run([sys.executable, *command, "planted"], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == code, result.stderr


def test_the_image_checks_refuse_an_image_that_still_has_sudo(tmp_path: Path) -> None:
    assert _smoke(tmp_path, "worker:candidate", "ab12").returncode == 0
    fake = tmp_path / "bin/sudo"
    fake.write_text("#!/usr/bin/env bash\n")
    fake.chmod(0o755)
    checks = (tmp_path / "docker.stdin").read_text()
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    result = subprocess.run(["bash", "-s"], input=checks, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert result.stderr == "sudo is still installed\n"


def _tool_checks(tmp_path: Path, installed: tuple[str, ...]) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    assert _smoke(tmp_path, "worker:candidate", "ab12").returncode == 0
    checks = (tmp_path / "docker.stdin").read_text().split("/usr/bin/tini --version\n")[1]
    script = checks.split('if [[ "$(cat /opt/agentihooks-venv/lockfile.sha256)"')[0]
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("bash", "touch"):
        (tools / name).symlink_to(f"/usr/bin/{name}")
    log = tmp_path / "tools.log"
    for name in installed:
        tool = tools / name
        tool.write_text(f'#!/usr/bin/env bash\nset -e\ntouch "$HOME/written"\necho "{name} $* $HOME" >> "{log}"\n')
        tool.chmod(0o755)
    assert script.count(UNIT_PATH) == 1
    script = script.replace(UNIT_PATH, f"PATH={tools}")
    env = {**os.environ, "HOME": "/proc", "TMPDIR": str(tmp_path)}
    result = subprocess.run(
        ["bash", "-s"], input=f"set -euo pipefail\n{script}", env=env, capture_output=True, text=True, check=False
    )
    return result, log.read_text().splitlines() if log.exists() else []


@pytest.mark.feature("lab-worker-image-holds-the-static-tools")
def test_the_image_checks_run_semgrep_and_helm_with_a_writable_temporary_home(tmp_path: Path) -> None:
    result, calls = _tool_checks(tmp_path, ("semgrep", "helm"))
    assert result.returncode == 0, result.stderr
    ran = [call.rsplit(" ", 1) for call in calls]
    assert [command for command, _ in ran] == ["semgrep --version", "helm version"]
    assert {Path(home).parent for _, home in ran} == {tmp_path}


@pytest.mark.feature("lab-worker-image-holds-the-static-tools")
@pytest.mark.parametrize(("installed", "missing"), [(("helm",), "semgrep"), (("semgrep",), "helm")])
def test_the_image_checks_refuse_an_image_without_semgrep_or_helm(
    tmp_path: Path, installed: tuple[str, ...], missing: str
) -> None:
    result, _ = _tool_checks(tmp_path, installed)
    assert result.returncode == 127
    assert missing in result.stderr


def test_the_smoke_stops_when_the_self_test_fails(tmp_path: Path) -> None:
    result = _smoke(tmp_path, "worker:candidate", "ab12", exit_code=3)
    assert result.returncode == 3
    assert (tmp_path / "docker.log").read_text().splitlines() == [
        "run --rm --network none worker:candidate --self-test"
    ]


@pytest.mark.parametrize("args", [(), ("worker:candidate",)])
def test_the_smoke_needs_an_image_and_the_lock_digest(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = _smoke(tmp_path, *args)
    assert result.returncode != 0
    assert " usage: smoke.sh IMAGE LOCK_DIGEST\n" in result.stderr
    assert not (tmp_path / "docker.log").exists()


def _start(tmp_path: Path, worker: str, polls: int = 60) -> tuple[subprocess.CompletedProcess[str], Path]:
    assert _smoke(tmp_path, "worker:candidate", "ab12").returncode == 0
    script = "set -euo pipefail\n" + (tmp_path / "docker.stdin").read_text().split("set -euo pipefail\n")[2]
    fake = tmp_path / "bin/agentihooks"
    fake.write_text(f"#!/usr/bin/env bash\n{worker}")
    fake.chmod(0o755)
    root = tmp_path / "work"
    root.mkdir()
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "CI_LAB_WORK_ROOT": str(root),
        "TMPDIR": str(tmp_path),
        "SMOKE_POLLS": str(polls),
    }
    result = subprocess.run(
        ["bash", "-s"], input=script, env=env, capture_output=True, text=True, check=False, timeout=180
    )
    for left in (root / "locked", root / "trees/head", root / "trees/head/sealed"):
        if left.exists():
            left.chmod(0o755)
    return result, root


@pytest.mark.feature("lab-worker-empties-a-root-it-does-not-own")
def test_the_smoke_starts_the_worker_as_the_lab_chart_runs_it_on_a_full_root_of_another_user(tmp_path: Path) -> None:
    assert _smoke(tmp_path, "worker:candidate", "ab12").returncode == 0
    assert (tmp_path / "docker.log").read_text().splitlines()[-1] == START_RUN
    start = (tmp_path / "docker.stdin").read_text().split("set -euo pipefail\n")[2]
    assert 'mkdir -p "$root/trees/head/sealed" "$root/locked"\n' in start
    assert 'chmod 555 "$root/trees/head/sealed" "$root/trees/head"\n' in start
    assert 'chmod 000 "$root/locked"\n' in start
    assert 'agentihooks ci-lab-worker 2> "$log" &\n' in start


@pytest.mark.feature("lab-worker-empties-a-root-it-does-not-own")
def test_the_start_passes_a_worker_that_empties_its_root_calls_for_a_lease_and_stops_on_sigterm(
    tmp_path: Path,
) -> None:
    result, root = _start(tmp_path, STOPS + EMPTIES + LEASE_LINE + LOOPS)
    assert (result.returncode, result.stderr) == (0, "")
    assert sorted(path.name for path in root.iterdir()) == ["runs", "venvs"]


@pytest.mark.feature("lab-worker-empties-a-root-it-does-not-own")
def test_the_start_refuses_a_worker_that_exits_before_its_first_lease_call(tmp_path: Path) -> None:
    result, _ = _start(tmp_path, 'echo "PermissionError: [Errno 1] Operation not permitted" >&2\nexit 1\n')
    assert result.returncode == 1
    assert result.stderr == (
        "PermissionError: [Errno 1] Operation not permitted\n"
        "the worker exited before its first lease call on a work root that belongs to another user\n"
    )


@pytest.mark.feature("lab-worker-empties-a-root-it-does-not-own")
def test_the_start_refuses_a_worker_that_leaves_a_planted_entry_in_its_root(tmp_path: Path) -> None:
    result, _ = _start(tmp_path, LEASE_LINE + LOOPS)
    assert result.returncode == 1
    assert result.stderr == (
        "ci-lab worker: lease call failed, retrying in 1s: URLError()\n"
        "the worker made no lease call or left its work root holding: locked manifest.json trees \n"
    )


@pytest.mark.feature("lab-worker-empties-a-root-it-does-not-own")
def test_the_start_refuses_a_worker_that_does_not_exit_zero_on_sigterm(tmp_path: Path) -> None:
    result, _ = _start(tmp_path, EMPTIES + LEASE_LINE + "exec sleep 60\n")
    assert result.returncode == 143


@pytest.mark.feature("lab-worker-empties-a-root-it-does-not-own")
def test_the_start_refuses_a_worker_that_empties_its_root_but_never_calls_for_a_lease(tmp_path: Path) -> None:
    result, _ = _start(tmp_path, EMPTIES + LOOPS, polls=4)
    assert result.returncode == 1
    assert result.stderr == "the worker made no lease call or left its work root holding: runs venvs \n"


@pytest.mark.feature("lab-worker-empties-a-root-it-does-not-own")
def test_the_start_refuses_a_worker_that_does_not_exit_after_sigterm(tmp_path: Path) -> None:
    result, _ = _start(tmp_path, "trap '' TERM\n" + EMPTIES + LEASE_LINE + LOOPS, polls=4)
    assert result.returncode == 1
    assert result.stderr == "the worker did not exit after SIGTERM\n"


def test_the_start_waits_two_minutes_for_the_lease_call_and_for_the_exit_unless_told_otherwise(
    tmp_path: Path,
) -> None:
    assert _smoke(tmp_path, "worker:candidate", "ab12").returncode == 0
    start = (tmp_path / "docker.stdin").read_text().split("set -euo pipefail\n")[2]
    assert 'polls="${SMOKE_POLLS:-240}"\n' in start
    assert start.count('for _ in $(seq "$polls"); do\n') == 2
    assert start.count("  sleep 0.5\n") == 2
    assert "SMOKE_POLLS" not in START_RUN


def test_the_workflow_builds_on_dev_pushes_to_its_inputs_a_daily_refresh_and_dispatch() -> None:
    on = _workflow()[True]
    assert on["push"]["branches"] == ["dev", "diffcheck/ci-lab-image-*"]
    assert {
        "docker/ci-lab/**",
        ".github/jobs/ci-lab-image/**",
        ".github/workflows/ci-lab-image.yml",
        ".github/test-requirements.lock",
    } <= set(on["push"]["paths"])
    assert on["schedule"] == [{"cron": "47 14 * * *"}]
    assert "workflow_dispatch" in on


@pytest.mark.feature("lab-env-carries-brain-package")
def test_a_brain_lock_change_builds_the_lab_image() -> None:
    assert "scripts/packaging/brain.lock" in _workflow()[True]["push"]["paths"]


@pytest.mark.feature("lab-env-carries-brain-package")
def test_the_brain_cache_is_built_by_the_uv_the_worker_runs() -> None:
    install = next(
        line.strip() for line in DOCKERFILE.read_text().splitlines() if "--cache-dir /opt/ci-lab/brain-cache" in line
    )
    assert install.startswith("/opt/agentihooks-venv/bin/uv pip install ")
    assert "--reinstall-package agentibrain" in install


def test_a_dev_push_builds_on_its_own_group_and_every_other_run_queues_on_a_shared_lane() -> None:
    workflow = _workflow()
    dev = "github.event_name == 'push' && github.ref == 'refs/heads/dev'"
    assert workflow["concurrency"]["group"].startswith(f"${{{{ {dev} && format('ci-lab-image-{{0}}', github.ref) || ")
    assert workflow["concurrency"]["queue"] == f"${{{{ {dev} && 'single' || 'max' }}}}"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert ci_branch_lanes.problems(workflow) == []


def test_the_daily_refresh_rebuilds_on_dev() -> None:
    refresh = _workflow()["jobs"]["refresh"]
    assert refresh["if"] == "github.event_name == 'schedule'"
    assert refresh["permissions"] == {"actions": "write", "contents": "read"}
    (step,) = refresh["steps"]
    assert step["run"] == 'gh workflow run ci-lab-image.yml --repo "$GITHUB_REPOSITORY" --ref dev'


def test_the_image_job_smokes_the_candidate_before_it_publishes_dev_and_the_short_sha(tmp_path: Path) -> None:
    job = _workflow()["jobs"]["image"]
    assert job["if"] == "github.event_name != 'schedule'"
    assert job["permissions"] == {"contents": "read", "packages": "write"}
    checkout, export, guard, login, build, smoke, publish, release = job["steps"]
    exported = tmp_path / "env"
    environ = {**os.environ, "GITHUB_ENV": str(exported), "GITHUB_SHA": "123456789abcdef"}
    subprocess.run(["bash", "-e", "-c", export["run"]], env=environ, check=True)
    assert exported.read_text().splitlines() == [
        f"IMAGE={IMAGE}",
        "CANDIDATE=agentihooks-ci-lab-worker-candidate:123456789abcdef",
    ]
    assert checkout == {
        "uses": "actions/checkout@v4",
        "with": {"persist-credentials": False},
    }
    assert guard["if"] == release["if"] == "github.event_name == 'release'"
    assert login["uses"] == "docker/login-action@v3"
    assert '--file docker/ci-lab/Dockerfile --tag "$CANDIDATE" .' in build["run"]
    assert smoke["run"] == f'bash docker/ci-lab/smoke.sh "$CANDIDATE" "$({VENV_DIGEST})"'
    assert "if" not in smoke
    assert publish["if"] == "github.ref == 'refs/heads/dev'"
    env = {**_fake_docker(tmp_path), "IMAGE": IMAGE, "CANDIDATE": "candidate", "GITHUB_SHA": "123456789abcdef"}
    subprocess.run(["bash", "-e", "-c", publish["run"]], env=env, check=True)
    assert (tmp_path / "docker.log").read_text().splitlines() == [
        f"tag candidate {IMAGE}:dev-1234567",
        f"push {IMAGE}:dev-1234567",
        f"tag candidate {IMAGE}:dev",
        f"push {IMAGE}:dev",
    ]


def test_a_release_publishes_the_qualified_candidate_before_the_release_script_moves_its_tags(tmp_path: Path) -> None:
    job = _workflow()["jobs"]["image"]
    release = job["steps"][-1]
    assert release["if"] == "github.event_name == 'release'"
    assert release["env"] == {"RELEASE": "${{ github.event.release.tag_name }}"}
    script = tmp_path / "docker/swarm-node/release.sh"
    script.parent.mkdir(parents=True)
    script.write_text('printf "release.sh %s\\n" "$*" >> "$DOCKER_LOG"\n')
    env = {
        **_fake_docker(tmp_path),
        "IMAGE": IMAGE,
        "CANDIDATE": "candidate",
        "GITHUB_SHA": "123456789abcdef",
        "RELEASE": "v2.17.1071",
    }
    subprocess.run(["bash", "-e", "-c", release["run"]], env=env, cwd=tmp_path, check=True)
    assert (tmp_path / "docker.log").read_text().splitlines() == [
        f"tag candidate {IMAGE}:sha-123456789abcdef",
        f"push {IMAGE}:sha-123456789abcdef",
        f"release.sh {IMAGE} v2.17.1071 123456789abcdef",
    ]


def test_every_lab_image_job_calls_the_protected_executor_on_its_class_pool() -> None:
    table = json.loads((ROOT / ci_runner_classes.TABLE).read_text())
    assert [key for key in table if key.startswith("ci-lab-image.yml/")] == []
    jobs = _workflow()["jobs"]
    assert {name: job["with"]["pool"] for name, job in jobs.items()} == {"refresh": "light", "image": "standard"}
    assert {job["uses"] for job in jobs.values()} == {ci_runner_trust.EXECUTOR_CALL}
