"""Every place that opens a Redis client is known, so none reads the swarm's keys past the gate that moves them to NATS."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLLOWS = {
    "scripts/feature_checks/swarm_without_redis.py": "wrapped by StoreClient, over an address where no Redis is",
    "scripts/hive/daemon.py": "wrapped by store.following",
    "scripts/swarm/hook_redis.py": "wrapped by hook_records.follow",
    "scripts/swarm/redis_budget.py": "copies a plain client only and hands one that follows the gate back as it is",
    "scripts/swarm/store.py": "wrapped by store.following",
    "scripts/swarm_v2/herdr/publications.py": "wrapped by store.following",
}
OTHER_DATA = {
    "hooks/_redis.py": "the client shared_client takes at REDIS_URL while the records are off",
    "scripts/swarm/fresh_checks.py": "fails a call on purpose at an address where no Redis is, and reads no key",
    "scripts/swarm_v2/api/readiness.py": "asks whether the Redis server answers, and reads no key",
}

HOOKS_CLIENT = {
    "scripts/feature_checks/removed_hook_text.py": "puts none in its place in the process it starts, so it opens none",
    "scripts/status_checker.py": "shows whether the Redis at REDIS_URL answers",
    "scripts/swarm/fresh_checks.py": "puts a mock in its place and fails when a hook asks for it, so it opens none",
    "scripts/swarm/store.py": "shared_client, which takes it only while the records are switched off",
}


def opens_redis(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Attribute) and node.attr == "from_url":
            return True
        if isinstance(node, ast.Call):
            called = node.func
            name = called.id if isinstance(called, ast.Name) else getattr(called, "attr", "")
            if name in ("Redis", "StrictRedis"):
                return True
    return False


@pytest.mark.feature("redis-clients-follow-the-gate")
def test_every_place_that_opens_redis_follows_the_gate_or_holds_other_data() -> None:
    found = {
        str(path.relative_to(ROOT))
        for folder in ("hooks", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if "Redis" in path.read_text() and opens_redis(path)
    }
    assert {name for name in found if not name.startswith("scripts/ci_lab/")} == {*FOLLOWS, *OTHER_DATA}


@pytest.mark.feature("redis-clients-follow-the-gate")
def test_only_known_places_outside_the_hooks_take_the_hooks_own_client() -> None:
    found = {
        str(path.relative_to(ROOT)) for path in (ROOT / "scripts").rglob("*.py") if "get_redis" in path.read_text()
    }
    assert found == {*HOOKS_CLIENT}
