import io
import json
import subprocess
import urllib.error
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

SENTINEL = "never-published-value"
PARITY = ("herdr", "gws", "openbao", "conditions", "crons")
OLD_SECTIONS = ("accounts", "settings", "bundle", "profiles", "rules", "skills", "mcp", "deps", "repos")
CRON = "agentihooks master seat crons 17 * * * *"


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def completed(stdout: str, code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, "")


@pytest.mark.feature("hive-config-parity-sections")
def test_herdr_reports_its_version_and_whether_the_server_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host
    from scripts.hive import config_probes

    timeouts: list[float] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        return completed("herdr 0.5.2\n") if argv[1] == "--version" else completed("{}", 1)

    monkeypatch.setattr(herdr_host, "binary", lambda: "/opt/herdr")
    monkeypatch.setattr(config_probes.subprocess, "run", run)
    assert config_probes.herdr({}) == ["server=silent", "version=0.5.2"]
    assert timeouts and all(timeout <= config_probes.TIMEOUT_S for timeout in timeouts)
    monkeypatch.setattr(config_probes.subprocess, "run", lambda argv, **kwargs: completed("herdr 0.5.2"))
    assert config_probes.herdr({}) == ["server=answers", "version=0.5.2"]


@pytest.mark.feature("hive-config-parity-sections")
def test_herdr_records_missing_and_unknown_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host
    from scripts.hive import config_probes

    monkeypatch.setattr(herdr_host, "binary", lambda: None)
    assert config_probes.herdr({}) == ["server=missing", "version=missing"]

    def hang(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(herdr_host, "binary", lambda: "/opt/herdr")
    monkeypatch.setattr(config_probes.subprocess, "run", hang)
    assert config_probes.herdr({}) == ["server=silent", "version=unknown"]


@pytest.mark.feature("hive-config-parity-sections")
@pytest.mark.parametrize(
    ("installed", "output", "expected"),
    [
        (False, "", ["installed=no", "login=missing"]),
        (True, '{"token_valid": true}', ["installed=yes", "login=authenticated"]),
        (True, '{"token_valid": false}', ["installed=yes", "login=unauthenticated"]),
        (True, None, ["installed=yes", "login=unknown"]),
    ],
)
def test_gws_reports_install_and_login_state_only(
    monkeypatch: pytest.MonkeyPatch, installed: bool, output: str | None, expected: list[str]
) -> None:
    from scripts.hive import config_probes

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if output is None:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return completed(output)

    monkeypatch.setattr(config_probes.shutil, "which", lambda name: "/usr/bin/gws" if installed else None)
    monkeypatch.setattr(config_probes.subprocess, "run", run)
    assert config_probes.gws() == expected


class Response(io.BytesIO):
    def __enter__(self) -> "Response":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def opener_answering(code: int, seen: list[Any]) -> Any:
    def opener(request: Any, timeout: float) -> Response:
        seen.append((request, timeout))
        if code != 200:
            raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO(b"{}"))  # type: ignore[arg-type]
        return Response(json.dumps({"data": {"id": SENTINEL}}).encode())

    return opener


@pytest.mark.feature("hive-config-parity-sections")
@pytest.mark.parametrize(("code", "lookup"), [(200, "ok"), (403, "refused"), (500, "unknown")])
def test_openbao_reports_address_token_and_lookup_state_without_values(code: int, lookup: str) -> None:
    from scripts.hive import config_probes

    seen: list[Any] = []
    environ = {"OPENBAO_URL": "https://bao.example/", "OPENBAO_TOKEN": SENTINEL}
    found = config_probes.openbao(environ, opener_answering(code, seen))
    assert found == ["address=set", f"lookup={lookup}", "token=present"]
    assert SENTINEL not in json.dumps(found)
    request, timeout = seen[0]
    assert request.full_url == "https://bao.example/v1/auth/token/lookup-self"
    assert timeout <= config_probes.TIMEOUT_S


@pytest.mark.feature("hive-config-parity-sections")
def test_openbao_without_address_or_token_skips_the_lookup() -> None:
    from scripts.hive import config_probes

    seen: list[Any] = []
    assert config_probes.openbao({}, opener_answering(200, seen)) == [
        "address=missing",
        "lookup=skipped",
        "token=missing",
    ]
    assert config_probes.openbao({"OPENBAO_URL": "u"}, opener_answering(200, seen)) == [
        "address=set",
        "lookup=skipped",
        "token=missing",
    ]
    assert seen == []


@pytest.mark.feature("hive-config-parity-sections")
def test_openbao_unreachable_reads_as_unknown() -> None:
    from scripts.hive import config_probes

    def opener(request: Any, timeout: float) -> Response:
        raise urllib.error.URLError("connection refused")

    found = config_probes.openbao({"OPENBAO_URL": "u", "OPENBAO_TOKEN": SENTINEL}, opener)
    assert found == ["address=set", "lookup=unknown", "token=present"]


