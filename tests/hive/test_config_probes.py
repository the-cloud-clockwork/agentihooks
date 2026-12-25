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

    calls: list[tuple[list[str], dict[str, str]]] = []

    def run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
        calls.append((argv, environ))
        if argv[1] == "--version":
            return completed(argv, stdout="herdr version 0.9.4\n")
        return completed(argv, code=code, stdout="{}")

    monkeypatch.setattr(herdr_host, "binary", lambda: "/opt/bin/herdr")
    monkeypatch.setattr(config_probes, "_run", run)
    assert config_probes.herdr({"HOME": "/h"}) == [f"server={server}", "version=0.9.4"]
    assert calls == [
        (["/opt/bin/herdr", "--version"], {"HOME": "/h"}),
        (["/opt/bin/herdr", "workspace", "list"], {"HOME": "/h"}),
    ]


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
        assert environ == {"HOME": "/h"}
        return completed(argv, stdout=json.dumps(status))

    monkeypatch.setattr(config_probes.shutil, "which", lambda name: f"/opt/bin/{name}")
    monkeypatch.setattr(config_probes, "_run", run)
    assert config_probes.gws({"HOME": "/h"}) == ["installed=yes", f"login={login}"]


@pytest.mark.feature("hive-config-parity-sections")
def test_gws_reads_per_master_where_masters_ask_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import config_probes

    monkeypatch.setattr(config_probes.shutil, "which", lambda name: f"/opt/bin/{name}")
    assert config_probes.gws({"HIVE_MASTER_SERVICES": "openbao gws"}) == ["installed=yes", "login=per master"]


