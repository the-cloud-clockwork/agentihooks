from typing import Any

FRONT = 2**38


def _again(redis: Any, job: str, ahead: int = 0) -> None:
    redis.zadd("pending", {job: redis.incr("seq") - ahead})


def back() -> None:
    def reap(redis: Any, job: str) -> None:
        # ruleid: lab-reap-requeues-at-class-back
        _again(redis, job)

    reap(None, "")


def reap(redis: Any, job: str) -> None:
    # ok: lab-reap-requeues-at-class-back
    _again(redis, job, ahead=FRONT)


def retry(redis: Any, job: str) -> None:
    # ok: lab-reap-requeues-at-class-back
    _again(redis, job)
