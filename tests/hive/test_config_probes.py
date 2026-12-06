import json
import subprocess
import time
import urllib.error
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SENTINEL = "never-published-token"


def completed(argv: list[str], code: int = 0, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="")


@pytest.mark.feature("hive-config-parity-sections")
def test_herdr_reads_not_installed_without_the_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host
    from scripts.hive import config_probes

    monkeypatch.setattr(herdr_host, "binary", lambda: None)
    assert config_probes.herdr({}) == ["installed=no"]


@pytest.mark.feature("hive-config-parity-sections")
@pytest.mark.parametrize(("code", "server"), [(0, "answers"), (1, "silent")])
def test_herdr_reads_its_version_and_whether_the_server_answers(
    monkeypatch: pytest.MonkeyPatch, code: int, server: str
) -> None:
    from scripts import herdr_host
    from scripts.hive import config_probes

    calls: list[list[str]] = []

    def run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[1] == "--version":
            return completed(argv, stdout="herdr 0.9.4\n")
        return completed(argv, code=code, stdout="{}")

    monkeypatch.setattr(herdr_host, "binary", lambda: "/opt/bin/herdr")
    monkeypatch.setattr(config_probes, "_run", run)
    assert config_probes.herdr({}) == [f"server={server}", "version=0.9.4"]
    assert calls == [["/opt/bin/herdr", "--version"], ["/opt/bin/herdr", "workspace", "list"]]


@pytest.mark.feature("hive-config-parity-sections")
def test_herdr_reads_a_server_that_times_out_as_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host
    from scripts.hive import config_probes

    def run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if argv[1] == "--version":
            return completed(argv, stdout="herdr 0.9.4\n")
        raise subprocess.TimeoutExpired(argv, 5)

    monkeypatch.setattr(herdr_host, "binary", lambda: "/opt/bin/herdr")
    monkeypatch.setattr(config_probes, "_run", run)
    assert config_probes.herdr({}) == ["server=silent", "version=0.9.4"]


@pytest.mark.feature("hive-config-parity-sections")
def test_gws_reads_not_installed_without_the_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import config_probes

    monkeypatch.setattr(config_probes.shutil, "which", lambda name: None)
    assert config_probes.gws({}) == ["installed=no"]


