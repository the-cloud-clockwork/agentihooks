import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.scheduler import pane_hosts
from scripts.swarm.health import pane_watch
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import RedisStore
from tests.store_double import StoreDouble, StoreServer

KEY = "swarm:pane-watch"
AWAY: dict[str, Any] = {"kind": "dead-pane-machine", "machine": "local", "outcome": "unreachable"}
ENDED: dict[str, Any] = {
    "kind": "dead-pane-ended",
    "machine": "local",
    "outcome": "success",
    "slug": "swarm",
    "agent": "departed",
    "pane": "w1:p1",
    "terminal": "term_1",
}


@pytest.fixture
def server() -> StoreServer:
    return StoreServer()


def write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer, machine: str, at: int, *incidents: Any
) -> None:
    """One pass of the watch of this machine, with these incidents in its own file."""
    folder = tmp_path / machine
    folder.mkdir(exist_ok=True)
    (folder / "incidents.jsonl").write_text(
        "".join(json.dumps({"at": at, "agent": "", "slug": "", **row}) + "\n" for row in incidents)
    )
    backend = Mock()
    backend.machines.return_value = []
    monkeypatch.setattr(pane_hosts, "Hosts", lambda environ: backend)
    monkeypatch.setattr(pane_hosts, "root", lambda environ: folder)
    monkeypatch.setattr(pane_hosts.publications, "connect", lambda environ: RedisStore(StoreDouble(server)))
    monkeypatch.setattr(pane_hosts.time, "time", lambda: at)
    monkeypatch.setattr("socket.gethostname", lambda: machine)
    assert pane_hosts.once({}) == 0


def read(server: StoreServer, at: int, slug: str = "swarm") -> dict[str, Finding]:
    return {found.kind: found for found in pane_watch.findings(StoreDouble(server), slug, at * 1000)}


@pytest.mark.parametrize("order", [("desk", "pod"), ("pod", "desk")])
@pytest.mark.feature("pane-watch-findings-per-machine")
def test_two_machines_keep_their_findings_in_either_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer, order: tuple[str, str]
) -> None:
    rows = {"desk": AWAY, "pod": ENDED}
    for machine in order:
        write(monkeypatch, tmp_path, server, machine, 1000, rows[machine])
    found = read(server, 1000)
    assert {kind: (one.measure, one.evidence) for kind, one in found.items()} == {
        "dead-pane-machine": (1, ("desk/ seen by desk",)),
        "dead-pane-ended": (1, ("pod/departed seen by pod",)),
    }
    assert set(read(server, 1000, "other")) == {"dead-pane-machine"}


@pytest.mark.feature("pane-watch-findings-per-machine")
def test_local_of_two_machines_is_two_machines_under_one_kind(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer
) -> None:
    for machine in ("pod", "desk"):
        write(monkeypatch, tmp_path, server, machine, 1000, AWAY)
    (found,) = read(server, 1000).values()
    assert (found.measure, found.rows_total, found.summary) == (2, 2, "2 affected panes or machines")
    assert found.evidence == ("desk/ seen by desk", "pod/ seen by pod")


@pytest.mark.parametrize("order", [("desk", "pod"), ("pod", "desk")])
@pytest.mark.feature("pane-watch-findings-per-machine")
def test_a_pane_two_machines_saw_counts_once_and_names_both(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer, order: tuple[str, str]
) -> None:
    rows = {"desk": ENDED | {"machine": "saved-pod"}, "pod": ENDED}
    for machine in order:
        write(monkeypatch, tmp_path, server, machine, 1000, rows[machine])
    (found,) = read(server, 1000).values()
    assert (found.measure, found.evidence) == (1, ("pod/departed seen by desk, pod",))


@pytest.mark.feature("pane-watch-findings-per-machine")
def test_a_machine_that_stops_writing_drops_out_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer
) -> None:
    write(monkeypatch, tmp_path, server, "desk", 1000, AWAY)
    write(monkeypatch, tmp_path, server, "pod", 1200, ENDED)
    assert set(read(server, 1300)) == {"dead-pane-machine", "dead-pane-ended"}
    assert set(read(server, 1301)) == {"dead-pane-ended"}
    write(monkeypatch, tmp_path, server, "pod", 1320, ENDED)
    assert "desk" not in StoreDouble(server).get(KEY)


@pytest.mark.feature("pane-watch-findings-per-machine")
def test_a_machine_without_findings_clears_only_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer
) -> None:
    write(monkeypatch, tmp_path, server, "desk", 1000, AWAY)
    write(monkeypatch, tmp_path, server, "pod", 1000, ENDED)
    write(monkeypatch, tmp_path, server, "pod", 1120)
    assert set(read(server, 1120)) == {"dead-pane-machine"}


@pytest.mark.parametrize(
    "former", ['{"at": 1000, "findings": []}', "not json", "[]", '{"machines": {"old": {}}}', '{"machines": [1]}']
)
@pytest.mark.feature("pane-watch-findings-per-machine")
def test_a_former_or_broken_record_raises_nothing_and_is_replaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer, former: str
) -> None:
    StoreDouble(server).set(KEY, former)
    assert read(server, 1000) == {}
    write(monkeypatch, tmp_path, server, "pod", 1000, ENDED)
    assert set(read(server, 1000)) == {"dead-pane-ended"}


@pytest.mark.feature("pane-watch-findings-per-machine")
@pytest.mark.parametrize(
    "broken",
    [
        {},
        None,
        {"at": "late"},
        {"at": 1000},
        {"at": 1000, "findings": [{"kind": "k", "threshold": "t", "rows": ["x"]}]},
    ],
)
def test_a_broken_entry_of_one_machine_hides_no_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer, broken: Any
) -> None:
    write(monkeypatch, tmp_path, server, "desk", 1000, AWAY)
    saved = json.loads(StoreDouble(server).get(KEY))
    saved["machines"]["broken"] = broken
    StoreDouble(server).set(KEY, json.dumps(saved))
    assert set(read(server, 1000)) == {"dead-pane-machine"}
    write(monkeypatch, tmp_path, server, "pod", 1000, ENDED)
    assert set(read(server, 1000)) == {"dead-pane-machine", "dead-pane-ended"}


@pytest.mark.feature("pane-watch-findings-per-machine")
def test_a_write_between_read_and_store_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server: StoreServer
) -> None:
    dumps, raced = json.dumps, list[str]()

    def late(value: Any, **options: Any) -> str:
        if isinstance(value, dict) and "machines" in value and not raced:
            raced.append("desk")
            write(monkeypatch, tmp_path, server, "desk", 1000, AWAY)
            monkeypatch.setattr("socket.gethostname", lambda: "pod")
        return dumps(value, **options)

    monkeypatch.setattr(pane_hosts.json, "dumps", late)
    write(monkeypatch, tmp_path, server, "pod", 1000, ENDED)
    assert raced == ["desk"]
    assert set(read(server, 1000)) == {"dead-pane-machine", "dead-pane-ended"}


@pytest.mark.feature("pane-watch-findings-per-machine")
def test_the_registered_check_passes_and_fails_once_the_last_writer_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import pane_watch_machines_stand_together as probe
    from scripts.feature_checks.register import Register

    assert Register()["pane-watch-machines-stand-together"]() is True
    monkeypatch.setattr(pane_hosts, "fresh", lambda raw, now: {})
    assert probe.holds() is False
