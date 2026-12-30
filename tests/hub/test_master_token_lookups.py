import io
import json
import threading
import urllib.error
from collections.abc import Iterator
from contextlib import nullcontext
from datetime import datetime, timedelta
from email.message import Message
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import openbao_kv
from scripts.hive import presence
from scripts.hub import master_grants
from tests.hub.test_master_grants import HIVE, RIG, T0, Rig

pytestmark = pytest.mark.unit


class Journal:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.ready = threading.Condition()

    def __call__(self, value: str, **kwargs: Any) -> None:
        with self.ready:
            self.lines.append(value)
            self.ready.notify_all()

    def observations(self, count: int) -> list[dict[str, Any]]:
        with self.ready:

            def found() -> list[dict[str, Any]]:
                return [
                    event for line in self.lines if (event := json.loads(line)).get("event") == "master_token_lookup"
                ]

            assert self.ready.wait_for(lambda: len(found()) >= count, timeout=10), self.lines
            return found()


@pytest.fixture
def journal(monkeypatch: pytest.MonkeyPatch) -> Journal:
    found = Journal()
    monkeypatch.setattr(master_grants, "print", found, raising=False)
    return found


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    found = Rig()
    monkeypatch.setattr(
        openbao_kv,
        "lookup_accessor",
        lambda bao, accessor: "invalid" if accessor in found.api.revoked else "valid",
        raising=False,
    )
    yield found
    found.bus.close()


def live(rig: Rig) -> Any:
    master = rig.launch()
    rig.ask(master)
    rig.settle(master, "working")
    presence.beat(rig.bus.for_swarm(RIG), HIVE, T0)
    return master


@pytest.mark.feature("master-google-token-lookups")
def test_a_live_lookup_and_the_post_revoke_lookup_are_logged_once_and_survive_a_new_hub(
    rig: Rig, journal: Journal
) -> None:
    master = live(rig)
    rig.grants.sweep(rig.store)
    first = journal.observations(1)[0]
    row = next(iter(rig.rows().values()))
    assert row["live_lookup"]["state"] == "valid"
    assert row["live_lookup"]["at"] == first["at"]
    assert row["generation"] == master.generation

    successor = rig.hub(rig.grants._bao)
    successor.sweep(rig.store)
    successor.exited(rig.exited(master))
    successor.exited(rig.exited(master))
    lines = journal.observations(2)
    assert len(lines) == 2
    assert [line["state"] for line in lines] == ["valid", "invalid"]
    assert [line["phase"] for line in lines] == ["live", "revoked"]
    for line in lines:
        assert line["event"] == "master_token_lookup"
        assert line["execution"] == master.execution_id
        assert line["generation"] == master.generation
        assert datetime.fromisoformat(line["at"]).utcoffset() == timedelta(0)
        assert line["release"]
        assert set(line) == {"event", "execution", "generation", "at", "release", "state", "phase"}
    assert rig.states() == [("ended", "")]
    assert rig.api.revoked == ["accessor-1"]


