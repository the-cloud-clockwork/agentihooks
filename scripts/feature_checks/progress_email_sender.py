"""Live check that the installed progress email command keeps who sent it and that the failover grader reads that name:
two sends of a made up swarm, recorded over a store in memory and a home of its own, stand in one made up outage each.
It sends no email and reads and writes nothing of a real swarm."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch


def graded() -> tuple[str, str]:
    """Who the grader says sent the mail of an outage in which master two acts and its slave took the due check: once
    master two itself recorded the send, once the front door's slave did."""
    from scripts.feature_checks import progress_email_store, stand_in_graded
    from scripts.packaging import failover_evidence, stand_in_evidence
    from scripts.seat_brief import sources
    from scripts.swarm import fresh_proof, progress_email
    from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import masters, slave_seats

    slug, repo = stand_in_graded.SLUG, "repo"
    lab = cast(Any, fresh_proof)
    store = RedisStore(lab._lab_client(lab._LabRecords()))
    store.create(SwarmConfig(slug, f"/{repo}", 1, 0))
    front, second = masters.seats(slug, 2)

    def sender(lane: str, seat: str, hive: str) -> dict[str, Any] | None:
        """The sender a stand in reading names once the agent in that seat recorded a send."""
        name = cast(Any, store).next_name(slug, lane)
        store.start_execution(slug, AgentRecord(name, lane, seat, seat=seat, hive=hive))
        session = sources.RedisSeat(slug, name, lambda: store)
        argv = ["agentihooks", "progress-email", "sent", repo]
        with (
            patch.dict(os.environ, {"AGENTIHOOKS_AGENT_NAME": name}),
            patch.object(sources, "swarm_seat", Mock(return_value=session)),
        ):
            cast(Any, progress_email_store)._command(argv, input=json.dumps({"left": 0, "commits": []}))
        return stand_in_evidence.reading(store, slug, stand_in_graded.START_MS)["mail"]["sender"]

    def verdict(found: dict[str, Any] | None) -> str:
        record = stand_in_graded.outage()
        for reading in (*record["during"], record["after"]):
            reading["mail"]["sender"] = found
        try:
            return failover_evidence.grade(record)["mail"]
        except failover_evidence.EvidenceError as refusal:
            return str(refusal)

    with (
        TemporaryDirectory() as home,
        patch.object(Path, "home", lambda: Path(home)),
        patch.object(progress_email.swarm_store, "connect", lambda: store),
    ):
        acting = sender(MASTER, second, stand_in_graded.AWAY)
        silent = sender(SLAVE, slave_seats.slave_seat_address(slug, front), stand_in_graded.HOME)
    return verdict(acting), verdict(silent)


def kept() -> bool:
    """Whether the grader names master two from the record over the slave that took the due check, and refuses the send
    of the front door's slave, which did not act."""
    from scripts.feature_checks import stand_in_graded
    from scripts.swarm_v2 import masters, slave_seats

    front, second = masters.seats(stand_in_graded.SLUG, 2)
    silent = slave_seats.slave_seat_address(stand_in_graded.SLUG, front)
    return graded() == (second, f"mail: sent by {silent}, which did not act")


def main() -> int:
    if kept():
        print("the record of a sent progress email keeps who sent it and the failover grader reads that name")
        return 0
    print(f"FAIL: the grader said {graded()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
