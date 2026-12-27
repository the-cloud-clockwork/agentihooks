import subprocess
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "deploy/helm/agentihooks-swarm/ci/kind-smoke.sh").read_text()


def _at(text: str) -> int:
    assert text in SCRIPT, text
    return SCRIPT.index(text)


@pytest.mark.feature("kind-redis-proof-after-load")
def test_chart_install_waits_only_for_the_images_it_runs():
    job = _at('wait "$build"\n(\n')
    started = _at("terminal=$!\n")
    background = SCRIPT[job:started]
    assert 'bash scripts/packaging/swarm-image-clients.sh "$image"' in background
    assert '-t "$terminal_image"' in background
    assert 'flock "$load_lock" kind load docker-image "$terminal_image" --name "$cluster"' in background
    main_load = _at('flock "$load_lock" kind load docker-image "$image" "$bundle_image" --name "$cluster"')
    install = _at('helm install "$release"')
    terminal_wait = _at('wait "$terminal"\nif ! bash "$chart/ci/store-readiness-proof.sh" "$release"; then\n')
    attach = _at('bash "$chart/ci/terminal-attach-proof.sh" "$terminal_image"')
    assert job < started < main_load < install < terminal_wait < attach
    assert SCRIPT.count('wait "$terminal"\n') == 1


@pytest.mark.feature("stack-starts-on-records")
def test_the_old_volume_proof_runs_beside_the_install_and_the_job_ends_only_after_it() -> None:
    loaded = _at('flock "$load_lock" kind load docker-image "$image" "$bundle_image" --name "$cluster"')
    started = _at('bash "$chart/ci/old-volume-proof.sh" &\nold_volume=$!\n')
    ended = _at('wait "$old_volume"\nprintf \'Helm chart kind proof passed')
    assert loaded < started < _at('helm install "$release"') < ended


def _redis_step(tmp_path: Path, load: int = 0, proof: int = 0) -> tuple[int, list[str]]:
    """Runs the script from the chart test to the end of the Redis proof against stand ins: a terminal image load that
    ends late with status ``load`` and a Redis proof that ends with status ``proof``; returns the shell's exit status
    and the steps in the order they ran."""
    step = SCRIPT[_at('helm test "$release"') : _at('ca_dir="$(mktemp -d)"\n(\n')]
    steps = tmp_path / "steps"
    chart = tmp_path / "ci"
    chart.mkdir()
    (chart / "store-readiness-proof.sh").write_text(f'echo "redis proof $1" >> "{steps}"\nexit {proof}\n')
    for name in ("helm", "kubectl"):
        fake = tmp_path / name
        fake.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{steps}"\n')
        fake.chmod(0o755)
    background = f'(sleep 0.5; echo "load ended" >> "{steps}"; exit {load}) &\nterminal=$!\n'
    status = subprocess.run(
        ["bash", "-c", f'set -euo pipefail\nrelease=swarm\nchart="{tmp_path}"\n{background}{step}'],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        timeout=20,
    ).returncode
    return status, steps.read_text().splitlines()


@pytest.mark.feature("kind-redis-proof-after-load")
def test_the_redis_proof_starts_only_after_the_terminal_image_load_ended(tmp_path: Path) -> None:
    status, steps = _redis_step(tmp_path)
    assert status == 0
    assert steps == ["helm test swarm --logs --timeout 2m", "load ended", "redis proof swarm"]


@pytest.mark.feature("kind-redis-proof-after-load")
def test_a_failed_terminal_image_load_ends_the_job_before_the_redis_proof(tmp_path: Path) -> None:
    status, steps = _redis_step(tmp_path, load=3)
    assert status == 3
    assert steps[-1] == "load ended"


@pytest.mark.feature("kind-redis-proof-after-load")
def test_a_failed_redis_proof_prints_the_pod_events_with_their_times_and_ends_the_job(tmp_path: Path) -> None:
    status, steps = _redis_step(tmp_path, proof=1)
    assert status == 1
    assert steps[-2] == "redis proof swarm"
    assert steps[-1].startswith("kubectl get events --field-selector involvedObject.name=swarm-nats-0 ")
    assert "LAST:.lastTimestamp" in steps[-1]


