"""Hive remove reports each finished step the moment it ends, so a removal carries the time of every step."""

import re
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from scripts import openbao_kv
from scripts.hive import auth, cli, create, remove

pytestmark = pytest.mark.unit

LABEL = "hive-jk92"
STAMPED = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ hive remove hive-jk92: (.+)")


def _plan(dry_run: bool = False) -> remove.Plan:
    return remove.Plan("abcdef0123456789", LABEL, f"k8s/agentihooks-hive-{LABEL}", dry_run=dry_run)


def _steps(monkeypatch: pytest.MonkeyPatch, seen: list[str], refused: bool = False) -> None:
    """Replaces the steps with three that write their start into ``seen``; the last one refuses when told to."""

    def step(name: str, lines: list[str]) -> tuple[str, Any]:
        def run(store: Any, bao: Any, plan: remove.Plan, host: remove.Host) -> list[str]:
            seen.append(f"start {name}")
            if refused and name == "third":
                raise auth.HiveError("the third step refused")
            return lines

        return name, run

    monkeypatch.setattr(remove, "STEPS", (step("first", ["a", "b"]), step("second", ["c"]), step("third", ["d"])))
    monkeypatch.setattr(remove, "_parts", lambda redis, plan: [])
    monkeypatch.setattr(auth, "link", lambda redis, links: None)


@pytest.mark.feature("hive-remove-step-times")
def test_each_step_is_reported_before_the_next_one_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    _steps(monkeypatch, seen)

    done = remove.remove(mock.Mock(), None, _plan(), remove.Host(out=seen.append))

    assert seen == [
        "start first",
        f"hive remove {LABEL}: first: a",
        f"hive remove {LABEL}: first: b",
        "start second",
        f"hive remove {LABEL}: second: c",
        "start third",
        f"hive remove {LABEL}: third: d",
    ]
    assert done == ["first: a", "first: b", "second: c", "third: d"]


@pytest.mark.feature("hive-remove-step-times")
def test_the_steps_finished_before_a_refusal_stay_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    _steps(monkeypatch, seen, refused=True)

    with pytest.raises(auth.HiveError, match="the third step refused"):
        remove.remove(mock.Mock(), None, _plan(), remove.Host(out=seen.append))

    assert [line for line in seen if not line.startswith("start")] == [
        f"hive remove {LABEL}: first: a",
        f"hive remove {LABEL}: first: b",
        f"hive remove {LABEL}: second: c",
    ]


@pytest.mark.feature("hive-remove-step-times")
def test_a_host_reports_nothing_unless_told_where(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _steps(monkeypatch, [])

    remove.remove(mock.Mock(), None, _plan(), remove.Host())

    assert capsys.readouterr().out == ""


@pytest.mark.feature("hive-remove-step-times")
@pytest.mark.parametrize(
    ("given", "last"),
    [
        ([], f"hive remove {LABEL}: every step ended"),
        (["--dry-run"], f"dry run of hive remove {LABEL}: nothing written"),
    ],
)
def test_the_command_stamps_every_step_once_and_closes_with_one_line(
    given: list[str], last: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _steps(monkeypatch, [])
    monkeypatch.setenv(openbao_kv.URL_ENV, "https://bao.example")
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, "t")
    monkeypatch.setattr(cli, "redis_client", mock.Mock())
    monkeypatch.setattr(cli, "_signer", lambda: None)
    monkeypatch.setattr(remove, "resolve", lambda redis, given: ("abcdef0123456789", LABEL))
    monkeypatch.setattr("scripts.hive.machine.made_as", lambda redis, hive, name: name)

    assert cli.main(["remove", LABEL, *given]) == 0

    *steps, closing = capsys.readouterr().out.splitlines()
    assert closing == last
    found = [STAMPED.fullmatch(line) for line in steps]
    assert [match and match.group(1) for match in found] == ["first: a", "first: b", "second: c", "third: d"]


@pytest.mark.feature("hive-remove-step-times")
def test_the_command_reports_through_the_reporter_of_hive_create(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hosts: list[remove.Host] = []

    def removed(store: Any, bao: Any, plan: remove.Plan, host: remove.Host) -> list[str]:
        hosts.append(host)
        return []

    monkeypatch.setattr(cli, "redis_client", mock.Mock())
    monkeypatch.setattr(cli, "_signer", lambda: None)
    monkeypatch.setattr(remove, "resolve", lambda redis, given: ("abcdef0123456789", LABEL))
    monkeypatch.setattr("scripts.hive.machine.made_as", lambda redis, hive, name: name)
    monkeypatch.setattr(remove, "remove", removed)

    assert cli.main(["remove", LABEL, "--dry-run"]) == 0

    assert [host.out for host in hosts] == [create.report]
    assert capsys.readouterr().out == f"dry run of hive remove {LABEL}: nothing written\n"
