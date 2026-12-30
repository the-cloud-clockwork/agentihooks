from typing import Any

from scripts import seat_priority
from scripts.hive import account_priority


def missing_hive(commands: Any, request: Any) -> None:
    # ruleid: feature-seat-priority-admission-gate
    commands.zadd("hive", {request.member: 1})


def ignored_hive(commands: Any, request: Any, room: Any) -> None:
    seat_priority.judge(commands, request, room)
    # ruleid: feature-seat-priority-admission-gate
    commands.zadd("hive", {request.member: 1})


def unused_slot(redis: Any, pipe: Any, request: Any, room: Any) -> None:
    decision = seat_priority.check(redis, request, room)
    # ruleid: feature-seat-priority-admission-gate
    pipe.hset("slots", request.member, 1)


def late_slot(redis: Any, pipe: Any, request: Any, room: Any) -> None:
    # ruleid: feature-seat-priority-admission-gate
    pipe.hset("slots", request.member, 1)
    decision = seat_priority.check(redis, request, room)
    if not decision.allowed:
        return


def inert_guard(redis: Any, pipe: Any, request: Any, room: Any) -> None:
    decision = seat_priority.check(redis, request, room)
    if not decision.allowed:
        print(decision.reason)
    # ruleid: feature-seat-priority-admission-gate
    pipe.hset("slots", request.member, 1)


def missing_account(holders: Any, execution: Any) -> None:
    # ruleid: feature-seat-priority-admission-gate
    holders[execution] = _holder()


def ignored_account(value: Any, holders: Any, request: Any, room: Any) -> None:
    result = account_priority.judge(value, "hive", "execution", request, room, 1)
    # ruleid: feature-seat-priority-admission-gate
    holders["execution"] = _holder()


def granted_hive(commands: Any, request: Any, room: Any) -> None:
    if not seat_priority.judge(commands, request, room).allowed:
        return
    # ok: feature-seat-priority-admission-gate
    commands.zadd("hive", {request.member: 1})


def granted_slot(redis: Any, pipe: Any, request: Any, room: Any) -> None:
    decision = seat_priority.check(redis, request, room)
    if not decision.allowed:
        print(decision.reason)
        return
    # ok: feature-seat-priority-admission-gate
    pipe.hset("slots", request.member, 1)


def granted_successor(redis: Any, pipe: Any, request: Any, room: Any, receipts: Any) -> None:
    decision = seat_priority.check(redis, request, room, dry_run=False)
    if not decision.allowed:
        return
    for bucket, name in receipts:
        # ok: feature-seat-priority-admission-gate
        pipe.hset(bucket, name, 1)


def granted_account(value: Any, holders: Any, request: Any, room: Any) -> None:
    result = account_priority.judge(value, "hive", "execution", request, room, 1)
    if not result.allowed:
        return
    # ok: feature-seat-priority-admission-gate
    holders["execution"] = _holder()


def _holder() -> dict[str, int]:
    return {"expires_ms": 1}
