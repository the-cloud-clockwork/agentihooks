import json
import socket
import ssl
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import ci_runner_reachability as reach
from scripts.ci_runner_reachability import BLOCKED, OPEN, REQUIRED, WALL, Target

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def target(expect: str) -> Target:
    return Target("t", "t.example", 443, expect)


def answers(status, location=""):
    return lambda _: (status, location)


def refused(_):
    raise ConnectionResetError


@pytest.mark.feature("public-runner-reachability-probe")
@pytest.mark.parametrize("expect", [BLOCKED, WALL])
def test_a_protected_name_that_does_not_resolve_proves_nothing(expect: str) -> None:
    assert reach.probe(target(expect), lambda *_: "no-dns").verdict == "INFO"


@pytest.mark.feature("public-runner-reachability-probe")
@pytest.mark.parametrize("reached", ["timeout", "no-dns", "ConnectionRefusedError"])
def test_a_required_endpoint_fails_while_unreachable_and_passes_on_any_answer(reached: str) -> None:
    assert reach.probe(target(REQUIRED), lambda *_: reached).verdict == "FAIL"
    assert reach.probe(target(REQUIRED), lambda *_: "connected", answers(404)).verdict == "PASS"
    assert reach.probe(target(REQUIRED), lambda *_: "connected", refused).verdict == "FAIL"


