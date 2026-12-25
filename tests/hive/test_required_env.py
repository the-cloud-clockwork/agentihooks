from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

SENTINEL = "unpublished-sentinel"
NAMES = (
    "OPENBAO_URL",
    "OPENBAO_TOKEN",
    "AGENTIHOOKS_HIVE_ID",
    "AGENTIHOOKS_HIVE_URL",
    "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL",
    "AGENTIHOOKS_HIVE_REDIS_URL",
)


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import config

    monkeypatch.setattr(config, "_settings", lambda environ, home, state, shared=frozenset(): [])


@pytest.fixture
def redis() -> StoreDouble:
    from tests.store_double import StoreDouble

    return StoreDouble()


def live(redis: StoreDouble, hive_id: str, snapshot: dict | None) -> None:
    import time

    from scripts.hive import registry

    registry.update(redis, hive_id, [f"made-as={hive_id}"])
    registry.beat(redis, hive_id, {"heartbeat_at": int(time.time() * 1000)})
    if snapshot is not None:
        redis.set(f"{registry.key(hive_id)}:config", json.dumps(snapshot))


def published(missing: tuple[str, ...] = ()) -> dict[str, object]:
    from scripts.hive import config

    sections: dict[str, object] = {section: [] for section in config.SECTIONS}
    return sections | {
        "global_profiles": {"claude": "default", "codex": "default"},
        "required": {name: "missing" if name in missing else "set" for name in NAMES},
    }


@pytest.mark.feature("hive-required-env-report")
def test_the_required_names_are_the_openbao_address_and_token_and_the_hive_join_keys() -> None:
    from scripts import openbao_kv
    from scripts.hive import config, join

    names = config.required_names()
    assert names[:2] == (openbao_kv.URL_ENV, openbao_kv.TOKEN_ENV)
    assert set(join.REQUIRED) <= set(names)
    assert names == NAMES


@pytest.mark.feature("hive-required-env-report")
def test_the_snapshot_reports_set_empty_and_missing_required_keys_without_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import deps_preflight
    from scripts.hive import config

    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    names: tuple[str, ...] = ("OPENBAO_URL", "AGENTIHOOKS_HIVE_ID", "AGENTIHOOKS_HIVE_URL")
    environ: dict[str, str] = dict.fromkeys(names, SENTINEL) | {"OPENBAO_TOKEN": ""}
    snapshot = config.snapshot(environ, tmp_path, tmp_path / "state", [])
    assert snapshot["required"] == {
        "OPENBAO_URL": "set",
        "OPENBAO_TOKEN": "missing",
        "AGENTIHOOKS_HIVE_ID": "set",
        "AGENTIHOOKS_HIVE_URL": "set",
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "missing",
        "AGENTIHOOKS_HIVE_REDIS_URL": "missing",
    }
    assert SENTINEL not in json.dumps(snapshot)


@pytest.mark.feature("hive-required-env-report")
def test_the_controller_hive_requires_only_the_openbao_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import deps_preflight
    from scripts.hive import config

    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    environ: dict[str, str] = {"OPENBAO_URL": SENTINEL, "OPENBAO_TOKEN": SENTINEL}
    snapshot = config.snapshot(environ, tmp_path, tmp_path / "state", [])
    assert snapshot["required"] == {"OPENBAO_URL": "set", "OPENBAO_TOKEN": "set"}
    state = tmp_path / "member"
    state.mkdir()
    (state / config.HIVE_ENV).write_text("")
    assert config.snapshot(environ, tmp_path, state, [])["required"] == {
        name: "set" if name.startswith("OPENBAO") else "missing" for name in NAMES
    }


