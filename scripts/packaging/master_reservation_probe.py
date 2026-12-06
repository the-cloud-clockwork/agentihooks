"""Swarm smoke probe: a worker is refused on a master login account past its reservation line, a master routes there,
and the closure stays latched in Redis after the master leaves."""

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping

from scripts import claude_quota_balancer as balancer
from scripts.routing import place, reservation
from scripts.routing.settings import open_store
from scripts.swarm import capacity
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import redis_client  # pyright: ignore[reportUnknownVariableType]

ACCOUNT = "shared"
WEEK_USED = 72.0
DAY = 86_400


def _reading(now: float) -> balancer.ProbeResult:
    five = balancer.QuotaWindow(10.0, int(now) + 600)
    week = balancer.QuotaWindow(WEEK_USED, int(now) + DAY)
    return balancer.ProbeResult(ACCOUNT, "allowed", "NORMAL", 90.0, five, week)


def _live_master(environ: Mapping[str, str]) -> subprocess.Popen[bytes]:
    sleep = shutil.which("sleep") or "/bin/sleep"
    marked = {**environ, f"AH_ROUTE_INTERACTIVE_{ACCOUNT}": "1"}
    return subprocess.Popen(["claude", "3600"], executable=sleep, env=marked)


def _route(environ: Mapping[str, str], agent: str, now: float) -> str:
    seated = {**environ, "AGENTIHOOKS_AGENT_NAME": agent, f"AH_CC_TOKEN_{ACCOUNT}": "smoke"}
    try:
        decision = balancer.select_credential(seated, sessions={}, now=now)
    except balancer.RoutingError:
        return ""
    return decision.credential.account if decision.credential else ""


def _closed(environ: Mapping[str, str], now: float) -> capacity.Account:
    row = capacity.Account("claude", ACCOUNT, "OPEN", 1, 90.0, 100 - WEEK_USED, 6, int(now) + DAY)
    return capacity.reserved_accounts([row], environ)[0]


def main() -> int:
    """Run the probe against the Redis the environment names and print each observed outcome."""
    now = time.time()
    environ = dict(os.environ)
    client = place._client(environ)  # pyright: ignore[reportPrivateUsage]
    open_store(client, environ).set("master-account-claude", ACCOUNT, "smoke", now)

    def collect(*args: object, **kwargs: object) -> tuple[list[balancer.ProbeResult], str]:
        return [_reading(now)], "live"

    setattr(balancer, "collect_results", collect)
    master = _live_master(environ)
    try:
        held = reservation.current("claude", environ)
        assert held is not None and held == reservation.Reservation("claude", ACCOUNT, 1), held
        print(f"held: {held.reason}")
        assert _route(environ, "engineer@smoke", now) == "", "a worker routed onto the reserved master login"
        print(f"worker refused on {ACCOUNT} at {WEEK_USED:g}% of the week")
        assert _route(environ, "master@smoke", now) == ACCOUNT, "a master was refused its own login"
        print(f"master routed on {ACCOUNT}")
        row = _closed(environ, now)
        assert (row.state, row.cap) == ("CLOSED", 0), row
    finally:
        master.kill()
        master.wait()
    key = f"{ROOT}:reserved-closed:claude:{ACCOUNT}"
    assert redis_client(environ).ttl(key) > 0, key
    latched = _closed(environ, now)
    assert (latched.state, latched.cap) == ("CLOSED", 0), latched
    print(f"closure latched in {key} after the master left")
    return 0


if __name__ == "__main__":
    sys.exit(main())
