import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts import owned_launches
from scripts.master_login_chain import BUDGET
from scripts.swarm import master_fallback, master_start
from scripts.swarm.runtime import SWARM_HOME, HerdrRuntime, deferring
from scripts.swarm.store import connect  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm_v2 import masters as master_seats
from scripts.swarm_v2 import stand_in

LIFETIME_MS = int((BUDGET.spawn + 60) * 1000)
MODULE = "scripts.swarm.master_tick_launch"
POLL_S = 0.2
RUNNING = "a detached launch of the front door master of swarm {slug} already runs, so no second one starts"


def key(store: Any, slug: str) -> str:
    return store.key(slug, "master-tick-launch")


def pending(store: Any, slug: str) -> bool:
    return bool(store.redis.exists(key(store, slug)))


def settle(store: Any, slug: str) -> None:
    ends = time.monotonic() + LIFETIME_MS / 1000
    while pending(store, slug) and time.monotonic() < ends:
        time.sleep(POLL_S)


def release(store: Any, slug: str, reservation: str, actions: list[str] | None = None) -> None:
    from scripts.storage.errors import Changed

    result = store.key(slug, "master-tick-result")
    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(key(store, slug))
            if pipe.get(key(store, slug)) != reservation:
                return
            unread: list[str] = json.loads(pipe.get(result) or "[]") if actions is not None else []
            pipe.multi()
            if actions is not None:
                pipe.set(result, json.dumps([*unread, *actions]), px=LIFETIME_MS)
            pipe.delete(key(store, slug))
            pipe.execute()
        except Changed:
            return


def start(slug: str, config: Any, store: Any, runtime: Any, at: int, forced: bool = False) -> list[str]:
    if config.state in ("stopping", "stopped"):
        return []
    if not forced and (result := store.redis.getdel(store.key(slug, "master-tick-result"))):
        return json.loads(result)
    if any(a.state != "finished" and master_seats.is_lead(slug, a) for a in store.agents(slug)):  # pyright: ignore[reportUnknownMemberType]
        return []
    if master_start.blocked(master_start.read(store, slug), at):  # pyright: ignore[reportUnknownMemberType]
        return []
    if refused := stand_in.refusal(store, slug, at):
        return [refused]
    held = getattr(runtime, "held", None)
    token = uuid.uuid4().hex
    asked = {"forced": True, "deployment": getattr(runtime, "deployment", None)} if forced else {}
    reservation = json.dumps({"token": token, "epoch": held.epoch if held else None, **asked})
    if not store.redis.set(key(store, slug), reservation, nx=True, px=LIFETIME_MS):
        return [RUNNING.format(slug=slug)] if forced else []
    log: Path = SWARM_HOME / slug / "master-tick-launch.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as output:
            child = owned_launches.job(
                lambda: subprocess.Popen(
                    [sys.executable, "-P", "-m", MODULE, slug, token],
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=master_fallback.launch_env(os.environ),
                )
            )
    except OSError:
        release(store, slug, reservation)
        raise
    return [f"started detached master launch {child.pid}"]


def run(store: Any, slug: str, token: str, launcher: Callable[[], Any] | None = None) -> list[str]:
    from scripts.swarm import controller, lease, tick
    from scripts.swarm_v2.runtime.routed import routed

    reservation: str | None = store.redis.get(key(store, slug))
    if not reservation or json.loads(reservation)["token"] != token:
        return []
    asked: dict[str, Any] = json.loads(reservation)
    actions: list[str] = []
    try:
        held = lease.current(store, slug)
        if held is None or held.epoch != asked["epoch"]:
            actions = ["master launch refused: the controller lease changed before dispatch"]
        else:
            config = store.config(slug)
            runtime = controller.FencedRuntime(
                store,
                slug,
                held,
                launcher() if launcher else routed(herdr=deferring(HerdrRuntime())),
                asked.get("deployment") or controller.deployment_for(config, os.environ),
            )
            with lease.held_pass(store, slug, held):
                forced = bool(asked.get("forced"))
                actions = tick._master(slug, config, store, runtime, lease.now_ms(store), forced=forced)  # pyright: ignore[reportPrivateUsage]
        return actions
    except Exception as exc:
        actions = [f"master launch failed: {exc}"]
        raise
    finally:
        release(store, slug, reservation, actions)


def main(argv: list[str]) -> int:
    run(connect(), argv[0], argv[1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
