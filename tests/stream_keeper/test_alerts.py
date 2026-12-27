import asyncio
import base64
import http.server
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from scripts import ntfy
from scripts.stream_keeper import service
from scripts.stream_keeper.service import Keeper, Settings
from tests.stream_keeper.test_kept_streams import lines
from tests.stream_keeper.test_service import journal, settings

LOGIN = "Basic " + base64.b64encode(b"writer:word").decode()


@dataclass
class Topic:
    """A stand in for the topic server: it keeps what was posted to it and refuses while it is `away`."""

    url: str = ""
    away: bool = False
    posted: list[tuple[str, str | None, str | None, dict[str, object]]] = field(
        default_factory=list[tuple[str, str | None, str | None, dict[str, object]]]
    )


@contextmanager
def topic() -> Iterator[Topic]:
    found = Topic()

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if not found.away:
                found.posted.append((self.path, self.headers["Title"], self.headers["Authorization"], json.loads(body)))
            self.send_response(503 if found.away else 200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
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
    return replace(settings(tmp_path), alert_url=url)


class Ended(Exception):
    """Ends the keeper's run from inside a wait."""


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_the_keeper_says_at_its_start_that_it_is_there_and_sends_each_alert_line_to_the_topic_of_its_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits = list[float]()

    class Connection:
        async def connect(self, url: str, **options: object) -> None:
            return

        async def close(self) -> None:
            return

    async def look(self: Keeper, client: Connection, now: float) -> list[object]:
        if not waits:
            raise ValueError("a page that is no page")
        self.note("KV_hub-leases", "would repair", {"copies": 3, "alert": True})
        self.note("KV_hub-leases", "seen")
        return []

    async def wait(delay: float) -> None:
        waits.append(delay)
        if len(waits) == 2:
            raise Ended

    monkeypatch.setattr(service, "Client", Connection)
    monkeypatch.setattr(Keeper, "tick", look)
    monkeypatch.setattr(service, "scheduled_wait", wait)

    with topic() as drill, pytest.raises(Ended):
        asyncio.run(service.run(told(tmp_path, monkeypatch, drill.url), lambda line: None))

    assert [(path, title, login) for path, title, login, _ in drill.posted] == [
        ("/anton-drill", "Stream keeper: started", LOGIN),
        ("/anton-drill", "Stream keeper: look failed", LOGIN),
        ("/anton-drill", "Stream keeper: would repair KV_hub-leases", LOGIN),
    ]
    started, failed, would = (said for _, _, _, said in drill.posted)
    assert (started["look_only"], started["keeps"]) == (False, service.KEEPS)
    assert failed["why"] == "ValueError('a page that is no page')" and would["copies"] == 3
    assert all("at" in said and "alert" not in said and "step" not in said for _, _, _, said in drill.posted)
    steps = [("", "started"), ("", "look failed"), ("KV_hub-leases", "would repair"), ("KV_hub-leases", "seen")]
    assert journal(tmp_path) == steps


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

    assert [title for _, title, _, _ in drill.posted] == ["Stream keeper: waits KV_kept", "Stream keeper: silent"]
    assert keeper.owed == []
    assert journal(tmp_path) == [("KV_kept", "waits"), ("", "alert not sent"), ("", "silent"), ("", "alerts sent")]
    unsent = lines(tmp_path)[1]
    assert "503" in str(unsent["why"]) and unsent["waiting"] == 1 and "alert" not in unsent


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_a_keeper_whose_settings_name_no_topic_sends_nothing_and_keeps_no_line_for_one(
    tmp_path: Path,
) -> None:
    keeper = Keeper(settings(tmp_path))

    keeper.note("KV_kept", "waits", {"alert": True})
    asyncio.run(keeper.deliver())

    assert (keeper.settings.alert_url, keeper.owed) == ("", [])
    assert journal(tmp_path) == [("KV_kept", "waits")]


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_the_lines_kept_for_a_topic_that_stays_away_are_bounded_and_the_oldest_go_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper = Keeper(told(tmp_path, monkeypatch, "http://127.0.0.1:9/anton-drill"))

    for number in range(service.MOST_OWED + 3):
        keeper.note(f"KV_{number}", "waits", {"alert": True})

    assert [line["stream"] for line in keeper.owed] == [f"KV_{number}" for number in range(3, service.MOST_OWED + 3)]
    assert 10 <= service.MOST_OWED <= 100
