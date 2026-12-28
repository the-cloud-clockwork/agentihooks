"""A front door whose hive lost its beat stops its duties by itself, with the store unreachable; his text always passes."""

import io
import json
from types import SimpleNamespace
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import keep_going, master_checkpoints, master_coding, swarm_gates
from scripts.gates import entry, front_lease, log
from scripts.hive import front_beat
from scripts.storage.errors import StoreGone
from scripts.swarm import hook_redis
from scripts.swarm.store import MASTER, SLAVE, RedisStore
from scripts.swarm_v2 import lease_file, stand_in
from tests.swarm.test_master_hive_failover import NOW, hive, seated
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit

MAIL = "mcp__gateway-tools__notifications-send_email"
SECOND = stand_in.Candidate("master-2@sw", "spare")
LASTS = 240


@pytest.fixture
def rig(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> SimpleNamespace:  # noqa: F811
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(front_lease.FrontLease, "default_mode", "enforce")
    now = [1000.0]
    monkeypatch.setattr(lease_file, "clock", lambda: now[0])
    monkeypatch.setattr(lease_file, "boot", lambda: "this boot")
    hive(store, "root")
    front, slave = seated(store, on="root"), seated(store, SLAVE, on="root", lane=SLAVE)
    second = seated(store, "master-2", on="root")
    found = SimpleNamespace(now=now, store=store, front=front, slave=slave, second=second)

    def reach(up: bool) -> None:
        def client(environ: Any = None) -> Any:
            if not up:
                raise StoreGone("the store is unreachable")
            return store.redis

        monkeypatch.setattr(hook_redis, "client", client)

    def act_as(agent: Any) -> None:
        monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent.name)
        monkeypatch.setenv("AGENTIHOOKS_SWARM_LANE", agent.lane)
        monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", agent.task)

    def beat() -> None:
        front_beat.renew(store.redis, "root")

    found.reach, found.act_as, found.beat = reach, act_as, beat
    reach(False)
    act_as(front)
    beat()
    return found


def mail() -> str | None:
    return swarm_gates.pretool(MAIL, {"to": "him", "subject": "status"}, "s1")


def bash(command: str) -> str | None:
    return swarm_gates.pretool("Bash", {"command": command}, "s1")


@pytest.mark.feature("front-door-lease")
def test_the_mail_passes_at_239_seconds_and_is_refused_at_240_with_the_store_unreachable(rig: SimpleNamespace) -> None:
    rig.now[0] += LASTS - 1
    assert mail() is None
    rig.now[0] += 1
    refused = mail()
    assert refused and "master@sw" in refused and "agentihooks swarm sw acting" in refused


@pytest.mark.parametrize(
    "command",
    [
        "agentihooks progress-email due agentihooks",
        "agentihooks progress-email lock agentihooks",
        "cd /repo && agentihooks progress-email renew agentihooks",
        "agentihooks duty-state claim sw nudge",
        "agentihooks ledger --slug sw say 'on it'",
        "agentihooks api --slug=sw --as master@1 say 'on it'",
    ],
)
@pytest.mark.feature("front-door-lease")
def test_the_front_door_commands_stop_with_the_lease(rig: SimpleNamespace, command: str) -> None:
    assert bash(command) is None
    rig.now[0] += LASTS
    assert bash(command)


@pytest.mark.parametrize(
    "command",
    [
        "ls",
        "agentihooks progress-email sent agentihooks",
        "agentihooks progress-email read agentihooks",
        "agentihooks duty-state release sw nudge",
        "agentihooks api --slug sw --as master@1 ack",
        "agentihooks api --slug sw comment tasks/t1 say",
        "agentihooks msg reply abc 'done'",
        "echo agentihooks progress-email lock agentihooks",
        "agentihooks",
    ],
)
@pytest.mark.feature("front-door-lease")
def test_every_other_command_passes_without_a_lease(rig: SimpleNamespace, command: str) -> None:
    rig.now[0] += LASTS
    assert bash(command) is None


@pytest.mark.feature("front-door-lease")
def test_another_mail_free_tool_passes_without_a_lease(rig: SimpleNamespace) -> None:
    rig.now[0] += LASTS
    assert swarm_gates.pretool("mcp__gateway-tools__github-get_me", {}, "s1") is None


@pytest.mark.feature("front-door-lease")
def test_the_slave_stops_with_its_master_and_master_two_does_not(rig: SimpleNamespace) -> None:
    rig.now[0] += LASTS
    rig.act_as(rig.slave)
    assert mail()
    rig.act_as(rig.second)
    assert mail() is None


@pytest.mark.feature("front-door-lease")
def test_a_stopped_hive_service_beside_a_live_session_stops_the_duties_until_it_beats_again(
    rig: SimpleNamespace,
) -> None:
    for _ in range(3):
        rig.now[0] += LASTS - 1
        rig.beat()
        assert mail() is None
    rig.now[0] += LASTS
    assert mail()
    rig.beat()
    assert mail() is None


@pytest.mark.feature("front-door-lease")
def test_another_acting_seat_is_named_and_the_front_door_acts_again_once_it_closed(rig: SimpleNamespace) -> None:
    redis = rig.store.redis
    stand_in.open_record(redis, "sw", 0, SECOND, "root", "root is silent", NOW)
    rig.beat()
    refused = mail()
    assert refused and SECOND.seat in refused
    stand_in.close_record(redis, "sw", 1, NOW)
    rig.beat()
    assert mail() is None


