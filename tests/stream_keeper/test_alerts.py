import asyncio
import base64
import http.server
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from scripts import ntfy
from scripts.stream_keeper import service
from scripts.stream_keeper.service import Keeper, Settings
from tests.joined_server import JoinedServer
from tests.stream_keeper.test_kept_streams import lines
from tests.stream_keeper.test_service import journal, settings

LOGIN = "Basic " + base64.b64encode(b"writer:word").decode()
Posted = tuple[str, str | None, str | None, dict[str, object]]


@dataclass
class Topic:
    """A stand in for the topic server: it keeps what was posted to it, refuses everything while it is `away`,
    refuses for good a line whose title holds `unfit`, and takes `slow_s` to answer."""

    url: str = ""
    away: bool = False
    unfit: str = ""
    slow_s: float = 0.0
    posted: list[Posted] = field(default_factory=list[Posted])

    @property
    def titles(self) -> list[str | None]:
        return [title for _, title, _, _ in self.posted]


@contextmanager
def topic() -> Iterator[Topic]:
    found = Topic()

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            title = self.headers["Title"]
            time.sleep(found.slow_s)
            status = 503 if found.away else 400 if found.unfit and found.unfit in str(title) else 200
            if status == 200:
                found.posted.append((self.path, title, self.headers["Authorization"], json.loads(body)))
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = JoinedServer(("127.0.0.1", 0), Answer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    found.url = f"http://127.0.0.1:{server.server_address[1]}/anton-drill"
    try:
        yield found
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


def told(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> Settings:
    monkeypatch.setenv(ntfy.NTFY_USER, "writer")
    monkeypatch.setenv(ntfy.NTFY_PASS, "word")
    return replace(settings(tmp_path), alert_url=url, tick_s=0.01)


class Ended(Exception):
    """Ends the keeper's run from inside a wait."""


class Connection:
    refusals = 0

    async def connect(self, url: str, **options: object) -> None:
        if Connection.refusals:
            Connection.refusals -= 1
            raise OSError("no server listens yet")

    async def close(self) -> None:
        return


def run_until(monkeypatch: pytest.MonkeyPatch, held: Settings, looks: int, until: int, drill: Topic) -> list[float]:
    """Run the keeper for `looks` looks, each failing once and writing an alert line afterwards, then wait until the
    topic holds `until` messages or twenty seconds passed; the times of the looks."""
    at = list[float]()

    async def look(self: Keeper, client: Connection, now: float) -> list[object]:
        at.append(time.monotonic())
        if len(at) == 1:
            raise ValueError("a page that is no page")
        self.note("KV_hub-leases", "would repair", {"copies": len(at), "alert": True})
        self.note("KV_hub-leases", "seen")
        return []

    async def wait(delay: float, *, start_scheduler: bool) -> None:
        assert not start_scheduler
        await asyncio.sleep(delay)
        if len(at) >= looks:
            stop = time.monotonic() + 20
            while len(drill.posted) < until and time.monotonic() < stop:
                await asyncio.sleep(0.01)
            raise Ended

    monkeypatch.setattr(service, "Client", Connection)
    monkeypatch.setattr(service, "AGAIN_S", 0.01)
    monkeypatch.setattr(Keeper, "tick", look)
    monkeypatch.setattr(service, "scheduled_wait", wait)
    with pytest.raises(Ended):
        asyncio.run(service.run(held, lambda line: None))
    return at


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_the_keeper_says_at_its_start_that_it_is_there_and_sends_each_alert_line_to_the_topic_of_its_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Connection, "refusals", 1)

    with topic() as drill:
        run_until(monkeypatch, told(tmp_path, monkeypatch, drill.url), 2, 4, drill)

    assert [(path, title, login) for path, title, login, _ in drill.posted] == [
        ("/anton-drill", "Stream keeper: started", LOGIN),
        ("/anton-drill", "Stream keeper: no server takes the keeper's connection", LOGIN),
        ("/anton-drill", "Stream keeper: look failed", LOGIN),
        ("/anton-drill", "Stream keeper: would repair KV_hub-leases", LOGIN),
    ]
    started, refused, failed, would = (said for _, _, _, said in drill.posted)
    assert (started["look_only"], started["keeps"]) == (False, service.KEEPS)
    assert refused["why"] == "OSError('no server listens yet')"
    assert failed["why"] == "ValueError('a page that is no page')" and would["copies"] == 2
    assert all("at" in said and "alert" not in said and "step" not in said for _, _, _, said in drill.posted)
    assert journal(tmp_path) == [
        ("", "started"),
        ("", "no server takes the keeper's connection"),
        ("", "look failed"),
        ("KV_hub-leases", "would repair"),
        ("KV_hub-leases", "seen"),
    ]


@pytest.mark.wall_clock
@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_a_topic_that_is_slow_to_answer_holds_no_look_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with topic() as drill:
        drill.slow_s = 2.0
        at = run_until(monkeypatch, told(tmp_path, monkeypatch, drill.url), 20, 0, drill)

    assert len(at) == 20 and at[-1] - at[0] < drill.slow_s
    assert len(drill.posted) <= 1


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_an_alert_the_topic_does_not_take_is_kept_and_sent_at_a_later_look_and_the_journal_says_so_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with topic() as drill:
        keeper = Keeper(told(tmp_path, monkeypatch, drill.url))
        drill.away = True
        keeper.note("KV_kept", "waits", {"silent": ["nats-2"], "alert": True})
        for _ in range(3):
            asyncio.run(keeper.deliver())
        keeper.note("", "silent", {"server": "nats-2", "alert": True})
        asyncio.run(keeper.deliver())
        assert drill.posted == [] and len(keeper.owed) == 2

        drill.away = False
        for _ in range(2):
            asyncio.run(keeper.deliver())

    assert drill.titles == ["Stream keeper: waits KV_kept", "Stream keeper: silent"]
    assert len(keeper.owed) == 0
    assert journal(tmp_path) == [("KV_kept", "waits"), ("", "alert not sent"), ("", "silent"), ("", "alerts sent")]
    unsent = lines(tmp_path)[1]
    assert "503" in str(unsent["why"]) and unsent["waiting"] == 1 and "alert" not in unsent


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_a_line_the_topic_refuses_for_good_is_written_down_and_holds_no_later_line_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with topic() as drill:
        drill.unfit = "KV_unfit"
        keeper = Keeper(told(tmp_path, monkeypatch, drill.url))
        keeper.note("KV_unfit", "waits", {"alert": True})
        keeper.note("KV_ключ", "waits", {"alert": True})
        asyncio.run(keeper.deliver())

    assert drill.titles == ["Stream keeper: waits KV_????"] and len(keeper.owed) == 0
    assert journal(tmp_path) == [("KV_unfit", "waits"), ("KV_ключ", "waits"), ("KV_unfit", "alert refused")]
    refused = lines(tmp_path)[2]
    assert "400" in str(refused["why"]) and refused["of"] == "waits" and "alert" not in refused


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_a_keeper_whose_settings_name_no_topic_sends_nothing_and_keeps_no_line_for_one(
    tmp_path: Path,
) -> None:
    keeper = Keeper(settings(tmp_path))

    keeper.note("KV_kept", "waits", {"alert": True})
    asyncio.run(keeper.deliver())

    assert keeper.settings.alert_url == "" and len(keeper.owed) == 0
    assert journal(tmp_path) == [("KV_kept", "waits")]


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_when_more_lines_wait_than_are_kept_the_topic_is_told_how_many_only_the_journal_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with topic() as drill:
        keeper = Keeper(told(tmp_path, monkeypatch, drill.url))
        for number in range(service.MOST_OWED + 3):
            keeper.note(f"KV_{number}", "waits", {"alert": True})
        asyncio.run(keeper.deliver())

    assert drill.titles[0] == "Stream keeper: alert lines left out" and drill.posted[0][3]["count"] == 3
    assert drill.titles[1:] == [f"Stream keeper: waits KV_{number}" for number in range(3, service.MOST_OWED + 3)]
    assert journal(tmp_path)[-1] == ("", "alert lines left out") and lines(tmp_path)[-1]["count"] == 3