def test_kind_proof_cleanup_waits_for_the_terminal_image_job():
    start = _at("finish() {")
    finish = SCRIPT[start : SCRIPT.index("\n}\n", start)]
    assert finish.index('wait "$terminal" || true') < finish.index('rm -f "$load_lock"')
    assert SCRIPT.count('load_lock="$(mktemp)"\n') == 1
    assert 'load_lock="$(mktemp)"\ntrap finish EXIT\n' in SCRIPT


@pytest.fixture
def cache(tmp_path):
    folder = tmp_path / "kind-layers"
    folder.mkdir()
    return folder


def _builds(cache, env, present=()):
    """The export and Docker builds of the fixture image, as argument lists, then what the cache holds."""
    start = _at("build_with_layers() {")
    functions = SCRIPT[start : SCRIPT.index("\n}\n", SCRIPT.index("keep_layers() {")) + 3]
    for name in present:
        (cache / name).mkdir()
    stand_ins = (
        'bash() { echo "export ${*:2}"; mkdir "$KIND_LAYER_CACHE/swarm.next"; }\ndocker() { echo "docker $*"; }\n'
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail\n{functions}\n{stand_ins}build_with_layers swarm tag .\nkeep_layers swarm\nls {cache}",
        ],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.splitlines()


@pytest.mark.parametrize(
    ("hit", "present", "export", "source"),
    [
        ("true", ("swarm",), None, "swarm"),
        ("false", ("swarm",), "--cache-from type=local,src={cache}/swarm ", "swarm.next"),
        ("", (), "", "swarm.next"),
    ],
    ids=["hit-reads-only", "miss-reads-and-writes", "cold-writes-only"],
)
def test_fixture_builds_read_the_restored_layers_and_write_only_on_a_miss(cache, hit, present, export, source):
    env = {"KIND_LAYER_CACHE": str(cache), "KIND_LAYER_CACHE_HIT": hit}
    exported = (
        []
        if export is None
        else [f"export type=local,dest={cache}/swarm.next,mode=max -q {export.format(cache=cache)}."]
    )
    loaded = f"docker build -q --pull -t tag --cache-from type=local,src={cache}/{source} ."
    assert _builds(cache, env, present) == [*exported, loaded, "complete", "swarm"]


def test_a_new_layer_export_replaces_the_restored_one(cache):
    (cache / "swarm").mkdir()
    (cache / "swarm" / "stale").touch()
    _builds(cache, {"KIND_LAYER_CACHE": str(cache), "KIND_LAYER_CACHE_HIT": "false"})
    assert sorted(path.name for path in cache.iterdir()) == ["complete", "swarm"]
    assert not (cache / "swarm" / "stale").exists()


def test_a_restored_completion_mark_is_cleared_before_any_step_can_fail():
    clear = _at(
        'if [[ -n ${KIND_LAYER_CACHE:-} ]]; then\n  mkdir -p "$KIND_LAYER_CACHE"\n  rm -f "$KIND_LAYER_CACHE/complete"\nfi\n'
    )
    assert (
        clear < _at("python3 tests/kind_request.py") < _at("pull-runtime-image.sh") < _at("keep_layers swarm terminal")
    )
    assert SCRIPT.count('rm -f "$KIND_LAYER_CACHE/complete"') == 1


def test_fixture_builds_without_a_layer_cache_pass_no_cache_flags(cache):
    assert _builds(cache, {}) == ["docker build -q --pull -t tag ."]


def test_every_fixture_build_stage_takes_the_layer_flags():
    assert 'build_with_layers terminal "$packages_image" --build-arg IMAGE="$image" --target packages' in SCRIPT
    assert 'build_with_layers swarm "$image" .' in SCRIPT
    assert _at('wait "$packages"\n  keep_layers swarm terminal\n') < _at("build=$!\n")


def test_the_terminal_image_takes_its_packages_from_the_image_built_with_the_layers():
    assert '--build-context "packages=docker-image://$packages_image" --build-arg IMAGE="$image"' in SCRIPT
    dockerfile = (ROOT / "deploy/helm/agentihooks-swarm/ci/terminal-worker.Dockerfile").read_text()
    assert " AS packages\n" in dockerfile and "COPY --from=packages " in dockerfile


