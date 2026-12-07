import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from scripts.master_login_chain import BUDGET
from scripts.swarm import master_fallback, master_seats, master_start
from scripts.swarm.runtime import SWARM_HOME, HerdrRuntime, deferring
from scripts.swarm.store import connect

LIFETIME_MS = int((BUDGET.spawn + 60) * 1000)
MODULE = "scripts.swarm.master_tick_launch"


def key(store: Any, slug: str) -> str:
    return store.key(slug, "master-tick-launch")


def pending(store: Any, slug: str) -> bool:
    return bool(store.redis.exists(key(store, slug)))


def release(store: Any, slug: str, reservation: str) -> None:
    from redis.exceptions import WatchError

    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(key(store, slug))
            if pipe.get(key(store, slug)) != reservation:
                return
            pipe.multi()
            pipe.delete(key(store, slug))
            pipe.execute()
        except WatchError:
            return


def start(slug: str, config: Any, store: Any, runtime: Any, at: int) -> list[str]:
    if result := store.redis.getdel(store.key(slug, "master-tick-result")):
        return json.loads(result)
    if any(a.state != "finished" and master_seats.is_lead(slug, a) for a in store.agents(slug)):
        return []
    if master_start.blocked(master_start.read(store, slug), at):
        return []
    held = getattr(runtime, "held", None)
    token = uuid.uuid4().hex
    reservation = json.dumps({"token": token, "epoch": held.epoch if held else None})
    if not store.redis.set(key(store, slug), reservation, nx=True, px=LIFETIME_MS):
        return []
    log: Path = SWARM_HOME / slug / "master-tick-launch.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log.open("ab") as output:
            child = subprocess.Popen(
                [sys.executable, "-P", "-m", MODULE, slug, token],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=master_fallback.launch_env(os.environ),
            )
    except OSError:
        release(store, slug, reservation)
        raise
    return [f"started detached master launch {child.pid}"]


def run(store: Any, slug: str, token: str) -> list[str]:
    from scripts.swarm import controller, lease, tick
    from scripts.swarm_v2.runtime.routed import routed

    reservation: str | None = store.redis.get(key(store, slug))
    if not reservation or json.loads(reservation)["token"] != token:
        return []
    try:
        held = lease.current(store, slug)
        expected = json.loads(reservation)["epoch"]
        if held is None or held.epoch != expected:
            actions = ["master launch refused: the controller lease changed before dispatch"]
        else:
            config = store.config(slug)
            runtime = controller.FencedRuntime(
                store,
                slug,
                held,
                routed(herdr=deferring(HerdrRuntime())),
                controller.deployment_for(config, os.environ),
            )
            with lease.held_pass(store, slug, held):
                actions = tick._master(slug, config, store, runtime, lease.now_ms(store))
        store.redis.set(store.key(slug, "master-tick-result"), json.dumps(actions), px=LIFETIME_MS)
        return actions
    except Exception as exc:
        store.redis.set(
            store.key(slug, "master-tick-result"), json.dumps([f"master launch failed: {exc}"]), px=LIFETIME_MS
        )
        raise
    finally:
        release(store, slug, reservation)


def main(argv: list[str]) -> int:
    run(connect(), argv[0], argv[1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
