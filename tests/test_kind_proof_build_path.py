import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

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


def test_the_fixture_images_are_built_without_a_layer_cache():
    assert 'docker build -q --build-arg IMAGE="$image" --target packages' in SCRIPT
    assert 'docker build -q -t "$image" .' in SCRIPT
    assert "--cache-" not in SCRIPT
    steps = yaml.safe_load((ROOT / ".github/workflows/helm-kind.yml").read_text())["jobs"]["kind"]["steps"]
    assert not [step for step in steps if str(step.get("uses", "")).startswith("actions/cache")]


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


@pytest.mark.feature("kind-drain-message-server-ready")
@pytest.mark.parametrize(
    "failures, response, ready", [(2, b"INFO ", True), (1000, b"INFO ", False), (0, b"OTHER", False)]
)
def test_drain_waits_for_a_service_answer_before_store_use(
    monkeypatch: pytest.MonkeyPatch, failures: int, response: bytes, ready: bool
) -> None:
    script = (ROOT / "deploy/helm/agentihooks-swarm/ci/hive-drain-proof.sh").read_text()
    start = script.index('if ! timeout 65s kubectl exec -i "$ledger_pod" -- python - "$bus"')
    end = script.index("\nNATS\n", start)
    assert start < script.index('in_store "from scripts.swarm.store import SwarmConfig')
    assert "the message server of the drain proof never answered" in script[end:]
    probe = script[script.index("\n", start) + 1 : end]
    clock = [0.0]
    calls: list[tuple[str, int]] = []
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.recv.return_value = response

    def connect(address: tuple[str, int], timeout: float) -> MagicMock:
        assert 0 < timeout <= 1
        calls.append(address)
        if len(calls) <= failures:
            raise OSError("the service has no route yet")
        return connection

    def sleep(seconds: float) -> None:
        assert 0 < seconds <= 1
        clock[0] += seconds

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(sys, "argv", ["-", "kind-drain-nats"])
    if ready:
        exec(compile(probe, "<drain readiness>", "exec"), {})
        assert len(calls) == failures + 1
        assert clock[0] < 60
    else:
        with pytest.raises(SystemExit) as stopped:
            exec(compile(probe, "<drain readiness>", "exec"), {})
        assert stopped.value.code != 0
        assert 60 <= clock[0] <= 61
    assert set(calls) == {("kind-drain-nats", 4222)}


@pytest.mark.feature("kind-drain-message-server-ready")
def test_kind_prints_the_actual_background_drain_failure(tmp_path: Path) -> None:
    launch = SCRIPT[_at('bash "$chart/ci/hive-drain-proof.sh"') : _at("drain_proof=$!") + len("drain_proof=$!")]
    start = _at('if ! wait "$drain_proof"; then')
    wait = SCRIPT[start : SCRIPT.index("\nfi", start) + len("\nfi")]
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci/hive-drain-proof.sh").write_text(
        "echo 'the message server of the drain proof never answered' >&2\nexit 7\n"
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail\nchart="{tmp_path}"\nca_dir="{tmp_path}"\nimage=fixture\nrelease=fixture\n{launch}\n{wait}',
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert result.stderr.splitlines()[-1] == "the message server of the drain proof never answered"
    assert "a rolled hive did not wait" not in result.stderr
