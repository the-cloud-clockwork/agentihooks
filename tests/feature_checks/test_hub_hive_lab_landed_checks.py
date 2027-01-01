"""The session checks eight landed hub, hive and lab changes close on: each holds on the code as it is and fails once its
behaviour is taken back."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts import mcp_daemon
from scripts.ci_lab import verdict_bus
from scripts.feature_checks import (
    accountless_expert,
    hive_whole_names,
    hub_stop_last_step,
    refused_verdict_store,
    shipped_file,
    start_beside_unreadable,
    start_ranking,
    stopping_hub_claims,
    systemd_start_age,
)
from scripts.hub import admission, runner, seat_eligibility
from scripts.hub.free_hub import FreeHub
from scripts.swarm import agent_lists, fresh_proof, lab_start_check, swarm_priority

pytestmark = pytest.mark.unit

DNS = '      dnsConfig:\n        options:\n          - name: ndots\n            value: "1"\n'


def _settles_after_the_stop(patch: pytest.MonkeyPatch) -> None:
    def settle(hub: runner.HubRunner, free: FreeHub) -> None:
        free.settle(hub.at_work)

    patch.setattr(runner, "_settle_claims", settle)


def _keeps_the_lease(patch: pytest.MonkeyPatch) -> None:
    def leave(free: FreeHub) -> None:
        return None

    patch.setattr(FreeHub, "leave", leave)


def _unit_age() -> float:
    daemon: Any = mcp_daemon
    return daemon.time.monotonic() - int(daemon._unit_property("ActiveEnterTimestampMonotonic")) / 1_000_000


def _unit_stamp_alone(patch: pytest.MonkeyPatch) -> None:
    def age(backend: str) -> float:
        return _unit_age()

    patch.setattr(mcp_daemon, "_start_age", age)


def _stamp_ahead_of_the_clock_counts(patch: pytest.MonkeyPatch) -> None:
    def age(backend: str) -> float:
        started = datetime.strptime(str(mcp_daemon.read_pidfile()["started_at"]), "%Y-%m-%dT%H:%M:%S%z")
        return min(_unit_age(), (datetime.now(UTC) - started).total_seconds())

    patch.setattr(mcp_daemon, "_start_age", age)


def _leaks_the_client(patch: pytest.MonkeyPatch) -> None:
    lab: Any = verdict_bus

    def opened(environ: dict[str, str], client: Any, objects: Any) -> None:
        _, state = lab._bus(environ, provision=False)
        lab.BusIndex(state(lab.AGED), state(lab.KEPT))

    patch.setattr(verdict_bus, "opened", opened)


def _joins_the_listed_polls(patch: pytest.MonkeyPatch) -> None:
    stop = runner.HubRunner.stop

    def stopped(hub: Any) -> None:
        hub._poll_threads = set(hub._polls.values())
        stop(hub)

    patch.setattr(runner.HubRunner, "stop", stopped)


def _hives_whatever_the_accounts(patch: pytest.MonkeyPatch) -> None:
    def every(found: seat_eligibility.Eligibility, *_: object) -> list[dict[str, Any]]:
        return found.hives

    patch.setattr(seat_eligibility.Eligibility, "candidates", every)


def _no_hive_at_all(patch: pytest.MonkeyPatch) -> None:
    def none(found: seat_eligibility.Eligibility, *_: object) -> list[dict[str, Any]]:
        return []

    patch.setattr(seat_eligibility.Eligibility, "candidates", none)


def _look_reads_each_list(patch: pytest.MonkeyPatch) -> None:
    def waiting(hub: admission.Admission, listed: agent_lists.Listed | None = None) -> dict[str, Any]:
        store: Any = hub.store
        for slug in store.slugs():
            store.execution_registry.agents(slug)
        return {}

    patch.setattr(admission.Admission, "_expert_waiting", waiting)


def _counts_every_place(patch: pytest.MonkeyPatch) -> None:
    def every(redis: Any, hive: str, found: agent_lists.Listed, full: int) -> int:
        return full

    patch.setattr(agent_lists, "unlisted", every)


def _ranks_at_the_start(patch: pytest.MonkeyPatch) -> None:
    hubs: Any = admission.Admission
    own = hubs._waiting_priority

    def waiting(hub: Any, slug: str) -> Any:
        hub.ledger.tasks_where(slug, states=("open",))
        return own(hub, slug)

    patch.setattr(hubs, "_waiting_priority", waiting)


def _forgets_the_ranking(patch: pytest.MonkeyPatch) -> None:
    def nothing(store: Any, slug: str, now_ms: int) -> list[dict[str, Any]]:
        return []

    patch.setattr(swarm_priority, "_ranking", nothing)


@pytest.mark.feature("hub-hive-lab-landed-checks")
@pytest.mark.parametrize(
    ("name", "check", "taken_back"),
    [
        ("stopping-hub-gives-claims-back", stopping_hub_claims.given_back, _settles_after_the_stop),
        ("stopping-hub-gives-claims-back", stopping_hub_claims.given_back, _keeps_the_lease),
        ("systemd-start-age-newer", systemd_start_age.newer, _unit_stamp_alone),
        ("systemd-start-age-newer", systemd_start_age.newer, _stamp_ahead_of_the_clock_counts),
        ("refused-verdict-store-closed", refused_verdict_store.closed, _leaks_the_client),
        ("hub-stop-joins-last-lease-step", hub_stop_last_step.joined, _joins_the_listed_polls),
        ("accountless-expert-keeps-no-room", accountless_expert.keeps_none, _hives_whatever_the_accounts),
        ("accountless-expert-keeps-no-room", accountless_expert.keeps_none, _no_hive_at_all),
        ("start-beside-unreadable-list", start_beside_unreadable.starts, _look_reads_each_list),
        ("start-beside-unreadable-list", start_beside_unreadable.starts, _counts_every_place),
        ("start-ranks-without-ledger", start_ranking.asks_nothing, _ranks_at_the_start),
        ("start-ranks-without-ledger", start_ranking.asks_nothing, _forgets_the_ranking),
    ],
)
def test_the_check_fails_once_its_behaviour_is_taken_back(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    check: Callable[[], bool],
    taken_back: Callable[[pytest.MonkeyPatch], None],
) -> None:
    assert fresh_proof.CHECKS[name] is check
    assert check() is True
    taken_back(monkeypatch)
    assert check() is False


@pytest.mark.feature("hub-hive-lab-landed-checks")
@pytest.mark.parametrize("instead", ["", DNS.replace('"1"', '"5"')], ids=["no setting", "five dots"])
def test_the_name_check_fails_once_the_chart_asks_the_search_domains_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, instead: str
) -> None:
    check = fresh_proof.CHECKS["hive-asks-whole-name-first"]
    text = (shipped_file.ROOT / hive_whole_names.CHART).read_text()
    assert check() is True
    assert text.count(DNS) == 1
    monkeypatch.setattr(shipped_file, "ROOT", tmp_path)
    with pytest.raises(lab_start_check.CannotTell):
        check()
    chart = tmp_path / hive_whole_names.CHART
    chart.parent.mkdir(parents=True)
    chart.write_text(text.replace(DNS, instead))
    assert check() is False
