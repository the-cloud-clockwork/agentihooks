import importlib
import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from hooks.context import account_sessions, operator_words
from scripts.profiles.binding import PROMPT
from scripts.swarm.dead_resume import RESUME_TEXT

ENV = {"AGENTIHOOKS_AGENT_NAME": "engineer@relaunch", "AGENTIHOOKS_SWARM": "words-relaunch"}
SESSION = "same-conversation"
LAUNCH = f"{PROMPT}\n\n{RESUME_TEXT}"


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    running: list[subprocess.Popen[bytes]] = []
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")

    def start(*arguments: str) -> None:
        if running:
            running.pop().communicate(b"\n")
        process = subprocess.Popen([sys.executable, "-c", "input()", *arguments], stdin=subprocess.PIPE)
        running.append(process)
        monkeypatch.setattr(account_sessions, "agent_pid", lambda: process.pid)

    yield start
    for process in running:
        process.communicate(b"\n")


def _typed(text: str, now: float = 100, env: dict[str, str] | None = None) -> bool:
    return operator_words.typed({"session_id": SESSION, "prompt": text}, ENV if env is None else env, now=now)


@pytest.mark.feature("operator-words-relaunched-session")
def test_a_relaunched_conversation_excludes_its_launch_and_preserves_every_typed_text(
    started: Callable[..., None],
) -> None:
    started("--", "initial launch")
    assert not _typed("initial launch")
    assert _typed("keep his first words", 101)
    started("--resume", SESSION, "--", LAUNCH)
    assert not _typed(LAUNCH, 102)
    assert _typed("keep his resumed words", 103)
    assert _typed("keep his resumed words", 104)
    importlib.reload(operator_words)
    assert _typed(LAUNCH, 105)
    with operator_words._store() as connection:
        words = connection.execute("SELECT words FROM entries ORDER BY id").fetchall()
    assert words == [("keep his first words",), ("keep his resumed words",), ("keep his resumed words",), (LAUNCH,)]


@pytest.mark.feature("operator-words-relaunched-session")
@pytest.mark.parametrize("arguments", [("--resume", SESSION), ("--model", LAUNCH, "--resume", SESSION)])
def test_a_resume_without_a_launch_keeps_the_first_words_and_option_values(
    started: Callable[..., None], arguments: tuple[str, ...]
) -> None:
    started("--", "initial launch")
    assert not _typed("initial launch")
    started(*arguments)
    assert _typed("his first words after resuming", 101)
    assert _typed(LAUNCH, 102)


@pytest.mark.feature("operator-words-relaunched-session")
def test_a_different_first_prompt_consumes_the_process_opening_before_a_typed_copy_of_the_launch(
    started: Callable[..., None],
) -> None:
    started("--", "initial launch")
    assert not _typed("initial launch")
    started("--resume", SESSION, "--", LAUNCH)
    assert _typed("the operator typed first", 101)
    assert _typed(LAUNCH, 102)


@pytest.mark.feature("operator-words-relaunched-session")
def test_a_reused_pid_with_a_new_start_tick_has_a_new_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 123)
    monkeypatch.setattr(account_sessions, "_PROC", tmp_path)
    process = tmp_path / "123"
    process.mkdir()
    (process / "cmdline").write_bytes(b"claude\0--resume\0same-conversation\0--\0" + LAUNCH.encode() + b"\0")
    for tick in (1, 2):
        (process / "stat").write_text(f"123 (claude) {' '.join(['0'] * 19)} {tick}")
        assert not _typed(LAUNCH, 100 + tick)
        assert _typed(f"his words after start {tick}", 110 + tick)


@pytest.mark.feature("operator-words-relaunched-session")
def test_seven_days_of_filed_events_drop_only_launches(started: Callable[..., None]) -> None:
    expected: list[tuple[str, str]] = []
    events = json.loads(REPLAY)
    assert len(events) == 43
    assert sum(event["launch"] for event in events) == 31
    for name in {event["name"] for event in events}:
        operator_words._opening(name, SESSION)
    for event in events:
        text = LAUNCH if event["launch"] else f"event:{event['id']}:{event['sha256']}"
        env = {**ENV, "AGENTIHOOKS_AGENT_NAME": event["name"]}
        if event["launch"]:
            started("--resume", SESSION, "--", text)
        else:
            started("--resume", SESSION)
            expected.append((event["name"], text))
        assert _typed(text, event["at"], env) is not event["launch"]
    with operator_words._store() as connection:
        actual = connection.execute("SELECT name,words FROM entries ORDER BY id").fetchall()
    assert actual == expected
    assert len(actual) == 12