def test_the_layer_export_uses_and_removes_a_builder_of_its_own(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text('#!/usr/bin/env bash\necho "$*" >> "$LOG"\n[[ "$2" != build ]] || exit 7\n')
    docker.chmod(0o755)
    log = tmp_path / "log"
    result = subprocess.run(
        [
            "bash",
            ROOT / "scripts/packaging/export-build-layers.sh",
            "type=local,dest=out,mode=max",
            "--target",
            "x",
            ".",
        ],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "LOG": str(log)},
    )
    assert result.returncode == 7
    create, build, remove = log.read_text().splitlines()
    name = create.split()[3]
    assert create.startswith(f"buildx create --name {name} --driver docker-container ")
    assert " image=mirror.gcr.io/moby/buildkit:v" in create
    assert build == f"buildx build --builder {name} --cache-to type=local,dest=out,mode=max --target x ."
    assert remove == f"buildx rm {name}"


def test_the_kind_job_restores_and_saves_the_layers_it_builds_with():
    workflow = yaml.safe_load((ROOT / ".github/workflows/helm-kind.yml").read_text())
    steps = {step.get("id") or step.get("name"): step for step in workflow["jobs"]["kind"]["steps"]}
    smoke_name = "Lint, install and prove the chart in kind"
    restore, smoke, save = steps["layers"], steps[smoke_name], steps["Save the fixture image layers"]
    assert restore["uses"] == "actions/cache/restore@v4"
    assert save["uses"] == "actions/cache/save@v4"
    assert restore["with"]["path"] == save["with"]["path"] == smoke["env"]["KIND_LAYER_CACHE"]
    assert smoke["env"]["KIND_LAYER_CACHE_HIT"] == "${{ steps.layers.outputs.cache-hit }}"
    assert save["with"]["key"] == "${{ steps.layers.outputs.cache-primary-key }}"
    exported = steps["exported"]
    assert exported["if"] == "always() && steps.key.outputs.hit != 'true' && steps.layers.outputs.cache-hit != 'true'"
    assert "$RUNNER_TEMP/kind-layers/complete" in exported["run"]
    assert restore["with"]["path"] == "${{ runner.temp }}/kind-layers"
    assert save["if"] == "always() && steps.key.outputs.hit != 'true' && steps.exported.outputs.complete == 'true'"
    order = list(steps)
    assert order.index("layers") < order.index(smoke_name) < order.index("exported")
    assert order.index("exported") < order.index("Save the fixture image layers")
    sources = (
        "Dockerfile",
        "pyproject.toml",
        "README.md",
        "docker/swarm/requirements.lock",
        "docker/swarm-node/versions.lock",
        "docker/swarm-node/requirements.lock",
        "scripts/swarm_v2/worker_image.py",
        "deploy/helm/agentihooks-swarm/ci/terminal-worker.Dockerfile",
    )
    assert restore["with"]["key"] == f"kind-pulled-layers-${{{{ hashFiles({', '.join(map(repr, sources))}) }}}}"


def test_requirements_layer_depends_on_the_lock_alone():
    stage = (ROOT / "Dockerfile").read_text()
    stage = stage[: stage.index("COPY hooks/ hooks/")]
    assert any(
        command in stage
        for command in (
            "COPY docker/swarm/requirements.lock ./\nRUN python -m venv /opt/venv",
            "COPY docker/swarm/requirements.lock ./\nRUN --mount=type=cache,target=/root/.cache/uv \\\n"
            "    uv venv /opt/venv && uv pip install --python /opt/venv/bin/python "
            "--compile-bytecode --require-hashes -r requirements.lock",
        )
    )
    assert stage.index("-r requirements.lock") < stage.index("COPY pyproject.toml README.md ./")


def test_controller_setup_runs_beside_the_lease_proof_and_finishes_before_the_upgrade():
    start = _at('ca_dir="$(mktemp -d)"\n(\n')
    started = _at("prep=$!\n")
    background = SCRIPT[start:started]
    for step in (
        "kubectl create secret generic swarm-launch-signing",
        "kubectl create serviceaccount swarm-controller",
        "kubectl create configmap swarm-pod-policy",
        "kubectl create secret generic swarm-terminal-attach-ca",
    ):
        assert step in background
        assert SCRIPT.count(step) == 1
    order = [
        'helm test "$release"',
        'ca_dir="$(mktemp -d)"\n(\n',
        "prep=$!\n",
        "registered, no lease bound",
        "pkill -STOP",
        'if ! wait "$prep"; then',
        'fi\nhelm upgrade "$release"',
    ]
    assert [_at(text) for text in order] == sorted(_at(text) for text in order)