@pytest.mark.feature("front-door-lease")
def test_a_lease_of_an_earlier_boot_has_run_out(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease_file, "boot", lambda: "next boot")
    rig.now[0] = 5.0
    assert mail()


@pytest.mark.feature("front-door-lease")
def test_with_no_file_the_record_decides(rig: SimpleNamespace) -> None:
    lease_file.path("sw").unlink()
    rig.reach(True)
    assert mail() is None
    stand_in.open_record(rig.store.redis, "sw", 0, SECOND, "root", "root is silent", NOW)
    refused = mail()
    assert refused and SECOND.seat in refused


@pytest.mark.feature("front-door-lease")
def test_with_no_file_and_no_store_the_call_passes_and_the_log_says_so(rig: SimpleNamespace) -> None:
    lease_file.path("sw").unlink()
    assert mail() is None
    assert [(row["gate"], row["kind"]) for row in log.recent("sw")] == [("front-lease", "fail-open")]


@pytest.mark.feature("front-door-lease")
def test_a_master_seated_by_hand_stops_too(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SWARM", "AGENT_NAME", "SWARM_LANE", "SWARM_TASK"):
        monkeypatch.delenv(f"AGENTIHOOKS_{name}")
    rig.now[0] += LASTS
    assert mail() is None
    master_coding.record_seat("s1", "sw", rig.front.name)
    assert mail()


@pytest.mark.feature("front-door-lease")
def test_in_log_mode_nothing_is_refused_and_the_call_is_on_the_log(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(front_lease.FrontLease, "default_mode", "observe")
    rig.now[0] += LASTS
    assert mail() is None
    assert prompt(monkeypatch, True) == []
    [row] = log.recent("sw")
    assert (row["gate"], row["kind"], row["agent"], row["tool"]) == ("front-lease", "observe", rig.front.name, MAIL)


@pytest.mark.feature("front-door-lease")
def test_the_gate_refuses_by_default() -> None:
    assert entry.HOST_GATES["front-lease"].default_mode == "enforce"


def prompt(monkeypatch: pytest.MonkeyPatch, typed: bool) -> list[str]:
    """What the prompt hook adds for the lease; every other step of it is left out."""
    said: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda text, **kwargs: said.append(text))
    for step in ("_keep_typed_time", "_quick_grace", "_prompt_secrets", "_order_limits"):
        monkeypatch.setattr(hook_manager, step, lambda *args: False)
    monkeypatch.setattr(hook_manager, "_operator_words", lambda payload: "typed" if typed else "")
    monkeypatch.setattr(keep_going, "tell", lambda payload, typed: None)
    monkeypatch.setattr(master_checkpoints, "prompt", lambda payload, typed: None)

    def run(name: str, step: Any, *args: Any) -> None:
        if name == "front_lease":
            step(*args)

    budget: Any = SimpleNamespace(run=run)
    hook_manager._prompt_steps(budget, {"session_id": "s1", "prompt": "how is it going"}, "s1")
    return said


@pytest.mark.feature("front-door-lease")
def test_his_text_passes_and_one_line_tells_the_master_it_does_not_act(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert prompt(monkeypatch, True) == []
    rig.now[0] += LASTS
    [line] = prompt(monkeypatch, True)
    assert "Answer him" in line and "\n" not in line
    assert prompt(monkeypatch, False) == []
    rig.act_as(rig.second)
    assert prompt(monkeypatch, True) == []


@pytest.mark.parametrize(("chosen", "refuses"), [("enforce", True), ("observe", False), ("off", False)])
@pytest.mark.feature("front-door-lease")
def test_the_line_beside_his_text_and_the_refusal_follow_one_mode(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, chosen: str, refuses: bool
) -> None:
    monkeypatch.setattr(front_lease.FrontLease, "default_mode", "observe" if refuses else "enforce")
    monkeypatch.setenv("AGENTIHOOKS_GATE_FRONT_LEASE", chosen)
    rig.now[0] += LASTS
    assert (bool(mail()), bool(prompt(monkeypatch, True))) == (refuses, refuses)


@pytest.mark.feature("front-door-lease")
def test_the_gate_entry_judges_the_same_call(rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    call = json.dumps({"tool_name": MAIL, "tool_input": {}, "session_id": "s1"})
    assert entry.main(["front-lease"], io.StringIO(call)) == 0
    rig.now[0] += LASTS
    assert entry.main(["front-lease"], io.StringIO(call)) == 2
    assert "master@sw" in capsys.readouterr().err


@pytest.mark.feature("front-door-lease")
def test_the_seats_of_the_pair_are_the_lanes_of_the_front_door() -> None:
    assert (MASTER, SLAVE) == front_lease.PAIR


@pytest.mark.feature("front-door-lease")
def test_the_live_check_plays_the_lease_and_fails_once_it_never_ends(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.feature_checks import front_door_lease
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["front-door-lease"] is front_door_lease.stops_and_returns
    assert front_door_lease.main() == 0
    monkeypatch.setattr(lease_file, "holds", lambda lease: True)
    assert front_door_lease.main() == 1
    assert "FAIL" in capsys.readouterr().out


@pytest.mark.feature("front-door-lease")
def test_the_live_check_fails_if_a_replaced_master_can_renew(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import front_door_lease
    from scripts.swarm import seat_fence

    assert front_door_lease.main() == 0
    monkeypatch.setattr(seat_fence, "replaced", lambda *args: False)
    assert front_door_lease.main() == 1
