import json
import signal
import time
from collections.abc import Generator
from typing import Any

import pytest

from scripts.swarm import cli, close_outcome, ledger_client
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger import ledger_workspace
from tests import own_clock
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env as cli_env
from tests.swarm.test_cli import run

pytestmark = pytest.mark.feature("done-close-bounded")
env = cli_env
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
AGENT = "engineer@a1b2c3-0001"


class Watchdog(BaseException):
    pass


@pytest.fixture(autouse=True)
def deadline(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    def expired(signum: int, frame: Any) -> None:
        raise Watchdog("the close never returned within the test watchdog")

    handler = signal.signal(signal.SIGALRM, expired)
    timer = signal.setitimer(signal.ITIMER_REAL, 30)
    if steps := getattr(cli, "close_steps", None):
        monkeypatch.setattr(steps, "STEP_SECONDS", 10.0)
        monkeypatch.setattr(steps, "TOTAL_SECONDS", 20.0)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, handler)
        signal.setitimer(signal.ITIMER_REAL, *timer)


@pytest.fixture
def closing(env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    seat_agent(store, ledger, SLUG, "t1")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", AGENT)
    monkeypatch.setattr(cli.ledger_events, "landed", lambda url: "Land t1")
    capsys.readouterr()
    return store, ledger


def never(*args: Any, **kwargs: Any) -> Any:
    assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= cli.close_steps.STEP_SECONDS
    signal.setitimer(signal.ITIMER_REAL, 0.001)
    time.sleep(60)
    pytest.fail("a never answering check returned")


@pytest.mark.parametrize(
    ("owner", "method", "step"),
    [
        ("local", "require_local", "local close proof"),
        ("ledger", "task", "read task"),
        ("review", "require_done", "review proof"),
        ("landing", "landed", "landing proof"),
        ("cli", "_require_shown", "shown proof"),
        ("ledger", "update_task", "save task"),
    ],
)
@pytest.mark.feature("done-close-bounded")
def test_an_unanswered_check_stops_and_names_its_step(
    closing: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    owner: str,
    method: str,
    step: str,
) -> None:
    store, ledger = closing
    owners = {"local": cli.done_gate, "ledger": ledger, "review": cli.review, "landing": cli.ledger_events, "cli": cli}
    monkeypatch.setattr(owners[owner], method, never)
    assert run("sw", "done", "--commit", COMMIT) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert step in output.err and "timed out" in output.err and "retry" in output.err.lower()
    assert ledger.rows["t1"]["state"] == "claimed"
    assert store.claimant("sw", "t1") == AGENT


@pytest.mark.feature("done-close-bounded")
def test_slow_checks_answer_and_every_proof_precedes_the_save(
    closing: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger = closing
    seen = []
    for owner, method, label in [
        (cli.done_gate, "require_local", "local close proof"),
        (ledger, "task", "read task"),
        (cli.done_gate, "proven", "task proof"),
        (cli.done_gate, "refuted_landing", "refuted landing proof"),
        (cli.review, "require_done", "review proof"),
        (cli.done_gate, "refuse", "landing proof"),
        (cli, "_require_shown", "shown proof"),
        (ledger, "update_task", "save task"),
    ]:
        original = getattr(owner, method)

        def checked(*args: Any, _original: Any = original, _label: str = label, **kwargs: Any) -> Any:
            assert _label in capsys.readouterr().err
            seen.append(_label)
            time.sleep(0.02)
            return _original(*args, **kwargs)

        monkeypatch.setattr(owner, method, checked)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert seen == [
        "local close proof",
        "read task",
        "task proof",
        "refuted landing proof",
        "review proof",
        "landing proof",
        "shown proof",
        "save task",
    ]
    assert ledger.rows["t1"]["state"] == "done"
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["state"] == "done"


@pytest.mark.feature("done-close-bounded")
def test_a_timed_out_write_keeps_its_operation_and_retry_checks_afresh(
    closing: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger = closing
    original = ledger.update_task
    operations = []

    def unanswered(*args: Any, **kwargs: Any) -> Any:
        operations.append(ledger_client.SENT_AS.get())
        return never()

    monkeypatch.setattr(ledger, "update_task", unanswered)
    assert run("sw", "done", "--commit", COMMIT) == 1
    output = capsys.readouterr()
    assert "unknown" in output.err.lower()
    path = ledger_workspace.folder("sw", "t1") / close_outcome.FILE
    kept = json.loads(path.read_text())
    assert kept["operation"] == operations[0]
    checked = []
    proof = cli.done_gate.refuse

    def check(*args: Any, **kwargs: Any) -> Any:
        checked.append(True)
        return proof(*args, **kwargs)

    def answered(*args: Any, **kwargs: Any) -> Any:
        operations.append(ledger_client.SENT_AS.get())
        return original(*args, **kwargs)

    monkeypatch.setattr(cli.done_gate, "refuse", check)
    monkeypatch.setattr(ledger, "update_task", answered)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert checked == [True]
    assert operations == [kept["operation"], kept["operation"]]
    assert not path.exists()
    assert ledger.rows["t1"]["state"] == "done"


@pytest.mark.feature("done-close-bounded")
def test_a_refused_proof_still_prevents_the_write(
    closing: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger = closing
    monkeypatch.setattr(cli.ledger_events, "landed", lambda url: "")
    monkeypatch.setattr(ledger, "update_task", lambda *args, **kwargs: pytest.fail("unproven close was written"))
    assert run("sw", "done", "--commit", COMMIT) == 1
    assert "not on dev" in capsys.readouterr().err
    assert ledger.rows["t1"]["state"] == "claimed"


@pytest.mark.feature("done-close-bounded")
def test_dispatcher_close_has_a_named_deadline(
    closing: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, ledger = closing
    name = "dispatcher@a1b2c3-0001"
    store.put_agent("sw", AgentRecord(name, "dispatch", "dispatcher", seat="dispatcher@sw"))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    monkeypatch.setattr(ledger, "state", never)
    assert run("sw", "done") == 1
    assert "dispatcher close" in capsys.readouterr().err
    assert next(agent for agent in store.agents("sw") if agent.name == name).state == "working"


@pytest.mark.feature("done-close-bounded")
def test_steps_share_a_total_deadline_and_restore_the_previous_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import close_steps
    from scripts.swarm.store import SwarmError

    def second() -> None:
        assert signal.getitimer(signal.ITIMER_REAL)[0] <= 10
        never()

    clock = [0.0]
    own_clock.play(monkeypatch, close_steps, monotonic=lambda: clock[0])
    monkeypatch.setattr(close_steps, "STEP_SECONDS", 15.0)
    monkeypatch.setattr(close_steps, "TOTAL_SECONDS", 20.0)
    previous = signal.getsignal(signal.SIGALRM)
    timer = signal.getitimer(signal.ITIMER_REAL)[0]
    with pytest.raises(SwarmError, match=r"second timed out within 10s \(total limit 20s\)"):
        with close_steps.bounded() as steps:
            steps.call("first", clock.__setitem__, 0, 10.0)
            steps.call("second", second)
    assert signal.getsignal(signal.SIGALRM) == previous
    assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= timer - 10
    with close_steps.bounded() as steps:
        assert steps.call("fresh retry", lambda: "answered") == "answered"
