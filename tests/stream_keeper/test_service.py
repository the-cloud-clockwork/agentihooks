import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.stream_keeper import service
from scripts.stream_keeper.service import STOPPED, Keeper, Settings


def settings(tmp_path: Path) -> Settings:
    held = {
        "url": "nats://127.0.0.1:1",
        "monitors": {"nats-0": "http://127.0.0.1:9"},
        "stores": {"nats-0": str(tmp_path / "store")},
        "streams": ["KV_kept"],
        "rescue": str(tmp_path / "rescue"),
        "binary": "nats-server",
        "leaderless_s": 3,
    }
    (tmp_path / "settings.json").write_text(json.dumps(held))
    return Settings.load(tmp_path / "settings.json")


def test_the_settings_are_read_from_a_file_and_the_journal_is_kept_in_the_rescue_folder(tmp_path: Path) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(settings(tmp_path), told.append)

    keeper.note("KV_kept", "seen", {"copies": 2})

    assert keeper.settings.streams == ("KV_kept",) and keeper.settings.rescue == tmp_path / "rescue"
    assert (keeper.settings.leaderless_s, keeper.settings.gate_subject) == (3, "$KV.swarm-records._gate")
    line = json.loads((tmp_path / "rescue" / "journal.jsonl").read_text())
    assert told == [line] and (line["stream"], line["step"], line["copies"]) == ("KV_kept", "seen", 2)


def test_only_the_last_runs_of_secured_copies_are_kept_and_a_stopped_stream_is_known(tmp_path: Path) -> None:
    keeper = Keeper(settings(tmp_path))
    runs = tmp_path / "rescue" / "KV_kept"
    for name in ("20261226T230000Z", "20261226T231900Z", "20261227T010000Z"):
        (runs / name / "nats-0").mkdir(parents=True)

    assert not keeper.stopped("KV_kept")
    (runs / STOPPED).write_text("{}")
    keeper.prune("KV_kept")

    assert keeper.stopped("KV_kept")
    assert sorted(one.name for one in runs.iterdir()) == ["20261226T231900Z", "20261227T010000Z", STOPPED]


class Ended(Exception):
    """Ends the keeper's run from inside a wait."""


def test_the_keeper_looks_again_after_each_wait_of_the_scheduler_and_goes_on_when_that_wait_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks, waits, closed = list[float](), list[float](), list[bool]()

    class Connection:
        async def connect(self, url: str, **options: object) -> None:
            assert url == "nats://127.0.0.1:1"

        async def close(self) -> None:
            closed.append(True)

    async def look(self: Keeper, client: Connection, now: float) -> list[object]:
        looks.append(now)
        return []

    async def wait(delay: float) -> None:
        waits.append(delay)
        if len(waits) == 1:
            raise OSError("the scheduler can not be looked at")
        if len(waits) == 3:
            raise Ended

    monkeypatch.setattr(service, "Client", Connection)
    monkeypatch.setattr(Keeper, "tick", look)
    monkeypatch.setattr(service, "scheduled_wait", wait)

    with pytest.raises(Ended):
        asyncio.run(service.run(replace(settings(tmp_path), tick_s=0.01), lambda _: None))

    assert waits == [0.01] * 3 and len(looks) == 3 and closed == [True]