@pytest.mark.feature("hive-required-env-report")
def test_compare_required_exits_zero_for_a_controller_hive_without_join_keys(
    redis: StoreDouble, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import deps_preflight
    from scripts.hive import cli, config

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    environ: dict[str, str] = {"OPENBAO_URL": SENTINEL, "OPENBAO_TOKEN": SENTINEL}
    live(redis, "root", config.snapshot(environ, tmp_path, tmp_path / "state", []))
    live(redis, "pod", published())
    assert cli.main(["compare", "--required"]) == 0
    out = capsys.readouterr().out
    assert "root\tcomplete" in out.splitlines()
    assert SENTINEL not in out


@pytest.mark.feature("hive-required-env-report")
def test_compare_required_lists_each_live_hive_missing_a_key_and_exits_one(
    redis: StoreDouble, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli, registry

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", published())
    live(redis, "pod", published(("OPENBAO_URL", "OPENBAO_TOKEN")))
    live(redis, "old", {"accounts": []})
    live(redis, "silent", None)
    registry.update(redis, "gone", ["made-as=gone"])
    redis.set(f"{registry.key('gone')}:config", json.dumps(published(("OPENBAO_URL",))))
    assert cli.main(["compare", "--required"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert "root\tcomplete" in out
    assert "pod\tmissing OPENBAO_URL OPENBAO_TOKEN" in out
    assert "old\tno required report published" in out
    assert "silent\tno configuration published" in out
    assert not any(line.startswith("gone") for line in out)


@pytest.mark.feature("hive-required-env-report")
@pytest.mark.parametrize(
    ("snapshot", "line"),
    [
        (None, "pod\tno configuration published"),
        ({"accounts": []}, "pod\tno required report published"),
        ({"required": {"OPENBAO_TOKEN": "missing"}}, "pod\tmissing OPENBAO_URL OPENBAO_TOKEN"),
    ],
)
def test_compare_required_exits_one_when_a_single_live_hive_falls_short(
    redis: StoreDouble,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    snapshot: dict | None,
    line: str,
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", published())
    live(redis, "pod", snapshot)
    assert cli.main(["compare", "--required"]) == 1
    assert capsys.readouterr().out.splitlines() == [line, "root\tcomplete"]


@pytest.mark.feature("hive-required-env-report")
def test_compare_required_exits_zero_when_every_live_hive_has_every_key(
    redis: StoreDouble, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", published())
    live(redis, "pod", published())
    assert cli.main(["compare", "--required"]) == 0
    assert capsys.readouterr().out.splitlines() == ["pod\tcomplete", "root\tcomplete"]


@pytest.mark.feature("hive-required-env-report")
def test_compare_help_describes_the_required_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli

    monkeypatch.setenv("COLUMNS", "400")
    with pytest.raises(SystemExit):
        cli.main(["compare", "--help"])
    lines = [line.split(None, 1) for line in capsys.readouterr().out.splitlines()]
    assert ["--required", "List each live hive missing a required environment key by name, and exit 1 if any is"] in [
        [words[0], words[1].strip()] for words in lines if len(words) == 2
    ]


@pytest.mark.feature("hive-required-env-report")
def test_plain_compare_ignores_the_required_section(
    redis: StoreDouble, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", published())
    live(redis, "pod", published(("OPENBAO_TOKEN",)))
    assert cli.main(["compare", "--base", "root"]) == 0
    assert any(line.startswith("pod\tequal\t") for line in capsys.readouterr().out.splitlines())


BOTH_NAMES_CASES = [
    ({}, ["OPENBAO_URL", "OPENBAO_TOKEN"]),
    ({"OPENBAO_URL": "set"}, ["OPENBAO_TOKEN"]),
    ({"OPENBAO_TOKEN": "set"}, ["OPENBAO_URL"]),
    ({"OPENBAO_TOKEN": "set", "AGENTIHOOKS_HIVE_ID": "missing"}, ["OPENBAO_URL", "AGENTIHOOKS_HIVE_ID"]),
    ({"OPENBAO_URL": "missing", "OPENBAO_TOKEN": "set"}, ["OPENBAO_URL"]),
    ({"OPENBAO_URL": "set", "OPENBAO_TOKEN": "set"}, []),
]


@pytest.mark.feature("hive-required-env-both-names")
@pytest.mark.parametrize(("report", "missing"), BOTH_NAMES_CASES)
def test_compare_required_reads_complete_only_when_both_openbao_names_are_reported(
    redis: StoreDouble,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    report: dict[str, str],
    missing: list[str],
) -> None:
    from scripts.hive import cli, config

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "pod", {section: [] for section in config.SECTIONS} | {"required": report})
    assert cli.main(["compare", "--required"]) == (1 if missing else 0)
    line = f"pod\tmissing {' '.join(missing)}" if missing else "pod\tcomplete"
    assert capsys.readouterr().out.splitlines() == [line]


@pytest.mark.feature("hive-required-env-both-names")
@pytest.mark.parametrize(("report", "missing"), BOTH_NAMES_CASES)
def test_a_report_misses_each_openbao_name_it_leaves_out(report: dict[str, str], missing: list[str]) -> None:
    from scripts.hive import config

    assert config.missing(report, False) == missing
    assert config.missing(dict.fromkeys(NAMES[2:], "set") | report, True) == missing


@pytest.mark.feature("hive-required-env-both-names")
def test_compare_required_grades_a_joined_member_against_the_join_keys(
    redis: StoreDouble, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import cli, config, scope

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(scope, "members", lambda client: ["pod"])
    openbao = {"OPENBAO_URL": "set", "OPENBAO_TOKEN": "set"}
    sections: dict = {section: [] for section in config.SECTIONS}
    live(redis, "root", sections | {"required": openbao})
    live(redis, "pod", sections | {"required": openbao})
    assert cli.main(["compare", "--required"]) == 1
    assert capsys.readouterr().out.splitlines() == [f"pod\tmissing {' '.join(NAMES[2:])}", "root\tcomplete"]


@pytest.mark.feature("hive-compare-required-refusal")
@pytest.mark.parametrize("error", ["redis", "bus"])
def test_compare_required_names_the_boundary_when_the_login_may_not_read_the_member_records(
    redis: StoreDouble, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: str
) -> None:
    from redis.exceptions import NoPermissionError

    from scripts.events.bus import StateRefused
    from scripts.hive import auth, cli

    refusal = {"redis": NoPermissionError, "bus": StateRefused}[error]("no permission")

    def refuse(client: object) -> None:
        raise refusal

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(auth, "members", refuse)
    live(redis, "pod", published())
    assert cli.main(["compare", "--required"]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines() == [
        "hive compare refused: --required reads the login record of every hive, which this machine's login may not "
        "read; run it on the workstation. Plain hive compare works here"
    ]
