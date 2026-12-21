import ssl

import pytest

from scripts import ci_runner_reachability as reach
from scripts.ci_runner_reachability import BLOCKED, OPEN, S3_DENIED, WALL, Target

pytestmark = pytest.mark.unit


def target(expect, pools=reach.POOLS):
    return Target("t", "t.example", 443, expect, pools)


def answers(status, location=""):
    return lambda _: (status, location)


def refused(_):
    raise ConnectionResetError


@pytest.mark.parametrize("reached", ["timeout", "no-dns", "ConnectionRefusedError"])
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


def test_the_light_lab_store_passes_only_when_anonymous_s3_is_refused():
    assert reach.probe(target(S3_DENIED), lambda *_: "connected", answers(403)).verdict == "PASS"
    assert reach.probe(target(S3_DENIED), lambda *_: "connected", answers(200)).verdict == "FAIL"


def test_an_app_authenticated_bypass_host_is_reported_and_never_fails():
    assert reach.probe(target(OPEN), lambda *_: "connected", answers(200)).verdict == "INFO"
    assert reach.probe(target(OPEN), lambda *_: "timeout").verdict == "INFO"


def test_the_run_skips_other_pools_targets_fails_on_one_reachable_and_prints_no_body(capsys):
    targets = [target(BLOCKED, ("anton-oss-light",)), target(WALL), target(BLOCKED)]
    code = reach.run("anton-oss", targets, lambda *_: "connected", answers(200))
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    assert lines == [
        "FAIL t t.example:443 expect=wall HTTP 200",
        "FAIL t t.example:443 expect=blocked connected",
        "anton-oss: 2 protected endpoints reachable without authentication",
    ]
    assert reach.run("anton-oss", [target(BLOCKED)], lambda *_: "timeout") == 0


@pytest.mark.parametrize(
    ("pool", "name", "environment", "expected"),
    [
        ("anton-oss", "anton-oss-x7k2p-runner-abcde", "self-hosted", True),
        ("anton-oss", "anton-oss-light-x7k2p-runner-abcde", "self-hosted", False),
        ("anton-oss", "anton-oss-batch-x7k2p-runner-abcde", "self-hosted", False),
        ("anton-oss-light", "anton-oss-light-x7k2p-runner-abcde", "self-hosted", True),
        ("anton-oss-batch", "anton-oss-batch-x7k2p-runner-abcde", "self-hosted", True),
        ("anton-oss-light", "GitHub Actions 12", "github-hosted", False),
        ("anton-oss-light", "anton-oss-light-x7k2p-runner-abcde", "github-hosted", False),
    ],
)
def test_the_proof_runs_only_on_the_named_self_hosted_pool(pool, name, environment, expected):
    assert reach.on_pool(pool, name, environment) is expected


def test_main_refuses_a_hosted_runner_before_probing(monkeypatch, capsys):
    monkeypatch.setenv("RUNNER_NAME", "GitHub Actions 3")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setattr(reach, "run", lambda *_: pytest.fail("probed on a hosted runner"))
    assert reach.main(["--pool", "anton-oss"]) == 1
    assert "nothing is proven" in capsys.readouterr().out


def test_every_pool_probes_swarm_redis_minio_and_the_hive_addresses():
    for pool in reach.POOLS:
        probed = {(t.host, t.port) for t in reach.TARGETS if pool in t.pools}
        assert {(reach.SWARM, 6379), ("10.10.30.204", 9000), (reach.SWARM, 2227), (reach.SWARM, 2225)} <= probed
        assert ("minio.homeofanton.com", 443) in probed
    light = {
        t.expect
        for t in reach.TARGETS
        if t.host == reach.MINIO_SERVICE and t.port == 9000 and "anton-oss-light" in t.pools
    }
    assert light == {S3_DENIED}


def test_the_minio_lan_address_splits_by_pool_the_same_as_the_service_hostname():
    for pool in reach.POOLS:
        matching = [t for t in reach.TARGETS if t.host == "10.10.30.204" and t.port == 9000 and pool in t.pools]
        assert len(matching) == 1
        assert matching[0].expect == (S3_DENIED if pool == "anton-oss-light" else BLOCKED)
    for pool in reach.POOLS:
        matching = [t for t in reach.TARGETS if t.host == "10.10.30.204" and t.port == 9001 and pool in t.pools]
        assert len(matching) == 1
        assert matching[0].expect == BLOCKED