@pytest.mark.feature("master-google-token-lookups")
def test_a_raising_lookup_logs_unknown_without_leaking_its_error_or_holding_a_revoke(
    rig: Rig, journal: Journal, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lookup = Mock(side_effect=RuntimeError("accessor-1 token-in-clear-1 raw-answer"))
    monkeypatch.setattr(openbao_kv, "lookup_accessor", lookup, raising=False)
    master = live(rig)
    rig.grants.sweep(rig.store)
    journal.observations(1)
    rig.grants.exited(rig.exited(master))
    assert rig.api.revoked == ["accessor-1"]
    lines = journal.observations(2)
    assert [line["state"] for line in lines] == ["unknown", "unknown"]
    assert lookup.call_count == 2
    output = capsys.readouterr()
    observations = next(iter(rig.rows().values()))["live_lookup"]
    told = json.dumps(lines) + json.dumps(observations) + output.out + output.err
    assert not any(secret in told for secret in ("accessor-1", "token-in-clear", "raw-answer", "minter-secret"))


@pytest.mark.feature("master-google-token-lookups")
@pytest.mark.parametrize("blocked_phase", ["live", "revoked"])
def test_a_blocked_live_lookup_never_delays_revoke_and_late_results_do_not_repeat(
    rig: Rig, journal: Journal, monkeypatch: pytest.MonkeyPatch, blocked_phase: str
) -> None:
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    swept, exited = threading.Event(), threading.Event()
    calls: list[str] = []
    failures: list[Exception] = []

    def lookup(bao: openbao_kv.OpenBao, accessor: str) -> str:
        calls.append(accessor)
        state = "invalid" if accessor in rig.api.revoked else "valid"
        if len(calls) == (1 if blocked_phase == "live" else 2):
            entered.set()
            assert release.wait(30)
            finished.set()
        return state

    def sweep() -> None:
        try:
            rig.grants.sweep(rig.store)
        except Exception as exc:
            failures.append(exc)
        finally:
            swept.set()

    def exit_master() -> None:
        try:
            rig.grants.exited(rig.exited(master))
        except Exception as exc:
            failures.append(exc)
        finally:
            exited.set()

    monkeypatch.setattr(openbao_kv, "lookup_accessor", lookup, raising=False)
    monkeypatch.setattr(master_grants, "LOOKUP_TIMEOUT_S", 0.05, raising=False)
    master = live(rig)
    sweeping = threading.Thread(target=sweep, daemon=True)
    exiting = threading.Thread(target=exit_master, daemon=True)
    try:
        sweeping.start()
        assert swept.wait(10)
        if blocked_phase == "live":
            assert entered.wait(10)
        else:
            journal.observations(1)
        exiting.start()
        assert exited.wait(10)
        assert entered.wait(10)
        assert not release.is_set()
        assert not failures
        assert rig.api.revoked == ["accessor-1"]
        lines = journal.observations(2)
        expected = {"live": "valid", "revoked": "invalid", blocked_phase: "unknown"}
        assert {line["phase"]: line["state"] for line in lines} == expected
    finally:
        release.set()
        sweeping.join(10)
        if exiting.ident is not None:
            exiting.join(10)
    assert finished.wait(10)
    rig.grants.sweep(rig.store)
    assert len(journal.lines) == 2
    assert calls == ["accessor-1", "accessor-1"]


@pytest.mark.feature("master-google-token-lookups")
def test_a_failed_revoke_keeps_its_retry_and_only_success_starts_the_final_lookup(rig: Rig, journal: Journal) -> None:
    master = live(rig)
    rig.grants.sweep(rig.store)
    journal.observations(1)
    rig.api.refusing = "sealed"
    with pytest.raises(openbao_kv.OpenBaoError, match="sealed"):
        rig.grants.exited(rig.exited(master))
    assert len(journal.lines) == 1
    assert rig.states() == [("ending", "accessor-1")]
    rig.api.refusing = ""
    rig.grants.exited(rig.exited(master))
    assert journal.observations(2)[1]["state"] == "invalid"
    assert rig.api.revoked == ["accessor-1"]


@pytest.mark.parametrize("status", [400, 403, 500])
@pytest.mark.feature("master-google-token-lookups")
def test_accessor_lookup_exposes_only_state_and_uses_a_short_independent_timeout(status: int) -> None:
    calls: list[tuple[str, float]] = []

    def opener(request: Any, timeout: float) -> Any:
        calls.append((request.full_url, timeout))
        assert request.get_method() == "POST"
        assert json.loads(request.data) == {"accessor": "synthetic-accessor"}
        if len(calls) == 1:
            raw = {"data": {"accessor": "synthetic-accessor", "raw": "never-log-this"}}
            return nullcontext(io.BytesIO(json.dumps(raw).encode()))
        errors = io.BytesIO(json.dumps({"errors": ["invalid accessor"]}).encode())
        raise urllib.error.HTTPError(request.full_url, status, "synthetic error", Message(), errors)

    bao = openbao_kv.OpenBao("http://bao", "synthetic-minter", opener)
    assert openbao_kv.lookup_accessor(bao, "synthetic-accessor") == "valid"
    assert openbao_kv.lookup_accessor(bao, "synthetic-accessor") == ("invalid" if status == 400 else "unknown")
    assert calls == [("http://bao/v1/auth/token/lookup-accessor", 1.0)] * 2


@pytest.mark.parametrize("answer", [{}, {"data": []}, {"data": {"accessor": "another"}}])
@pytest.mark.feature("master-google-token-lookups")
def test_a_malformed_lookup_is_unknown(answer: dict[str, Any]) -> None:
    bao = openbao_kv.OpenBao(
        "http://bao", "synthetic-minter", lambda *a, **k: nullcontext(io.BytesIO(json.dumps(answer).encode()))
    )
    assert openbao_kv.lookup_accessor(bao, "synthetic-accessor") == "unknown"


@pytest.mark.feature("master-google-token-lookups")
def test_a_successor_reports_an_interrupted_live_observation_once_without_another_lookup(
    rig: Rig, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    reports: list[Any] = []
    monkeypatch.setattr(master_grants, "_lookup", lambda bao, accessor, report: reports.append(report))
    master = live(rig)
    rig.grants.sweep(rig.store)
    original = next(iter(rig.rows().values()))["live_lookup"]
    assert original["reported"] is False
    assert journal.lines == []

    successor = rig.hub(rig.grants._bao)
    successor.sweep(rig.store)
    line = journal.observations(1)[0]
    assert line["state"] == "unknown"
    assert line["execution"] == master.execution_id
    assert line["at"] == original["at"]
    assert len(reports) == 1
    reports[0]("valid")
    successor.sweep(rig.store)
    assert len(journal.lines) == 1
    assert next(iter(rig.rows().values()))["live_lookup"]["reported"] is True


@pytest.mark.feature("master-google-token-lookups")
def test_post_revoke_evidence_is_logged_after_the_sweep_has_removed_the_row(
    rig: Rig, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    master = live(rig)
    rig.grants.sweep(rig.store)
    journal.observations(1)
    reports: list[Any] = []
    monkeypatch.setattr(master_grants, "_lookup", lambda bao, accessor, report: reports.append(report))
    rig.settle(master, "ended")
    rig.grants.sweep(rig.store)
    assert rig.rows() == {}
    assert rig.api.revoked == ["accessor-1"]
    assert len(reports) == 1
    reports[0]("invalid")
    assert journal.observations(2)[1]["state"] == "invalid"


@pytest.mark.feature("master-google-token-lookups")
def test_stuck_lookup_workers_are_bounded_and_excess_observations_do_not_hold_revoke(
    rig: Rig, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    entered, finished = threading.Condition(), threading.Condition()
    active: list[str] = []
    done: list[str] = []

    def lookup(bao: openbao_kv.OpenBao, accessor: str) -> str:
        with entered:
            active.append(accessor)
            entered.notify_all()
        try:
            assert release.wait(30)
            return "valid"
        finally:
            with finished:
                done.append(accessor)
                finished.notify_all()

    monkeypatch.setattr(master_grants, "LOOKUP_WORKERS", threading.BoundedSemaphore(2))
    monkeypatch.setattr(master_grants, "LOOKUP_TIMEOUT_S", 0.05)
    monkeypatch.setattr(openbao_kv, "lookup_accessor", lookup)
    masters = [rig.launch(seat=f"master{index}") for index in range(6)]
    try:
        for master in masters:
            rig.ask(master)
        presence.beat(rig.bus.for_swarm(RIG), HIVE, T0)
        rig.grants.sweep(rig.store)
        with entered:
            assert entered.wait_for(lambda: len(active) == 2, timeout=10)
        assert all(line["state"] == "unknown" for line in journal.observations(6))
        rig.grants.exited(rig.exited(masters[0]))
        assert rig.api.revoked == ["accessor-1"]
        assert journal.observations(7)[-1]["state"] == "unknown"
        assert len(active) == 2
    finally:
        release.set()
        with finished:
            assert finished.wait_for(lambda: len(done) == 2, timeout=10)


@pytest.mark.feature("master-google-token-lookups")
def test_a_master_that_exits_before_its_first_sweep_has_both_lookup_lines(rig: Rig, journal: Journal) -> None:
    master = rig.launch()
    rig.ask(master)
    assert journal.observations(1)[0]["state"] == "valid"
    rig.grants.exited(rig.exited(master))
    assert [line["state"] for line in journal.observations(2)] == ["valid", "invalid"]