REPLAY = """
[{"id":76,"name":"agent-18","at":1798054559.6087618,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":77,"name":"agent-17","at":1798108076.067795,"sha256":"e83a18d482c5358aef7880af18b7df04b4779dc35a7408d85e68d313ce3ca3c6","launch":false},{"id":78,"name":"agent-17","at":1798108088.6697347,"sha256":"522cf0152e21273daa95031449cd2c6fbf05531d228aa5d672b03fea1e110435","launch":false},{"id":79,"name":"agent-17","at":1798108146.3506734,"sha256":"8c1c6d8668446c917ddfa9d982a02972fe04a3a84f0c283a790e3a34d686067b","launch":false},{"id":80,"name":"agent-17","at":1798108205.099329,"sha256":"e0650d7100b058acafafd5a0904f3b12269bb828f9822e29b9ff8974663ca3ba","launch":false},{"id":81,"name":"agent-17","at":1798108218.759813,"sha256":"bfae497b5948d2f4a1638ff1e0bd6186e57ab36a953949d18e6a3728d186aa6c","launch":false},{"id":82,"name":"agent-17","at":1798108802.4359295,"sha256":"e0650d7100b058acafafd5a0904f3b12269bb828f9822e29b9ff8974663ca3ba","launch":false},{"id":83,"name":"agent-17","at":1798108872.2132723,"sha256":"ac546387e010d6ce92f0895c7042fc47c49a20ee9877a51b518e48a7f7f76ed9","launch":false},{"id":84,"name":"agent-17","at":1798109161.5675018,"sha256":"c0dd40a6b0c774f2dca21db4a72f88f81bc3fc8f82773fc1fa4e5b4e0e9cc760","launch":false},{"id":85,"name":"agent-17","at":1798109201.8146002,"sha256":"2ce8423c76a3ac95b63a5707e58bf72487ae1b67c9b75c9543ccd73648976bfa","launch":false},{"id":86,"name":"agent-0","at":1798149067.5753825,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":87,"name":"agent-1","at":1798149091.4737973,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":88,"name":"agent-6","at":1798149113.7122812,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":89,"name":"agent-13","at":1798149115.1324186,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":90,"name":"agent-12","at":1798149135.6125007,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":91,"name":"agent-9","at":1798149141.1186886,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":92,"name":"agent-8","at":1798149145.0589728,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":93,"name":"agent-11","at":1798149145.6660788,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":94,"name":"agent-10","at":1798149546.1504714,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":95,"name":"agent-7","at":1798149828.95886,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":96,"name":"agent-0","at":1798154082.4737935,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":97,"name":"agent-2","at":1798154096.7661302,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":98,"name":"agent-1","at":1798154099.076545,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":99,"name":"agent-8","at":1798155005.1209753,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":100,"name":"agent-9","at":1798155009.5182626,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":101,"name":"agent-15","at":1798155010.0230017,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":102,"name":"agent-11","at":1798155017.3096938,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":103,"name":"agent-14","at":1798155078.4744565,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":104,"name":"agent-10","at":1798155093.5508971,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":105,"name":"agent-0","at":1798156791.4441795,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":106,"name":"agent-3","at":1798156809.5640604,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":107,"name":"agent-2","at":1798156825.1856272,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":108,"name":"agent-1","at":1798156833.7218597,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":109,"name":"agent-16","at":1798156837.9728608,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":110,"name":"agent-15","at":1798156843.2012978,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":111,"name":"agent-10","at":1798156849.7512367,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":112,"name":"agent-14","at":1798156855.8915348,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":113,"name":"agent-3","at":1798167178.3897872,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":114,"name":"agent-4","at":1798265290.8092785,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":115,"name":"agent-5","at":1798265294.131783,"sha256":"c8d2d136a25faa7f2338a0fbef316b266af56e4186b2ca09d94800a8c64c30e2","launch":true},{"id":116,"name":"agent-19","at":1798337688.9237514,"sha256":"46d41290b74895e827930e03f8ab256497925db69187bf150285b532f24c54c9","launch":false},{"id":117,"name":"agent-19","at":1798337800.8012617,"sha256":"7d7b559111347a0e34093b20025d27d043d8225328ef97dd5b63659636a1e26c","launch":false},{"id":118,"name":"agent-19","at":1798337841.1093817,"sha256":"481002262d7ccc33c0fbcffa297f076903c224d528a42c5d7fbb9af5de991e08","launch":false}]
"""
