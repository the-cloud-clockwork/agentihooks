"""Live check that the installed lease renewal and refused login warning serve a swarm beside one without settings, name
that one once and still fail on a store that does not answer, played over a store in memory and a stand in inbox."""

import io
import os
from contextlib import redirect_stderr
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

GONE, SERVED, HIVE = "gone", "served", "home"
REFUSED = {1: ("probe", "0123456789ab")}


def serve_the_others() -> bool:
    """Whether two rounds of both passes renew the lease and send the item of the readable swarm alone, with one line
    on the other, and both passes raise once the store is silent."""
    from scripts.hive import front_beat, master_login_recovery, scope
    from scripts.routing import login_expiry, login_schedule
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import fresh_proof, readable_swarms
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig, SwarmError
    from scripts.swarm_v2 import stand_in

    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    store = cast(Any, RedisStore(redis))
    for slug in (GONE, SERVED):
        store.create(SwarmConfig(slug, "/repo", 1, 0, "running"))
        name, seat = store.next_name(slug, MASTER), f"{MASTER}@{slug}"
        record = AgentRecord(name, MASTER, MASTER, seat=seat, hive=HIVE, runtime_target={"host_id": HIVE})
        store.start_execution(slug, record)
        store.seats.occupy(seat, name, 1)
    redis.delete(store.key(GONE, "config"))
    inbox, log = Mock(), io.StringIO()

    def renews() -> None:
        front_beat.renew(redis, HIVE)

    def tells() -> None:
        with patch.object(master_login_recovery, "_told", set[str]()):
            cast(Any, master_login_recovery)._tell(REFUSED)

    def silent(run: Any) -> bool:
        with patch.object(RedisStore, "config", side_effect=StoreSilent("silent")):
            try:
                run()
            except StoreSilent:
                return True
        return False

    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}),
        patch.object(readable_swarms, "_LEFT_OUT", set[str]()),
        patch.object(login_schedule.store, "connect", return_value=store),
        patch.object(login_expiry.store, "connect", return_value=inbox),
        patch.object(scope, "member", return_value=""),
        redirect_stderr(log),
    ):
        try:
            for run in (renews, tells) * 2:
                run()
        except SwarmError:
            return False
        leased = [stand_in.leased_by(redis, slug) for slug in (GONE, SERVED)]
        told = [sent.args[1] for sent in inbox.send.call_args_list]
        named = log.getvalue().count(f"swarm {GONE} left out")
        fails = silent(renews) and silent(tells)
    return leased == ["", HIVE] and told == [f"{MASTER}@{SERVED}"] * 2 and named == 1 and fails