@pytest.mark.feature("hive-config-parity-sections")
def test_run_captures_text_output_under_the_given_environment_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from scripts.hive import config_probes

    code = "import os, sys; print(os.environ['PROBE_MARK']); sys.exit(3)"
    found = config_probes._run([sys.executable, "-c", code], {"PROBE_MARK": "seen"})
    assert (found.returncode, found.stdout) == (3, "seen\n")
    seen: list[tuple[list[str], dict]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append((argv, kwargs))
        return completed(argv)

    monkeypatch.setattr(config_probes.subprocess, "run", run)
    config_probes._run(["probe"], {"A": "b"})
    assert seen == [(["probe"], {"capture_output": True, "text": True, "env": {"A": "b"}, "timeout": 5})]
    assert config_probes.PROBE_TIMEOUT_S == 5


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

    found = config_probes.openbao({"OPENBAO_URL": "https://BOX/", "OPENBAO_TOKEN": SENTINEL}, opener)
    assert found == ["address=set", f"lookup={lookup}", "token=present"]
    assert seen == [("https://BOX/v1/auth/token/lookup-self", SENTINEL, config_probes.PROBE_TIMEOUT_S)]
    assert config_probes.TOKEN_HEADER == "X-Vault-Token"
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
    from hooks.lifecycle import timer
    from scripts.hive import config_probes
    from scripts.swarm import scheduled_tick, seat_crons

    reads = []

    class Scheduler:
        def records(self) -> list[dict[str, str]]:
            reads.append(True)
            return [
                {
                    "kind": "cron",
                    "state": "active",
                    "owner": "master@elsewhere",
                    "expression": "7 * * * *",
                    "payload": SENTINEL,
                }
            ]

    monkeypatch.setattr(scripts.scheduler, "Scheduler", Scheduler)
    monkeypatch.setattr(timer, "UNIT", "shared-gc")
    monkeypatch.setattr(timer, "CRON", "0 * * * *")
    monkeypatch.setattr(scheduled_tick, "OWNER", "shared-tick")
    monkeypatch.setattr(scheduled_tick, "EXPRESSION", "* * * * *")
    monkeypatch.setattr(seat_crons, "OWNER", "shared-seat")
    monkeypatch.setattr(seat_crons, "CRONS", (seat_crons.SeatCron("probe", "5 * * * *", SENTINEL, lambda place: []),))
    assert config_probes.crons({}) == [
        "scheduler=ready",
        "shared-gc 0 * * * *",
        "shared-seat 5 * * * *",
        "shared-tick * * * * *",
    ]
    assert reads == [True]


@pytest.mark.feature("hive-config-parity-sections")
def test_cron_parity_ignores_host_jobs_but_tracks_shared_declaration_drift(monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.scheduler
    from hooks.lifecycle import timer
    from scripts.hive import config_probes

    records = []

    class Scheduler:
        def records(self) -> list[dict[str, str]]:
            return records

    monkeypatch.setattr(scripts.scheduler, "Scheduler", Scheduler)
    baseline = config_probes.crons({})
    records.append({"kind": "cron", "state": "active", "owner": "master@other", "expression": "3 * * * *"})
    assert config_probes.crons({}) == baseline
    monkeypatch.setattr(timer, "CRON", "17 * * * *")
    changed = config_probes.crons({})
    assert f"{timer.UNIT} 17 * * * *" in changed
    assert changed != baseline


@pytest.mark.feature("hive-config-parity-sections")
def test_cron_scheduler_read_failure_publishes_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.scheduler
    from scripts.hive import config_probes

    class Scheduler:
        def records(self) -> list[dict[str, str]]:
            raise RuntimeError("scheduler refused")

    monkeypatch.setattr(scripts.scheduler, "Scheduler", Scheduler)
    monkeypatch.setattr(config_probes, "PROBES", {"crons": config_probes.crons})
    found = config_probes.sections({})
    assert found["crons"] == ["unknown"]
    assert found["probe_errors"] == {"crons": "RuntimeError: scheduler refused"}


@pytest.mark.wall_clock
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
        assert {
            name: values for name, values in config_probes.sections({}).items() if name != "probe_errors"
        } == expected
        assert time.monotonic() - started < 5
        assert {
            name: values for name, values in config_probes.sections({}).items() if name != "probe_errors"
        } == expected
        assert calls == ["hung"]
    finally:
        release.set()
    config_probes.RUNNING["gws"].join(10)
    assert config_probes.sections({})["gws"] == ["late"]
    assert calls == ["hung", "hung"]


@pytest.mark.feature("hive-config-parity-sections")
def test_probes_run_in_daemon_threads_joined_no_longer_than_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    import types
    from collections.abc import Callable

    from scripts.hive import config_probes

    made: list["Recorded"] = []

    class Recorded:
        def __init__(self, target: Callable[..., None], args: tuple, daemon: bool) -> None:
            self.target, self.args, self.daemon, self.joins = target, args, daemon, []
            made.append(self)

        def start(self) -> None:
            self.target(*self.args)

        def is_alive(self) -> bool:
            return False

        def join(self, timeout: float) -> None:
            self.joins.append(timeout)

    monkeypatch.setattr(config_probes, "threading", types.SimpleNamespace(Thread=Recorded))
    monkeypatch.setattr(config_probes, "SECTIONS_TIMEOUT_S", 0.0)
    monkeypatch.setattr(config_probes, "RUNNING", {})
    monkeypatch.setattr(config_probes, "PROBES", {"herdr": lambda environ: ["a"], "gws": lambda environ: ["b"]})
    assert config_probes.sections({}) == {"herdr": ["a"], "gws": ["b"]}
    assert [(thread.daemon, thread.joins) for thread in made] == [(True, [0.0]), (True, [0.0])]
    made.clear()
    monkeypatch.setattr(config_probes, "SECTIONS_TIMEOUT_S", 5.0)
    assert config_probes.sections({}) == {"herdr": ["a"], "gws": ["b"]}
    assert all(4.0 < timeout <= 5.0 for thread in made for timeout in thread.joins)
    assert [len(thread.joins) for thread in made] == [1, 1]


@pytest.mark.feature("hive-config-parity-sections")
def test_a_probe_still_running_is_skipped_while_the_rest_start(monkeypatch: pytest.MonkeyPatch) -> None:
    import types
    from collections.abc import Callable

    from scripts.hive import config_probes

    made: list["Recorded"] = []

    class Recorded:
        def __init__(self, target: Callable[..., None], args: tuple, daemon: bool) -> None:
            self.target, self.args, self.name = target, args, args[0]
            made.append(self)

        def start(self) -> None:
            self.target(*self.args)

        def is_alive(self) -> bool:
            return False

        def join(self, timeout: float) -> None:
            return None

    class Alive:
        def is_alive(self) -> bool:
            return True

    hung = Alive()
    monkeypatch.setattr(config_probes, "threading", types.SimpleNamespace(Thread=Recorded))
    monkeypatch.setattr(config_probes, "RUNNING", {"herdr": hung})
    monkeypatch.setattr(
        config_probes,
        "PROBES",
        {"herdr": lambda environ: ["a"], "gws": lambda environ: ["b"], "openbao": lambda environ: ["c"]},
    )
    found = config_probes.sections({})
    assert {name: values for name, values in found.items() if name != "probe_errors"} == {
        "herdr": [config_probes.UNKNOWN],
        "gws": ["b"],
        "openbao": ["c"],
    }
    assert found["probe_errors"] == {"herdr": "previous probe still running"}
    assert [thread.name for thread in made] == ["gws", "openbao"]
    assert config_probes.RUNNING == {"herdr": hung, "gws": made[0], "openbao": made[1]}


@pytest.mark.feature("hive-config-parity-sections")
def test_a_failing_probe_records_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import config_probes

    def broken(environ: object) -> list[str]:
        raise RuntimeError("probe failed")

    found: dict[str, list[str]] = {}
    config_probes._probe("gws", broken, {}, found)
    assert found == {"gws": ["unknown"]}


@pytest.mark.feature("hive-config-parity-sections")
def test_smoke_the_real_snapshot_publishes_every_section_as_names_and_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import deps_preflight
    from scripts.hive import config

    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    environ = {"OPENBAO_TOKEN": SENTINEL}
    found = config.snapshot(environ, tmp_path, tmp_path / "state", [])
    assert set(config.SECTIONS) <= set(found)
    for section in config.SECTIONS:
        assert all(isinstance(name, str) for name in found[section]), section
    assert found["openbao"] == ["address=missing", "token=present"]
    assert SENTINEL not in json.dumps(found)
