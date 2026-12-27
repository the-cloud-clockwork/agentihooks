import os
import time

from scripts.swarm import gate_wait, redis_grace
from scripts.swarm.redis_grace import grace_seconds


def gives_up(client):
    # ruleid: starters-wait-for-the-record-gate
    deadline = time.monotonic() + redis_grace.grace_seconds(os.environ)
    while True:
        try:
            return client()
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)


def gives_up_by_the_wall_clock(client):
    # ruleid: starters-wait-for-the-record-gate
    until = time.time() + grace_seconds(os.environ)
    while time.time() < until:
        client()


def waits(client):
    # ok: starters-wait-for-the-record-gate
    return gate_wait.reached(client, "hive serve")


def rides_out_a_running_outage(outage):
    # ok: starters-wait-for-the-record-gate
    return redis_grace.Outage(redis_grace.grace_seconds(os.environ)).tolerated()