@pytest.mark.feature("hive-config-parity-sections")
def test_conditions_name_each_installed_condition_file(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import conditions
    from scripts.hive import config_probes

    entries = [
        {"file": "pre-bash-guard.sh", "path": "/layer/a/pre-bash-guard.sh"},
        {"file": "pre-any-first_read.sh", "path": "/layer/b/pre-any-first_read.sh"},
        {"file": "pre-bash-guard.sh", "path": "/layer/b/pre-bash-guard.sh"},
    ]
    monkeypatch.setattr(conditions, "inventory", lambda cwd=None: {"conditions": entries, "layers": [], "invalid": []})
    assert config_probes.conditions() == ["pre-any-first_read.sh", "pre-bash-guard.sh"]


class Records:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._records = records

    def records(self) -> list[dict[str, Any]]:
        return self._records


@pytest.mark.feature("hive-config-parity-sections")
def test_crons_name_each_open_cron_by_owner_and_schedule_without_its_prompt() -> None:
    from scripts.hive import config_probes

    owner = "agentihooks master seat crons"
    records = [
        {"kind": "cron", "state": "active", "owner": owner, "expression": "17 * * * *", "payload": SENTINEL},
        {"kind": "cron", "state": "pending", "owner": owner, "expression": "3,23,53 * * * *", "payload": SENTINEL},
        {"kind": "cron", "state": "cancelled", "owner": "gone", "expression": "1 * * * *", "payload": SENTINEL},
        {"kind": "timer", "state": "active", "owner": "timer", "payload": SENTINEL},
    ]
    found = config_probes.crons(Records(records))
    assert found == [f"{owner} 17 * * * *", f"{owner} 3,23,53 * * * *"]
    assert SENTINEL not in json.dumps(found)


@pytest.mark.feature("hive-config-parity-sections")
def test_a_failing_probe_records_unknown_and_the_snapshot_still_publishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import deps_preflight
    from scripts.hive import config, config_probes

    def broken(*args: object) -> list[str]:
        raise RuntimeError("probe failed")

    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    for name in PARITY:
        monkeypatch.setattr(config_probes, name, broken)
    found = config.snapshot({}, tmp_path, tmp_path / "state", [])
    assert {name: found[name] for name in PARITY} == dict.fromkeys(PARITY, ["unknown"])


@pytest.mark.feature("hive-config-parity-sections")
def test_the_snapshot_publishes_every_parity_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import deps_preflight
    from scripts.hive import config, config_probes

    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    for name in PARITY:
        monkeypatch.setattr(config_probes, name, lambda *args, name=name: [f"{name}=probed"])
    found = config.snapshot({"OPENBAO_TOKEN": SENTINEL}, tmp_path, tmp_path / "state", [])
    assert set(PARITY) <= set(config.SECTIONS)
    assert {name: found[name] for name in PARITY} == {name: [f"{name}=probed"] for name in PARITY}
    assert SENTINEL not in json.dumps(found)


def live(redis: Any, hive_id: str, snapshot: dict[str, Any]) -> None:
    import time

    from scripts.hive import registry

    registry.update(redis, hive_id, [f"name={hive_id}"])
    registry.beat(redis, hive_id, {"heartbeat_at": int(time.time() * 1000)})
    redis.set(f"{registry.key(hive_id)}:config", json.dumps(snapshot))


def full(**sections: list[str]) -> dict[str, list[str]]:
    from scripts.hive import config

    return {section: [] for section in config.SECTIONS} | sections


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_prints_a_missing_cron_as_differs_and_exits_one(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(crons=[CRON], herdr=["server=answers"]))
    live(redis, "vm", full(herdr=["server=answers"]))
    assert cli.main(["compare", "--base", "root"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert any(line.startswith("vm\tdiffers\t") for line in out)
    assert f"  crons missing {CRON}" in out


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_sections_filter_ignores_accounts_and_grades_only_the_named_sections(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(accounts=["AH_CC_TOKEN_a"], repos=["r"], crons=[CRON], skills=["s"]))
    live(redis, "vm", full(accounts=["AH_CC_TOKEN_b"], crons=[CRON], skills=["s"]))
    assert cli.main(["compare", "--base", "root", "--sections", "skills,crons"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "root\tbase\tskills=1 crons=1"
    assert out[1] == "vm\tequal\tskills=1 crons=1"
    assert cli.main(["compare", "--base", "root", "--sections", "skills,crons,accounts"]) == 1
    assert "  accounts missing AH_CC_TOKEN_a" in capsys.readouterr().out.splitlines()


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_refuses_an_unknown_section(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.hive import cli

    with pytest.raises(SystemExit) as stopped:
        cli.main(["compare", "--sections", "skills,bogus"])
    assert stopped.value.code == 2
    assert "bogus" in capsys.readouterr().err


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_reads_a_hive_on_an_older_release_as_missing_the_new_sections(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(gws=["installed=yes", "login=authenticated"]))
    live(redis, "pod", {section: [] for section in OLD_SECTIONS})
    assert cli.main(["compare", "--base", "root"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert "  gws missing installed=yes" in out
    assert any(line.startswith("pod\tdiffers\t") for line in out)


@pytest.mark.feature("hive-config-parity-sections")
def test_smoke_the_real_snapshot_runs_every_probe_and_publishes_names_and_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import config
    from scripts.scheduler.core import Scheduler

    record = {"kind": "cron", "state": "active", "owner": "smoke", "expression": "5 * * * *", "payload": SENTINEL}
    monkeypatch.setattr(Scheduler, "records", lambda self: [record])
    environ = {"OPENBAO_URL": "http://127.0.0.1:9", "OPENBAO_TOKEN": SENTINEL}
    found = config.snapshot(environ, tmp_path, tmp_path / "state", [])
    assert found["crons"] == ["smoke 5 * * * *"]
    assert found["openbao"] == ["address=set", "lookup=unknown", "token=present"]
    assert {line.split("=")[0] for line in found["herdr"]} <= {"server", "version", "unknown"}
    assert {line.split("=")[0] for line in found["gws"]} <= {"installed", "login", "unknown"}
    assert all(isinstance(name, str) for name in found["conditions"])
    assert SENTINEL not in json.dumps(found)
