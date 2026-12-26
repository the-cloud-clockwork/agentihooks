from fnmatch import fnmatchcase

import pytest

from scripts.hive import auth
from scripts.swarm.keyspace import ROOT

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_member_grant_allows_own_scheduler_unlink_and_refuses_foreign_writes() -> None:
    """The member's NATS login is granted auth.writable_keys, whose own-hive pattern covers its scheduler wake keys
    and no other member's or the keyspace's shared ones."""
    patterns = auth.writable_keys("member")
    own = f"{ROOT}:hive:member:scheduler:automation:wake:old"
    foreign = f"{ROOT}:hive:other:scheduler:automation:wake:old"
    shared = f"{ROOT}:scheduler:automation:wake:old"

    assert any(fnmatchcase(own, pattern) for pattern in patterns)
    for key in (foreign, shared):
        assert not any(fnmatchcase(key, pattern) for pattern in patterns)
