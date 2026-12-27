"""Live check that the installed progress email command lets only the acting master pair send: one stand in of a made up
swarm over a store in memory and a home of its own. It sends no email and reads and writes nothing of a real swarm."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG, REPO = "probe", "probe"
NOW_MS = 1_800_000_000_000
FRONT, SECOND = ("master", "slave"), ("master-2", "slave-2")
SENDS, HOLDS = ("yes", "locked", "locked"), ("no", "refused", "refused")


def played() -> tuple[list[dict[str, tuple[str, ...]]], str]:
    """What due, lock and renew tell each seat before a stand in, while it acts and after the duties went back, and
    what renew tells the front door's slave that took its lock before the stand in opened."""
    from scripts.feature_checks import progress_email_store
    from scripts.seat_brief import sources
    from scripts.swarm import fresh_proof, progress_email
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from scripts.swarm_v2 import stand_in

    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/repo", 1, 0))
    names: dict[str, str] = {}
    for seat in (*FRONT, *SECOND):
        lane = seat.partition("-")[0]
        names[seat] = cast(Any, store).next_name(SLUG, lane)
        store.start_execution(SLUG, AgentRecord(names[seat], lane, seat, seat=f"{seat}@{SLUG}"))

    def ask(seat: str, action: str, given: dict[str, Any] | None = None) -> str:
        session = sources.RedisSeat(SLUG, names[seat], lambda: store)
        argv = ["agentihooks", "progress-email", action, REPO]
        with (
            patch.dict(os.environ, {"AGENTIHOOKS_AGENT_NAME": names[seat]}),
            patch.object(sources, "swarm_seat", Mock(return_value=session)),
        ):
            return cast(Any, progress_email_store)._command(argv, input=json.dumps(given)).stdout.strip()

    def told() -> dict[str, tuple[str, ...]]:
        found: dict[str, tuple[str, ...]] = {}
        for seat in names:
            found[seat] = tuple(ask(seat, action) for action in ("due", "lock", "renew"))
            ask(seat, "unlock")
        return found

    with (
        TemporaryDirectory() as home,
        patch.object(Path, "home", lambda: Path(home)),
        patch.object(progress_email.swarm_store, "connect", lambda: store),
    ):
        ask("master", "settings", {"enabled": True, "cadence_hours": 4})
        rounds = [told()]
        ask("slave", "lock")
        second = stand_in.Candidate(f"{SECOND[0]}@{SLUG}", "spare")
        stand_in.open_record(redis, SLUG, 0, second, "home", "a play", NOW_MS)
        late = ask("slave", "renew")
        ask("slave", "unlock")
        rounds.append(told())
        stand_in.close_record(redis, SLUG, 1, NOW_MS)
        rounds.append(told())
    return rounds, late


def only_the_acting_pair_sends() -> bool:
    """Whether the front pair, the second pair and the front pair again are told to send in turn, every other seat is
    refused, and a lock taken before the duties moved does not renew."""
    expected = [
        {seat: SENDS if seat in pair else HOLDS for seat in (*FRONT, *SECOND)} for pair in (FRONT, SECOND, FRONT)
    ]
    return played() == (expected, "refused")


def main() -> int:
    if only_the_acting_pair_sends():
        print("only the acting master pair is told to send the progress email at every step of a stand in")
        return 0
    print(f"FAIL: the seats were told {played()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
