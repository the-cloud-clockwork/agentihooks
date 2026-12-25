"""The controller loop skips a swarm whose ledger does not exist, by name and with one finding, and ticks every other."""

import io
import json
import urllib.error
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest

from scripts.gates import intent
from scripts.swarm import cli, commands, controller, redis_grace, status
from scripts.swarm.controller_probes import HOST_SWARMS_ENV
from scripts.swarm.health import merge_stall
from scripts.swarm.ledger_client import LedgerClient, LedgerGone, LedgerRefused, LedgerUnreachable
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_server

pytestmark = pytest.mark.unit

LOST, LIVE = "a-lost-swarm", "live-swarm"
CONTENT = {"title": "Swarm", "phases": [{"title": "One", "description": "one"}]}
MISSING = json.dumps({"error": {"code": "ledger_missing", "message": "No such ledger"}})
PROOF = ModuleType("proof_swarm")
setattr(PROOF, "run", lambda *args: None)


def refused(status_code: int, body: str) -> urllib.error.HTTPError:
    """The refusal the ledger API answers with this status and body."""
    return urllib.error.HTTPError("", status_code, "refused", Message(), io.BytesIO(body.encode()))


class Swarms:
    """Two swarms on a throwaway store, one with a ledger and one without, and the ticks the loop gave them."""

    def __init__(self, store: RedisStore) -> None:
        self.store = store
        self.ticks: list[str] = []
        self.failing: BaseException | None = None

    def tick(self, store: RedisStore, slug: str, *args: Any, **kwargs: Any) -> list[str]:
        """Count one tick of ``slug``; the lost swarm's tick raises ``failing`` when it is set."""
        if slug == LOST and self.failing is not None:
            raise self.failing
        self.ticks.append(slug)
        return []

    def run(self) -> int:
        """One pass of the real controller loop."""
        outage = redis_grace.Outage(30, lambda: 0.0)
        return controller._passes(self.store, None, PROOF, True, outage)

    def found(self) -> list[Any]:
        """The missing ledger findings the status of the healthy swarm shows."""
        shown = status.findings(self.store, LIVE, self.store.config(LIVE), [], [])
        return [finding for finding in shown if finding["kind"] == "missing ledger"]


@pytest.fixture
def swarms(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Swarms:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    for slug in (LOST, LIVE):
        store.create(SwarmConfig(slug, "/repo", 1, 0, state="running"))
    if not ledger_server.repository.exists(LIVE):
        ledger_server.repository.create(LIVE, CONTENT)
    found = Swarms(store)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv(HOST_SWARMS_ENV, raising=False)
    monkeypatch.setattr(intent, "keep_judging", lambda: None)
    monkeypatch.setattr(commands, "hive_id", lambda: "hive")
    monkeypatch.setattr(cli, "run_tick", found.tick)
    unread = {"repo": "", "queue": 0, "merged": 0, "failed": "none observed", "at": 0}
    monkeypatch.setattr(merge_stall, "observe", lambda repo, at: unread)
    return found


@pytest.mark.feature("controller-skips-lost-ledger")
def test_a_swarm_without_a_ledger_is_skipped_by_name_and_every_other_swarm_ticks(
    swarms: Swarms, capsys: pytest.CaptureFixture[str]
) -> None:
    assert swarms.run() == 0

    output = capsys.readouterr()
    assert swarms.ticks == [LIVE]
    skips = [line for line in output.err.splitlines() if "skipped" in line]
    assert len(skips) == 1
    assert skips[0].startswith(f"controller: swarm={LOST} skipped: LedgerGone: ")
    assert '"outcome": "ok"' in output.out


@pytest.mark.feature("controller-skips-lost-ledger")
def test_a_lost_ledger_is_one_finding_in_a_healthy_swarms_status_until_the_ledger_answers(swarms: Swarms) -> None:
    from scripts.swarm_ledger.storage import default

    stored: Any = default()
    assert swarms.found() == []
    swarms.run()
    swarms.run()

    (finding,) = swarms.found()
    assert finding["subject"] == LOST
    assert f"agentihooks swarm remove {LOST}" in finding["summary"]

    ledger_server.repository.create(LOST, CONTENT)
    try:
        swarms.run()
    finally:
        with stored.connect() as connection, connection:
            stored.purge(LOST, connection)
    assert swarms.found() == []
    assert swarms.ticks == [LIVE, LIVE, LOST, LIVE]


@pytest.mark.feature("controller-skips-lost-ledger")
@pytest.mark.parametrize("error", [LedgerGone(f"ledger {LOST} does not exist"), refused(404, MISSING)])
def test_a_ledger_that_goes_away_during_the_tick_skips_only_its_own_swarm(swarms: Swarms, error: Exception) -> None:
    swarms.failing = error
    with patch.object(controller, "tickable", return_value=True):
        assert swarms.run() == 0

    assert swarms.ticks == [LIVE]
    assert [finding["subject"] for finding in swarms.found()] == [LOST]


@pytest.mark.feature("controller-skips-lost-ledger")
def test_a_ledger_that_goes_away_between_the_two_checks_skips_only_its_own_swarm(swarms: Swarms) -> None:
    def closed(client: LedgerClient, slug: str) -> bool:
        if slug == LOST:
            raise refused(404, MISSING)
        return False

    with patch.object(LedgerClient, "binned", return_value=False), patch.object(LedgerClient, "closed", closed):
        assert swarms.run() == 0
    assert swarms.ticks == [LIVE]


@pytest.mark.feature("controller-skips-lost-ledger")
def test_a_ledger_that_is_down_still_ends_the_pass(swarms: Swarms, capsys: pytest.CaptureFixture[str]) -> None:
    swarms.failing = LedgerUnreachable("ledger server not answering")
    with patch.object(controller, "tickable", return_value=True):
        assert swarms.run() == 1

    assert LOST not in swarms.ticks
    assert '"outcome": "ledger_unreachable"' in capsys.readouterr().out
    assert swarms.found() == []


@pytest.mark.feature("controller-skips-lost-ledger")
@pytest.mark.parametrize("error", [LedgerRefused("ledger refused: 403"), refused(404, "not in the bin")])
def test_any_other_refusal_still_leaves_the_loop(swarms: Swarms, error: Exception) -> None:
    swarms.failing = error
    with patch.object(controller, "tickable", return_value=True), pytest.raises(type(error)):
        swarms.run()
    assert swarms.found() == []


@pytest.mark.feature("controller-skips-lost-ledger")
@pytest.mark.parametrize(
    ("error", "kind"),
    [(refused(404, MISSING), LedgerGone), (refused(404, "not in the bin"), LedgerRefused)],
)
def test_only_a_missing_ledger_reads_as_gone_on_the_lifecycle_route(error: Exception, kind: type[SwarmError]) -> None:
    from scripts.tick.adapters import database_ledger

    with patch.object(database_ledger, "request", side_effect=error), pytest.raises(SwarmError) as caught:
        LedgerClient().binned(LOST)
    assert type(caught.value) is kind
