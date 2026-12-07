import pytest

from scripts.hive import auth
from scripts.swarm.keyspace import ROOT

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_member_grant_allows_own_scheduler_unlink_and_refuses_foreign_writes() -> None:
    import fakeredis
    from redis.exceptions import NoPermissionError

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    admin.acl_setuser(
        "hive-member",
        enabled=True,
        nopass=True,
        categories=auth.ACL_CATEGORIES,
        keys=auth._acl_keys("member"),
        channels=auth.ACL_PATTERNS,
    )
    member = fakeredis.FakeRedis(server=server, decode_responses=True, username="hive-member")
    member.auth("", username="hive-member")
    own = f"{ROOT}:hive:member:scheduler:automation:wake:old"
    foreign = f"{ROOT}:hive:other:scheduler:automation:wake:old"
    shared = f"{ROOT}:scheduler:automation:wake:old"
    for key in (own, foreign, shared):
        admin.rpush(key, "wake")
    assert member.unlink(own) == 1
    for key in (foreign, shared):
        with pytest.raises(NoPermissionError):
            member.unlink(key)
        assert admin.lrange(key, 0, -1) == ["wake"]