@pytest.mark.feature("hive-config-parity-sections")
@pytest.mark.parametrize(("status", "login"), [({"token_valid": True}, "ok"), ({"token_valid": False}, "signed out")])
def test_gws_reads_whether_its_login_is_signed_in(monkeypatch: pytest.MonkeyPatch, status: dict, login: str) -> None:
    from scripts.hive import config_probes

    def run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
        assert argv == ["/opt/bin/gws", "auth", "status"]
        return completed(argv, stdout=json.dumps(status))

    monkeypatch.setattr(config_probes.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setattr(config_probes, "_run", run)
    assert config_probes.gws({}) == ["installed=yes", f"login={login}"]


@pytest.mark.feature("hive-config-parity-sections")
def test_openbao_without_address_or_token_skips_the_lookup() -> None:
    from scripts.hive import config_probes

    def opener(request: object, timeout: float) -> "Answer":
        raise AssertionError("no lookup without an address and a token")

    assert config_probes.openbao({}, opener) == ["address=missing", "token=missing"]
    assert config_probes.openbao({"OPENBAO_URL": "https://bao"}, opener) == ["address=set", "token=missing"]


class Answer:
    def __enter__(self) -> "Answer":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


@pytest.mark.feature("hive-config-parity-sections")
@pytest.mark.parametrize(
    ("outcome", "lookup"),
    [
        (None, "ok"),
        (urllib.error.HTTPError("https://bao", 403, "permission denied", {}, None), "refused"),  # type: ignore[arg-type]
        (urllib.error.URLError("connection refused"), "unreachable"),
    ],
)
def test_openbao_reads_the_token_lookup_without_publishing_the_token(outcome: Exception | None, lookup: str) -> None:
    from scripts.hive import config_probes

    seen = []

    def opener(request: object, timeout: float) -> Answer:
        seen.append((request.full_url, request.get_header("X-vault-token"), timeout))  # type: ignore[attr-defined]
        if outcome is not None:
            raise outcome
        return Answer()

    found = config_probes.openbao({"OPENBAO_URL": "https://bao/", "OPENBAO_TOKEN": SENTINEL}, opener)
    assert found == ["address=set", f"lookup={lookup}", "token=present"]
    assert seen == [("https://bao/v1/auth/token/lookup-self", SENTINEL, config_probes.PROBE_TIMEOUT_S)]
    assert SENTINEL not in json.dumps(found)


@pytest.mark.feature("hive-config-parity-sections")
def test_conditions_name_every_installed_condition(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import conditions
    from scripts.hive import config_probes

    entries = [{"key": "pre-bash-guard", "path": "/x/a"}, {"key": "post-any-note", "path": "/x/b"}]
    monkeypatch.setattr(conditions, "inventory", lambda: {"conditions": entries, "layers": []})
    assert config_probes.conditions({}) == ["post-any-note", "pre-bash-guard"]


@pytest.mark.feature("hive-config-parity-sections")
def test_crons_name_each_open_cron_by_owner_and_expression(monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.scheduler
    from scripts.hive import config_probes

    records = [
        {"kind": "cron", "state": "active", "owner": "master@slug", "expression": "*/30 * * * *", "payload": SENTINEL},
        {"kind": "cron", "state": "ready", "owner": "eng@slug", "expression": "0 * * * *", "payload": "x"},
        {"kind": "cron", "state": "cancelled", "owner": "old@slug", "expression": "0 0 * * *", "payload": "x"},
        {"kind": "timer", "state": "active", "owner": "timer@slug", "payload": "x"},
    ]

    class Scheduler:
        def records(self) -> list[dict]:
            return records

    monkeypatch.setattr(scripts.scheduler, "Scheduler", Scheduler)
    found = config_probes.crons({})
    assert found == ["eng@slug 0 * * * *", "master@slug */30 * * * *"]
    assert SENTINEL not in json.dumps(found)


@pytest.mark.feature("hive-config-parity-sections")
def test_a_failing_or_hung_probe_reads_unknown_within_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from scripts.hive import config_probes

    release, calls = threading.Event(), []

    def broken(environ: object) -> list[str]:
        raise RuntimeError("probe failed")

    def hung(environ: object) -> list[str]:
        calls.append("hung")
        release.wait(30)
        return ["late"]

    monkeypatch.setattr(config_probes, "SECTIONS_TIMEOUT_S", 0.5)
    monkeypatch.setattr(config_probes, "RUNNING", {})
    monkeypatch.setattr(
        config_probes,
        "PROBES",
        {"herdr": broken, "gws": hung, "openbao": lambda environ: ["address=missing"], "conditions": broken},
    )
    expected = {
        "herdr": [config_probes.UNKNOWN],
        "gws": [config_probes.UNKNOWN],
        "openbao": ["address=missing"],
        "conditions": [config_probes.UNKNOWN],
    }
    try:
        started = time.monotonic()
        assert config_probes.sections({}) == expected
        assert time.monotonic() - started < 5
        assert config_probes.sections({}) == expected
        assert calls == ["hung"]
    finally:
        release.set()
    config_probes.RUNNING["gws"].join(5)
    assert config_probes.sections({})["gws"] == ["late"]
    assert calls == ["hung", "hung"]


@pytest.mark.feature("hive-config-parity-sections")
def test_smoke_the_real_snapshot_publishes_every_section_as_names_and_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import deps_preflight
    from scripts.hive import config

    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    environ = {"OPENBAO_URL": "http://127.0.0.1:9", "OPENBAO_TOKEN": SENTINEL}
    found = config.snapshot(environ, tmp_path, tmp_path / "state", [])
    assert set(config.SECTIONS) <= set(found)
    for section in config.SECTIONS:
        assert all(isinstance(name, str) for name in found[section]), section
    assert found["openbao"] == ["address=set", "lookup=unreachable", "token=present"]
    assert SENTINEL not in json.dumps(found)
