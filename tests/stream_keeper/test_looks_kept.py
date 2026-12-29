import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from nats.aio.client import Client

from scripts.stream_keeper import service, watch
from scripts.stream_keeper.service import Keeper
from tests.stream_keeper.test_kept_streams import lines, stream, view
from tests.stream_keeper.test_service import Answers, Ended, journal, settings


class Connection:
    async def connect(self, url: str, **options: object) -> None:
        return None

    async def close(self) -> None:
        return None


def lived(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, looks: int) -> dict[str, object]:
    told, waits = list[dict[str, object]](), list[float]()

    async def wait(delay: float, *, start_scheduler: bool) -> None:
        waits.append(delay)
        if len(waits) >= looks:
            raise Ended

    def read(monitors: object) -> watch.View:
        if not looks:
            raise OSError("no page answers")
        return view(stream("KV_kept", leader="nats-1"))

    monkeypatch.setattr(service, "Client", Connection)
    monkeypatch.setattr(service, "scheduled_wait", wait)
    monkeypatch.setattr(watch, "read", read)
    with pytest.raises(Ended):
        asyncio.run(service.run(replace(settings(tmp_path), look_only=True, tick_s=0.01), told.append))
    return told[0]


def left(tmp_path: Path) -> dict[str, object]:
    found: dict[str, object] = json.loads((tmp_path / "rescue" / service.LOOKS).read_text())
    return found


@pytest.mark.feature("keeper-leaves-each-look-on-its-disk")
def test_a_start_names_the_first_and_the_last_look_of_the_keeper_before_it_and_how_many_it_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = lived(tmp_path, monkeypatch, 3)
    before = left(tmp_path)
    second = lived(tmp_path, monkeypatch, 1)

    assert first["step"] == "started" and first["looked_before"] == {}
    assert before["count"] == 3 and cast(str, before["first"]) <= cast(str, before["last"])
    assert second["looked_before"] == before
    assert left(tmp_path)["count"] == 1
    started = [one for one in lines(tmp_path) if one["step"] == "started"]
    assert [one["looked_before"] for one in started] == [{}, before]


@pytest.mark.feature("keeper-leaves-each-look-on-its-disk")
def test_a_look_that_fails_leaves_no_hour_and_a_file_that_was_cut_off_reads_as_no_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, kept = Keeper(replace(settings(tmp_path), look_only=True)), tmp_path / "rescue" / service.LOOKS

    def no_page(monitors: object) -> watch.View:
        raise OSError("no page answers")

    monkeypatch.setattr(watch, "read", no_page)
    with pytest.raises(OSError, match="no page answers"):
        asyncio.run(keeper.tick(cast(Client, Answers()), 0.0))

    assert not kept.exists() and keeper.before() == {}
    kept.write_text('{"first": "2026-12-28T10:55:58+00:00", "la')
    assert keeper.before() == {} and not kept.exists()


@pytest.mark.feature("keeper-leaves-each-look-on-its-disk")
def test_a_keeper_that_never_looked_leaves_nothing_so_the_start_after_it_names_no_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lived(tmp_path, monkeypatch, 3)
    before = left(tmp_path)
    blind = lived(tmp_path, monkeypatch, 0)
    after = lived(tmp_path, monkeypatch, 1)

    assert blind["looked_before"] == before and before["count"] == 3
    assert after["looked_before"] == {}


@pytest.mark.feature("keeper-leaves-each-look-on-its-disk")
def test_a_look_goes_on_when_its_hour_can_not_be_kept_and_the_hour_kept_before_stays_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = list[dict[str, object]]()
    keeper = Keeper(replace(settings(tmp_path), look_only=True), told.append)
    monkeypatch.setattr(watch, "read", lambda monitors: view(stream("KV_kept")))
    asyncio.run(keeper.tick(cast(Client, Answers()), 0.0))
    before = left(tmp_path)

    def no_room(self: Path, target: Path) -> Path:
        raise OSError("no room left")

    monkeypatch.setattr(Path, "replace", no_room)
    for now in (3.0, 4.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert left(tmp_path) == before and before["count"] == 1
    assert [line["step"] for line in told] == ["first look", "rights read", "look not kept", "would repair"]
    assert journal(tmp_path) == [("KV_kept", "would repair")]
