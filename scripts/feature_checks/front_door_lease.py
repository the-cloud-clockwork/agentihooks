"""Live check of the installed front door lease: the beat of a made up swarm's hive over a store in memory and a home of
its own, with a clock it moves itself. It reads and writes nothing of a real swarm or hive."""

import os
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

SLUG, HIVE = "probe", "home"
NOW_MS = 1_800_000_000_000


def answers() -> list[bool]:
    """Whether the gate lets the front door send mail right after a beat, one second before the lease ends, at its end,
    after the next beat, and after a beat while another seat stands in; then whether that beat still holds the lease."""
    from scripts.gates import front_lease
    from scripts.gates.base import Call, Who
    from scripts.swarm import fresh_proof, hook_redis
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import lease_file, stand_in

    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/repo", 1, 0))
    seat, now, seen = f"{MASTER}@{SLUG}", [1000.0], list[bool]()
    name: str = cast(Any, store).next_name(SLUG, MASTER)
    record = AgentRecord(name, MASTER, MASTER, seat=seat, hive=HIVE, runtime_target={"host_id": HIVE})
    store.start_execution(SLUG, record)
    store.seats.occupy(seat, name, 1)
    mail, who = Call(f"mcp__probe__{front_lease.MAIL_TOOL}"), Who(name, SLUG, MASTER, MASTER)

    def after(seconds: int, beat: bool) -> None:
        from scripts.hive import front_beat

        now[0] += seconds
        if beat:
            front_beat.renew(redis, HIVE)
        seen.append(front_lease.GATE.matches(mail) and front_lease.GATE.decide(mail, who, None).allowed)

    lasts = lease_file.lasts_s(store.config(SLUG).master_move_grace)
    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(lease_file, "clock", lambda: now[0]),
        patch.object(hook_redis, "client", return_value=redis),
    ):
        after(0, True)
        after(lasts - 1, False)
        after(1, False)
        after(0, True)
        second = stand_in.Candidate(f"{MASTER}-2@{SLUG}", "spare")
        stand_in.open_record(redis, SLUG, 0, second, HIVE, "a play", NOW_MS)
        after(0, True)
    return [*seen, stand_in.leased_by(redis, SLUG) == HIVE]


def stops_and_returns() -> bool:
    """Whether the hooks run the gate and it stops the front door at the end of its lease and while another acts."""
    from hooks.context import swarm_gates

    run: dict[str, Any] = dict(cast(Any, swarm_gates).GATES)
    return "front door lease" in run and answers() == [True, True, False, True, False, True]


def main() -> int:
    if stops_and_returns():
        print("the front door stops at the end of its lease, acts again after a beat and stops while another acts")
        return 0
    print(f"FAIL: the answers were {answers()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
