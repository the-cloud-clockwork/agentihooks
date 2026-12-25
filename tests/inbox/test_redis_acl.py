"""Ending and saving the Redis users hives had, on a server that only records what it is asked."""

import pytest

from scripts.inbox import redis_acl
from scripts.storage.errors import StoreError, StoreGone, StoreRefused

pytestmark = pytest.mark.unit


class Server:
    def __init__(self, left: tuple[str, ...] = (), answers: bool = True, error: StoreError | None = None) -> None:
        self.left, self.answers, self.error = set(left), answers, error
        self.dropped: list[str] = []

    def smembers(self, key: str) -> set[str]:
        return set(self.left)

    def sadd(self, key: str, *names: str) -> None:
        self.left |= set(names)

    def srem(self, key: str, *names: str) -> None:
        self.left -= set(names)

    def acl_deluser(self, name: str) -> int | None:
        if not self.answers:
            return None
        self.dropped.append(name)
        return 1

    def acl_save(self) -> bool | None:
        if self.error is not None:
            raise self.error
        return True if self.answers else None


def test_ending_users_drops_the_left_over_ones_too_and_forgets_their_names() -> None:
    server = Server(left=("hive-a",))
    redis_acl.end(server, "hive-b")
    assert (server.dropped, server.left) == (["hive-a", "hive-b"], set())


def test_users_no_redis_could_drop_are_kept_for_a_later_call() -> None:
    server = Server(answers=False)
    redis_acl.end(server, "hive-a")
    assert server.left == {"hive-a"}


def test_a_redis_without_an_acl_file_has_nothing_to_save() -> None:
    error = StoreRefused(f"ERR This Redis instance is {redis_acl.NO_ACL_FILE}")
    assert redis_acl.save(Server(error=error)) is True


@pytest.mark.parametrize("error", [StoreRefused("ERR other"), StoreGone(redis_acl.NO_ACL_FILE)])
def test_any_other_failure_to_save_is_refused_with_its_cause(error: StoreError) -> None:
    with pytest.raises(redis_acl.Refused) as refused:
        redis_acl.save(Server(error=error))
    assert refused.value.__cause__ is error
