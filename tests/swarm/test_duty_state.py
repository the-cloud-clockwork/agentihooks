"""What the resource check and the task completion check keep between rounds is in the swarm store, alike on every
computer."""

import io
import re
import shlex
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import cli_delegates
from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.swarm import duty_state, seat_crons, store
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
RESOURCES, COMPLETION = "27,57 * * * *", "19,49 * * * *"
Command = Callable[..., tuple[int, str]]
Move = Callable[[str], Path]


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    made = StoreDouble()
    RedisStore(made).create(SwarmConfig(SLUG, "/dev/repo", 2, 1))
    return made


@pytest.fixture
def move(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Move:
    """Puts the test on another computer, each with its own home and name."""

    def to(computer: str) -> Path:
        home = tmp_path / computer
        home.mkdir(exist_ok=True)
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setattr(duty_state, "socket", SimpleNamespace(gethostname=lambda: computer))
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", f"slave-of-{computer}")
        return home

    return to


@pytest.fixture
def duty(redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Command:
    monkeypatch.setattr(store, "connect", lambda: RedisStore(redis))

    def run(action: str, what: str, given: str = "", slug: str = SLUG) -> tuple[int, str]:
        command = cli_delegates.delegated_cli(["duty-state"])
        assert command is not None
        monkeypatch.setattr("sys.stdin", io.StringIO(given))
        capsys.readouterr()
        code = command([action, slug, what])
        return code, capsys.readouterr().out

    return run


def file(home: Path, name: str, text: str) -> Path:
    path = home / ".agentihooks" / "swarm" / SLUG / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def crons(redis: Any, computer: str, home: Path) -> dict[str, str]:
    """The texts of the swarm's seat crons once a start on that computer ensured them."""
    on = Scheduler(RedisStateStore(redis, "scheduler"), machine=computer)
    seat_crons.ensure(on, SwarmConfig(SLUG, "/dev/repo", 2, 1), home)
    views: list[dict[str, Any]] = commands.entries(on, "cron")
    return {view["expression"]: view["payload"] for view in views}


@pytest.mark.feature("seat-duty-state-in-store")
@pytest.mark.parametrize("what", ["log", "readings"])
def test_a_round_on_another_computer_goes_on_after_the_entry_of_the_first(move: Move, duty: Command, what: str) -> None:
    move("workstation")
    assert duty("append", what, "load 4\n")[0] == 0
    assert not list(move("hive").iterdir())
    assert "slave-of-workstation on workstation: load 4\n" in duty("read", what)[1]
    duty("append", what, "load 5")
    move("workstation")
    first, second = duty("read", what)[1].splitlines()
    assert first.endswith("slave-of-workstation on workstation: load 4")
    assert second.endswith("slave-of-hive on hive: load 5")


@pytest.mark.feature("seat-duty-state-in-store")
def test_the_report_of_one_computer_is_replaced_whole_on_the_other(move: Move, duty: Command) -> None:
    move("workstation")
    duty("write", "report", "task 1: half done\ntask 2: proven\n")
    move("hive")
    assert duty("read", "report") == (0, "task 1: half done\ntask 2: proven\n")
    duty("write", "report", "task 1: proven\n")
    move("workstation")
    assert duty("read", "report") == (0, "task 1: proven\n")


@pytest.mark.feature("seat-duty-state-in-store")
@pytest.mark.parametrize(
    ("what", "name"),
    [
        ("list", "completion/list.md"),
        ("report", "completion/report.md"),
        ("log", "completion/log.md"),
        ("readings", "master/resource-check.log"),
    ],
)
def test_the_file_of_one_computer_comes_over_once_and_stays_as_it_was(
    move: Move, duty: Command, what: str, name: str
) -> None:
    path = file(move("workstation"), name, "kept before\n")
    assert duty("read", what) == (0, "kept before\n")
    move("hive")
    assert duty("read", what) == (0, "kept before\n")
    move("workstation")
    path.write_text("edited later\n")
    assert duty("read", what) == (0, "kept before\n")
    assert path.read_text() == "edited later\n"


@pytest.mark.feature("seat-duty-state-in-store")
def test_an_empty_file_on_the_computer_that_asks_first_hides_nothing(move: Move, duty: Command) -> None:
    file(move("hive"), "completion/list.md", "")
    assert duty("read", "list") == (0, "")
    file(move("workstation"), "completion/list.md", "ledger sw\n")
    duty("read", "list")
    move("hive")
    assert duty("read", "list") == (0, "ledger sw\n")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_line_of_the_list_is_stored_once_and_a_removed_one_stays_out(move: Move, duty: Command) -> None:
    file(move("workstation"), "completion/list.md", "ledger sw\n")
    duty("append", "list", "ledger sw\nthe lab doc\nthe lab doc\n")
    move("hive")
    duty("append", "list", " the lab doc \n")
    assert duty("read", "list") == (0, "ledger sw\nthe lab doc\n")
    duty("remove", "list", "ledger sw\nthe lab doc\n")
    move("workstation")
    assert duty("read", "list") == (0, "")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_claim_is_refused_on_the_other_computer_until_its_holder_releases_it(move: Move, duty: Command) -> None:
    move("workstation")
    assert duty("claim", "resource check") == (0, "claimed\n")
    assert duty("claim", "resource check") == (0, "claimed\n")
    move("hive")
    assert duty("claim", "resource check") == (1, "refused\n")
    assert duty("claim", "completion round") == (0, "claimed\n")
    duty("release", "resource check")
    assert duty("claim", "resource check") == (1, "refused\n")
    move("workstation")
    duty("release", "resource check")
    move("hive")
    assert duty("claim", "resource check") == (0, "claimed\n")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_claim_left_for_thirty_minutes_is_free_again(
    move: Move, duty: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_800_000_000.0
    monkeypatch.setattr(duty_state, "time", SimpleNamespace(time=lambda: now))
    move("workstation")
    duty("claim", "task 7")
    move("hive")
    now += 30 * 60 - 1
    assert duty("claim", "task 7") == (1, "refused\n")
    now += 1
    assert duty("claim", "task 7") == (0, "claimed\n")
    move("workstation")
    assert duty("claim", "task 7") == (1, "refused\n")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_claim_taken_again_by_its_holder_lasts_another_thirty_minutes(
    move: Move, duty: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_800_000_000.0
    monkeypatch.setattr(duty_state, "time", SimpleNamespace(time=lambda: now))
    move("workstation")
    duty("claim", "completion round")
    now += 29 * 60
    duty("claim", "completion round")
    move("hive")
    now += 29 * 60
    assert duty("claim", "completion round") == (1, "refused\n")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_session_with_no_agent_name_claims_nothing(
    move: Move, duty: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    move("workstation")
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME")
    assert duty("claim", "resource check") == (2, "")
    move("hive")
    assert duty("claim", "resource check") == (0, "claimed\n")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_long_log_drops_its_oldest_whole_lines(move: Move, duty: Command, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(duty_state, "KEPT_CHARS", 100)
    file(move("workstation"), "completion/log.md", "".join(f"round {number}\n" for number in range(40)))
    duty("append", "log", "the newest")
    text = duty("read", "log")[1]
    assert len(text) <= 100 and re.match(r"round \d+\n", text)
    assert text.endswith(": the newest\n")


@pytest.mark.feature("seat-duty-state-in-store")
@pytest.mark.parametrize(("action", "what"), [("write", "report"), ("append", "log"), ("append", "list")])
def test_nothing_given_is_refused_and_changes_nothing(move: Move, duty: Command, action: str, what: str) -> None:
    move("workstation")
    duty(action, what, "kept\n")
    before = duty("read", what)
    assert duty(action, what, " \n") == (2, "")
    assert duty("read", what) == before


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_state_that_cannot_be_read_is_an_error_and_never_an_empty_text(
    move: Move, duty: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    move("workstation")
    assert duty("read", "list", slug="other") == (2, "")

    def unreachable() -> RedisStore:
        raise store.Unreachable("Redis is unreachable")

    monkeypatch.setattr(store, "connect", unreachable)
    assert duty("read", "list") == (2, "")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_text_takes_only_its_own_actions(move: Move, duty: Command) -> None:
    move("workstation")
    for action, what in (("write", "log"), ("write", "list"), ("remove", "report"), ("read", "claims")):
        with pytest.raises(SystemExit):
            duty(action, what, "text")


@pytest.mark.feature("seat-duty-state-in-store")
def test_a_start_on_another_computer_wants_the_resource_check_once_the_store_has_readings(
    redis: Any, move: Move, duty: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    hive = move("hive")
    assert RESOURCES not in crons(redis, "hive", hive)
    workstation = move("workstation")
    file(workstation, "master/resource-check.log", "load 4\n")
    file(workstation, "completion/list.md", "ledger sw\n")
    text = crons(redis, "workstation", workstation)[RESOURCES]
    move("hive")
    assert duty("read", "readings") == (0, "load 4\n")
    assert duty("read", "list") == (0, "ledger sw\n")
    assert crons(redis, "hive", hive)[RESOURCES] == text
    assert not list(hive.iterdir())


@pytest.mark.feature("seat-duty-state-in-store")
@pytest.mark.parametrize(
    ("expression", "claimed", "kept"),
    [
        (RESOURCES, "resource check", {"read readings", "append readings"}),
        (COMPLETION, "completion round", {"read list", "read report", "read log", "write report", "append log"}),
    ],
)
def test_each_duty_claims_its_round_first_and_names_only_commands_that_work(
    redis: Any,
    move: Move,
    duty: Command,
    monkeypatch: pytest.MonkeyPatch,
    expression: str,
    claimed: str,
    kept: set[str],
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    home = move("workstation")
    file(home, "master/resource-check.log", "load 4\n")
    text = crons(redis, "workstation", home)[expression]
    assert str(home) not in text and "unless it says claimed, stop" in text
    found = re.findall(r"agentihooks duty-state (\w+ sw (?:'[^']+'|\w+))", text)
    named = [(action, what) for action, _, what in map(shlex.split, found)]
    assert named[0] == ("claim", claimed) and named[-1] == ("release", claimed)
    assert kept <= {f"{action} {what}" for action, what in named}
    for action, what in named:
        assert duty(action, what, "text")[0] == 0
