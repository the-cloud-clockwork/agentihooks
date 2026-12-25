import json
import warnings
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import api_service, ledger_server
from scripts.swarm_ledger.repository import bin_storage
from scripts.swarm_ledger.storage import default as default_repository
from tests.store_double import StoreDouble
from tests.swarm_ledger.test_ledger_authority import live as _live
from tests.swarm_ledger.test_ledger_authority import send

live = _live
SECOND = 1000
HOUR = 60 * 60 * SECOND
DAY = 24 * HOUR
PASS = int(api_service.UPKEEP_S * api_service.BIN_SWEEP_EVERY) * SECOND
BARE, PAUSED = "throwaway-without-check", "throwaway-paused-swarm"
CONTENT = {"title": "Throwaway", "phases": [{"title": "Stand", "description": "Nothing to build"}]}
Step = Callable[[str, int], tuple[dict[str, str], list[str]]]


def said(at: int | None) -> str:
    return datetime.fromtimestamp(at / 1000, UTC).isoformat(timespec="milliseconds") if at else "no time"


@pytest.fixture
def step(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Step:
    def lists() -> dict[str, dict[str, Any]]:
        found = {}
        for place in ("ledgers", "archive", "bin"):
            status, data, _ = send(live, "GET", f"/api/v1/{place}")
            assert status == 200
            for row in json.loads(data)["data"]:
                if row["slug"] in (BARE, PAUSED):
                    found[row["slug"]] = {**row, "place": place}
        return dict(sorted(found.items()))

    def play(name: str, now: int) -> tuple[dict[str, str], list[str]]:
        before = {slug: row["place"] for slug, row in lists().items()}
        capsys.readouterr()
        api_service.turn_ledger_clock(now)
        lines = capsys.readouterr().err.splitlines()
        logged = [line for line in lines if BARE in line or PAUSED in line]
        after = lists()
        shown = {slug: f"{row['place']}, leaves {said(row.get('leaves_at'))}" for slug, row in after.items()}
        warnings.warn(f"LIFE {name} | {said(now)} | before {before} | after {shown} | log {lines}", stacklevel=1)
        return {slug: row["place"] for slug, row in after.items()}, logged

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(PAUSED, "/repo", 1, 0, state="paused"))
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: store)
    return play


def test_the_service_moves_a_ledger_by_its_own_clock_and_keeps_a_paused_swarm(step: Step) -> None:
    repository: Any = default_repository()
    for slug, size in ((BARE, "small"), (PAUSED, "swarm")):
        assert repository.create(slug, CONTENT, size)
    began = max(row["created_at"] for row in repository.list_summaries() if row["slug"] in (BARE, PAUSED)) + SECOND
    bin_storage.set_active(PAUSED, True, "operator", now=began)
    home = {PAUSED: "ledgers", BARE: "ledgers"}
    archived, trashed = {**home, BARE: "archive"}, {**home, BARE: "bin"}
    to_archive = f"ledger {BARE} from home to archive: 8 hours without the active check"
    to_trash = f"ledger {BARE} from archive to trash: 7 days in the archive without the active check"

    assert step("first turn", began) == (home, [])
    paused = began + PASS
    assert step("paused swarm seen", paused) == (home, [])
    assert step("30 seconds before 8 hours", began + 8 * HOUR - PASS) == (home, [])
    assert step("8 hours", began + 8 * HOUR) == (archived, [to_archive])

    back = began + 9 * HOUR
    assert bin_storage.restore(BARE, now=back)
    assert step("restored, back on the home", back) == (home, [])
    assert step("30 seconds before 8 hours again", back + 8 * HOUR - PASS) == (home, [])
    left = back + 8 * HOUR
    assert step("8 hours again", left) == (archived, [to_archive])

    assert step("30 seconds before 7 days in the archive", left + 7 * DAY - PASS) == (archived, [])
    assert step("7 days in the archive", left + 7 * DAY) == (trashed, [to_trash])
    assert step("swarm paused 8 days", paused + 8 * DAY) == (trashed, [])
    assert step("swarm paused 30 seconds under 30 days", paused + 30 * DAY - PASS) == (trashed, [])
    assert step("swarm paused 30 days", paused + 30 * DAY) == (
        {PAUSED: "archive", BARE: "bin"},
        [f"ledger {PAUSED} from home to archive: paused for 30 days"],
    )