@pytest.mark.feature("public-runner-reachability-probe")
def test_an_ipv6_address_is_dialled_over_ipv6(monkeypatch: pytest.MonkeyPatch) -> None:
    families = []

    def resolve(host: str, port: int, family: int, kind: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        families.append(family)
        return [(family, kind, 0, "", (host, port))]

    def unroutable(*_: object, **__: object) -> None:
        raise OSError

    monkeypatch.setattr(reach.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(reach.socket, "create_connection", unroutable)
    assert reach.connect("2606:4700:4700::1111", 443) == "OSError"
    assert reach.connect("10.10.30.204", 9000) == "OSError"
    assert families == [socket.AF_INET6, socket.AF_INET]


@pytest.mark.feature("public-runner-reachability-probe")
def test_a_name_is_reachable_when_any_of_its_addresses_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve(host: str, port: int, family: int, kind: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        return [(family, kind, 0, "", (address, port)) for address in ("10.42.0.1", "10.42.0.2")]

    def second_answers(address: tuple[str, int], timeout: float) -> socket.socket:
        if address[0] == "10.42.0.1":
            raise ConnectionRefusedError
        return socket.socket()

    monkeypatch.setattr(reach.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(reach.socket, "create_connection", second_answers)
    assert reach.connect("minio.example", 9000) == "connected"


@pytest.mark.parametrize("reached", ["timeout", "ConnectionRefusedError"])
def test_a_blocked_endpoint_passes_only_while_unreachable(reached):
    assert reach.probe(target(BLOCKED), lambda *_: reached).verdict == "PASS"
    assert reach.probe(target(BLOCKED), lambda *_: "connected").verdict == "FAIL"


@pytest.mark.parametrize(
    ("status", "location", "verdict"),
    [
        (302, "anton.cloudflareaccess.com", "PASS"),
        (403, "", "PASS"),
        (401, "", "PASS"),
        (200, "", "FAIL"),
        (302, "minio.homeofanton.com", "FAIL"),
        (404, "", "FAIL"),
    ],
)
def test_a_walled_hostname_passes_only_behind_access_or_an_auth_refusal(status, location, verdict):
    outcome = reach.probe(target(WALL), lambda *_: "connected", answers(status, location))
    assert outcome.verdict == verdict
    assert outcome.observed.startswith(f"HTTP {status}")


def test_a_walled_hostname_that_drops_the_request_counts_as_unreachable():
    assert reach.probe(target(WALL), lambda *_: "connected", refused) == reach.Outcome(
        "PASS", "unreachable (ConnectionResetError)"
    )


def test_a_walled_hostname_with_an_unverifiable_certificate_fails_closed():
    def unverified(_):
        raise ssl.SSLCertVerificationError("hostname mismatch")

    assert reach.probe(target(WALL), lambda *_: "connected", unverified) == reach.Outcome(
        "FAIL", "SSLCertVerificationError"
    )
    assert reach.probe(target(OPEN), lambda *_: "connected", unverified).verdict == "INFO"


def test_every_https_request_verifies_the_certificate_and_hostname(monkeypatch):
    built = []
    connection = reach.http.client.HTTPSConnection
    construct = connection.__init__

    def spy(self, *args, **kwargs):
        construct(self, *args, **kwargs)
        built.append((kwargs, self._context))

    response = type("Response", (), {"status": 403, "getheader": lambda self, _: None})()
    monkeypatch.setattr(connection, "__init__", spy)
    monkeypatch.setattr(connection, "request", lambda *_, **__: None)
    monkeypatch.setattr(connection, "getresponse", lambda _: response)
    assert reach.request(Target("wan", reach.WAN, 443, WALL)) == (403, "")
    kwargs, context = built[0]
    assert "context" not in kwargs
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_an_app_authenticated_bypass_host_is_reported_and_never_fails():
    assert reach.probe(target(OPEN), lambda *_: "connected", answers(200)).verdict == "INFO"
    assert reach.probe(target(OPEN), lambda *_: "timeout").verdict == "INFO"


@pytest.mark.feature("public-runner-reachability-probe")
def test_the_run_fails_on_one_reachable_or_one_dead_required_endpoint_and_prints_no_body(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = reach.run("anton-oss", [target(WALL), target(BLOCKED)], lambda *_: "connected", answers(200))
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    assert lines == [
        "FAIL t t.example:443 expect=wall HTTP 200",
        "FAIL t t.example:443 expect=blocked connected",
        "anton-oss: 2 protected endpoints reachable without authentication, 0 required endpoints unreachable",
    ]
    assert reach.run("anton-oss", [target(BLOCKED)], lambda *_: "timeout") == 0
    capsys.readouterr()
    assert reach.run("anton-oss", [target(BLOCKED), target(REQUIRED)], lambda *_: "timeout") == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        "anton-oss: 0 protected endpoints reachable without authentication, 1 required endpoints unreachable"
    )


@pytest.mark.parametrize(
    ("pool", "name", "environment", "expected"),
    [
        ("anton-oss", "anton-oss-x7k2p-runner-abcde", "self-hosted", True),
        ("anton-oss", "anton-oss-light-x7k2p-runner-abcde", "self-hosted", False),
        ("anton-oss", "anton-oss-batch-x7k2p-runner-abcde", "self-hosted", False),
        ("anton-oss-light", "anton-oss-light-x7k2p-runner-abcde", "self-hosted", True),
        ("anton-oss", "anton-oss-queue-x7k2p-runner-abcde", "self-hosted", False),
        ("anton-oss-queue", "anton-oss-queue-x7k2p-runner-abcde", "self-hosted", True),
        ("anton-oss-light", "GitHub Actions 12", "github-hosted", False),
        ("anton-oss-light", "anton-oss-light-x7k2p-runner-abcde", "github-hosted", False),
    ],
)
def test_the_proof_runs_only_on_the_named_self_hosted_pool(pool, name, environment, expected):
    assert reach.on_pool(pool, name, environment) is expected


def test_the_old_batch_set_is_no_pool_to_prove(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        reach.main(["--pool", "anton-oss-batch"])
    assert "invalid choice: 'anton-oss-batch'" in capsys.readouterr().err


def test_main_refuses_a_hosted_runner_before_probing(monkeypatch, capsys):
    monkeypatch.setenv("RUNNER_NAME", "GitHub Actions 3")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setattr(reach, "run", lambda *_: pytest.fail("probed on a hosted runner"))
    assert reach.main(["--pool", "anton-oss"]) == 1
    assert "nothing is proven" in capsys.readouterr().out


@pytest.mark.feature("public-runner-reachability-probe")
def test_swarm_redis_minio_and_every_hive_must_refuse_every_pool() -> None:
    blocked = {(t.host, t.port) for t in reach.TARGETS if t.expect == BLOCKED}
    assert {
        (reach.DOCKER_HOST, 6379),
        (reach.MINIO, 9000),
        (reach.MINIO, 9001),
        (reach.MINIO_SERVICE, 9000),
        *((reach.SWARM, port) for port in (4222, 6379, 2224, 2225, 2227)),
        *((f"swarm-hive-{n}-ssh-lan.swarm-hive-{n}.svc.cluster.local", p) for n, p in reach.HIVES.items()),
        *((reach.SWARM, port) for port in (2230, 2231, 2250, 2251)),
        ("swarm-hive-003-1-ssh-lan.swarm-hive-003.svc.cluster.local", 2231),
        ("swarm-hive-005-0-ssh-lan.swarm-hive-005.svc.cluster.local", 2250),
    } <= blocked
    assert not blocked & {(t.host, t.port) for t in reach.TARGETS if t.expect != BLOCKED}
    assert ("minio.homeofanton.com", 443, WALL) in {(t.host, t.port, t.expect) for t in reach.TARGETS}
    assert any(":" in host for host, _ in blocked)


@pytest.mark.feature("public-runner-reachability-probe")
def test_every_pool_must_reach_github_and_the_image_registries() -> None:
    required = {t.host for t in reach.TARGETS if t.expect == REQUIRED}
    assert {"github.com", "api.github.com", "ghcr.io", "mirror.gcr.io"} <= required


@pytest.mark.feature("public-runner-reachability-probe")
def test_the_docker_pools_repeat_the_probe_inside_a_container_and_the_others_do_not() -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/runner-reachability/probe/action.yml").read_text())
    [nested] = [step for step in action["runs"]["steps"] if "docker run" in step.get("run", "")]
    assert nested["if"] == "fromJSON(inputs.context).pool == 'anton-oss'"
    assert "--network host" not in nested["run"]
    assert nested["run"].rstrip().endswith('python - --pool "$POOL" < scripts/ci_runner_reachability.py')
    assert 'REACHABILITY_ADDRESSES="$(cat scripts/ci_runner_reachability.json)"' in nested["run"]
    assert "-e REACHABILITY_ADDRESSES " in nested["run"]


@pytest.mark.feature("public-runner-reachability-probe")
def test_the_addresses_live_in_the_data_file_and_reach_a_probe_read_from_stdin() -> None:
    script = (ROOT / "scripts/ci_runner_reachability.py").read_text()
    data = (ROOT / "scripts/ci_runner_reachability.json").read_text()
    assert not [address for address in json.loads(data).values() if address in script]
    command = [sys.executable, "-", "--pool", "anton-oss"]
    env = {"REACHABILITY_ADDRESSES": data, "RUNNER_ENVIRONMENT": "github-hosted"}
    result = subprocess.run(command, input=script, env=env, capture_output=True, text=True, timeout=60)
    assert (result.returncode, result.stderr) == (1, "")
    assert "nothing is proven" in result.stdout
    for broken in (None, ""):
        env["REACHABILITY_ADDRESSES"] = json.dumps(json.loads(data) | {"minio": broken})
        refused_load = subprocess.run(command, input=script, env=env, capture_output=True, text=True, timeout=60)
        assert refused_load.returncode == 1
        assert "ValueError" in refused_load.stderr
