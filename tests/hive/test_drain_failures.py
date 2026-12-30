"""An error that ends a hive drain is kept in the home of the hive, which outlives the pod the drain ran in."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import auth, cli, registry, remove
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

HIVE, POD = "z54s", "z54s-worker-hive-0"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    double = StoreDouble()
    monkeypatch.setattr(cli, "redis_client", lambda: double)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: HIVE)
    monkeypatch.setattr(registry, "member_name", lambda: POD)
    return double


@pytest.fixture
def home(store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def _kept(home: Path) -> str:
    log = home / "logs" / "hive-drain-failures.log"
    return log.read_text() if log.exists() else ""


def _ends_with(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    def unforeseen_step(*_: Any) -> str:
        raise error

    monkeypatch.setattr(remove, "settle", unforeseen_step)


@pytest.mark.feature("hive-drain-failure-kept")
def test_an_unexpected_error_in_the_drain_is_kept_with_its_traceback_hive_pod_and_time(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ends_with(monkeypatch, RuntimeError("nobody foresaw this"))
    before = datetime.now(UTC).replace(microsecond=0)

    with pytest.raises(RuntimeError):
        cli.main(["drain", "--wait", "1200"])

    first, *rest = _kept(home).splitlines()
    at, told = first.split(" ", 1)
    assert before <= datetime.fromisoformat(at) <= datetime.now(UTC)
    assert told == f"the drain of hive {HIVE} on pod {POD} failed"
    assert rest[0] == "Traceback (most recent call last):"
    assert any("in unforeseen_step" in line for line in rest)
    assert rest[-1] == "RuntimeError: nobody foresaw this"


@pytest.mark.parametrize("error", [auth.HiveError("no record"), SystemExit("no login"), KeyboardInterrupt()])
@pytest.mark.feature("hive-drain-failure-kept")
def test_a_refusal_an_exit_and_an_interrupt_are_kept_too(
    home: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    _ends_with(monkeypatch, error)

    try:
        cli.main(["drain"])
    except (SystemExit, KeyboardInterrupt) as raised:
        assert raised is error

    assert type(error).__name__ in _kept(home).splitlines()[-1]


@pytest.mark.feature("hive-drain-failure-kept")
def test_a_store_that_cannot_be_reached_at_all_is_kept(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused() -> Any:
        raise ConnectionRefusedError("no store")

    monkeypatch.setattr(cli, "redis_client", refused)

    with pytest.raises(ConnectionRefusedError):
        cli.main(["drain"])

    assert _kept(home).splitlines()[-1] == "ConnectionRefusedError: no store"


@pytest.mark.feature("hive-drain-failure-kept")
def test_the_error_behind_the_error_is_kept(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    error = RuntimeError("the last one")
    error.__cause__ = ValueError("the first one")
    _ends_with(monkeypatch, error)

    with pytest.raises(RuntimeError):
        cli.main(["drain"])

    assert "ValueError: the first one" in _kept(home)


@pytest.mark.feature("hive-drain-failure-kept")
def test_a_second_failed_drain_leaves_the_first_one_readable(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for text in ("the first drain", "the second drain"):
        _ends_with(monkeypatch, RuntimeError(text))
        with pytest.raises(RuntimeError):
            cli.main(["drain"])

    kept = _kept(home)
    assert kept.index("RuntimeError: the first drain") < kept.index("RuntimeError: the second drain")


@pytest.mark.feature("hive-drain-failure-kept")
def test_the_kept_text_holds_no_environment_value_and_no_secret(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    held, lines = "value-only-the-pod-holds", "one line\nand one more"
    token, login = "ghp_" + "a1B2" * 9, "nats://worker:" + "word-of-the-worker" + "@bus"
    monkeypatch.setenv("SOME_SETTING", held)
    monkeypatch.setenv("SOME_LINES", lines)
    _ends_with(monkeypatch, RuntimeError(f"{held} {lines!r} {token} vault_token=" + f"s.short {login}:4222"))

    with pytest.raises(RuntimeError):
        cli.main(["drain"])

    last = _kept(home).splitlines()[-1]
    assert last.startswith("RuntimeError: [REDACTED:SOME_SETTING] '[REDACTED:SOME_LINES]' [REDACTED:")
    assert last.endswith("nats://[REDACTED]@bus:4222")
    leaks = (held, "and one more", token, "s.short", "word-of-the-worker")
    assert not [text for text in leaks if text in _kept(home)]


@pytest.mark.feature("hive-drain-failure-kept")
def test_a_home_that_cannot_be_written_never_hides_the_error_of_the_drain(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write_text("a file where the folder should be")
    _ends_with(monkeypatch, RuntimeError("the error of the drain"))

    with pytest.raises(RuntimeError, match="the error of the drain"):
        cli.main(["drain"])

    assert "hive drain: its error could not be kept (" in capsys.readouterr().err


@pytest.mark.feature("hive-drain-failure-kept")
def test_an_error_leaves_the_command_as_it_was_raised_and_a_refusal_still_prints_and_ends_with_1(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    error = RuntimeError("nobody foresaw this")
    _ends_with(monkeypatch, error)
    with pytest.raises(RuntimeError) as raised:
        cli.main(["drain"])
    assert raised.value is error

    _ends_with(monkeypatch, auth.HiveError("it has no record"))
    assert cli.main(["drain"]) == 1

    told = capsys.readouterr()
    assert (told.out, told.err) == ("", "hive drain refused: it has no record\n")


@pytest.mark.feature("hive-drain-failure-kept")
def test_a_failed_drain_leaves_its_mark_on_the_hive_record(
    home: Path, store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> Any:
        raise RuntimeError("the look at its agents")

    registry.update(store, HIVE, ["ui=no"])
    monkeypatch.setattr(remove, "_unhanded", broken)

    with pytest.raises(RuntimeError):
        cli.main(["drain"])

    record = registry.show(store, HIVE)
    assert record is not None
    assert (record["draining"], record["drains"][-1]["reason"]) == ("yes", registry.STOPPING)
    assert _kept(home).splitlines()[-1] == "RuntimeError: the look at its agents"


@pytest.mark.feature("hive-drain-failure-kept")
def test_a_clean_drain_keeps_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(remove, "settle", lambda *_: "drained")

    assert cli.main(["drain"]) == 0

    assert capsys.readouterr().out == "drained\n"
    assert not (home / "logs").exists()


PROOF = {"AGENTIHOOKS_SWARM_STORE": "refused", "AGENTIHOOKS_HIVE_ID": "drain-proof", "SWARM_HIVE_ID": "drain-proof"}


@pytest.fixture
def proof_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "https://hive.example:8770")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", raising=False)
    for name, value in PROOF.items():
        monkeypatch.setenv(name, value)
    return tmp_path / "home"


@pytest.mark.feature("hive-drain-failure-kept")
def test_the_failing_drain_of_a_live_proof_opens_no_store_and_is_kept(
    proof_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[int] = []
    monkeypatch.setattr("scripts.swarm.store._pooled_client", opened.append)

    assert cli.main(["drain", "--wait", "1"]) == 1

    assert opened == []
    assert "hive drain refused: " in capsys.readouterr().err
    kept = _kept(proof_env).splitlines()
    assert "the drain of hive drain-proof on pod " in kept[0]
    assert kept[-1].startswith("scripts.hive.auth.HiveError: ")


@pytest.mark.feature("hive-drain-failure-kept")
def test_the_failing_drain_of_a_live_proof_writes_no_record_even_where_the_store_answers(
    proof_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    double: Any = StoreDouble()
    registry.update(double, HIVE, ["ui=no"])
    held = {key: double.dump(key) for key in double.keys("*")}
    monkeypatch.setattr(cli, "redis_client", lambda: double)

    assert cli.main(["drain", "--wait", "1"]) == 1

    assert held
    assert {key: double.dump(key) for key in double.keys("*")} == held
    first, *_, last = _kept(proof_env).splitlines()
    assert "the drain of hive drain-proof on pod " in first
    assert last.endswith("HiveError: hive [REDACTED:AGENTIHOOKS_HIVE_ID] has no record to drain")