def test_one_exec_waits_for_the_lease_and_its_renewal() -> None:
    watch = SCRIPT[_at("python - <<'LEASE' &\nimport dataclasses") : _at("pkill -STOP")]
    assert "controller lease: " in watch
    assert "controller lease renewed: " in watch
    assert 'held["expires_at"] > first["expires_at"]' in watch
    assert "sleep 1" not in watch
    assert "current = lease.current(connect(), slug)\n        except Exception:\n            current = None" in watch


def _lease_watch(tmp_path: Path, kubectl: str, lease: str) -> tuple[int, str, float]:
    """Runs the kind proof's controller restart watch against a fake kubectl whose body is ``kubectl``, with the
    background command ``lease`` standing in for the lease exec; returns the shell's exit status, its error output
    and the seconds until it returned."""
    watch = SCRIPT[_at("lease_wait=$!\n") : _at('wait "$lease_wait"\n') + len('wait "$lease_wait"\n')]
    fake = tmp_path / "kubectl"
    fake.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{tmp_path}/calls"\n{kubectl}\n')
    fake.chmod(0o755)
    errors = tmp_path / "errors"
    started = time.monotonic()
    with errors.open("w") as sink:
        status = subprocess.run(
            ["bash", "-c", f"set -euo pipefail\ncontroller=(-l controller)\n{lease} &\n{watch}"],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            stdout=subprocess.DEVNULL,
            stderr=sink,
            timeout=20,
        ).returncode
    return status, errors.read_text(), time.monotonic() - started


@pytest.mark.wall_clock
def test_the_first_controller_restart_ends_the_lease_wait_at_once(tmp_path: Path) -> None:
    status, errors, seconds = _lease_watch(tmp_path, "echo 1", "sleep 60")
    assert status == 143
    assert seconds < 10
    assert "the controller restarted 1 times while the proof waited for its lease" in errors
    assert (tmp_path / "calls").read_text() == (
        "get pods -l controller --field-selector=status.phase=Running "
        "-o jsonpath={.items[0].status.containerStatuses[0].restartCount}\n"
    )


@pytest.mark.parametrize("kubectl", ["echo 0", "exit 1"])
def test_the_lease_wait_keeps_its_own_verdict_until_the_controller_restarts(tmp_path: Path, kubectl: str) -> None:
    status, errors, _ = _lease_watch(tmp_path, kubectl, "bash -c 'sleep 0.3; exit 3'")
    assert status == 3
    assert "restarted" not in errors


@pytest.mark.wall_clock
def test_the_proof_moves_on_when_the_lease_exec_ends_without_waiting_for_a_restart_read(tmp_path: Path) -> None:
    status, errors, seconds = _lease_watch(tmp_path, "sleep 10; echo 0", "sleep 0.2")
    assert status == 0
    assert seconds < 5
    assert "restarted" not in errors


def test_every_controller_probe_still_runs_and_fails_the_proof() -> None:
    probes = SCRIPT[
        _at("for probe in startup liveness readiness; do") : _at(
            'kubectl wait pod "${controller[@]}" --for=condition=Ready'
        )
    ]
    assert probes.count("for probe in startup liveness readiness; do") == 1
    assert "${probe}Probe.httpGet.path" in probes
    assert "${probe}Probe.httpGet.port" in probes
    assert "${probe}Probe.httpGet.httpHeaders[0].value" in probes
    failed = probes.index('if [[ $wired != "$want" || $port != api || $host != 127.0.0.1:8780 ]]; then')
    assert failed < probes.index("exit 1", failed)
    assert (
        'kubectl exec "deployment/$release-controller" -c controller -- env PROBE_URL="http://127.0.0.1:8780$wired"'
        in probes
    )
    assert "urllib.request.urlopen(request, timeout=8)" in probes
    assert probes.index("urllib.request.urlopen") < probes.index("HTTP probe passed")
