import argparse
import os

from redis import Redis
from redis.exceptions import NoPermissionError

from scripts.hive import auth
from scripts.scheduler.wake_reap import UNLINK_PERSISTENT
from scripts.swarm.keyspace import ROOT


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plant-foreign-grant", action="store_true")
    plant = parser.parse_args().plant_foreign_grant
    port = int(os.environ["WAKE_PROOF_REDIS_PORT"])
    if port in (6379, 6380):
        raise ValueError("the permission proof requires its isolated CI service port")
    admin = Redis(host="127.0.0.1", port=port, decode_responses=True, socket_timeout=5)
    admin.acl_setuser(
        "hive-member",
        enabled=True,
        reset=True,
        nopass=True,
        categories=auth.ACL_CATEGORIES,
        keys=auth._acl_keys("other" if plant else "member"),
        channels=auth.ACL_PATTERNS,
    )
    member = Redis(host="127.0.0.1", port=port, username="hive-member", password="", decode_responses=True)
    own = f"{ROOT}:hive:member:scheduler:automation:wake:old"
    foreign = f"{ROOT}:hive:other:scheduler:automation:wake:old"
    shared = f"{ROOT}:scheduler:automation:wake:old"
    for key in (own, foreign, shared):
        admin.delete(key)
        admin.rpush(key, "wake")
    try:
        removed = member.eval(UNLINK_PERSISTENT, 1, own)
    except NoPermissionError:
        if not plant:
            raise
        print("planted foreign grant refused the own scheduler key")
        raise SystemExit(42)
    assert removed == 1
    assert admin.exists(own) == 0
    for key in (foreign, shared):
        try:
            member.eval(UNLINK_PERSISTENT, 1, key)
        except NoPermissionError:
            pass
        else:
            raise AssertionError("the member deleted a foreign scheduler key")
        assert admin.lrange(key, 0, -1) == ["wake"]
    admin.rpush(own, "expiring")
    admin.expire(own, 60)
    assert member.eval(UNLINK_PERSISTENT, 1, own) == 0
    assert admin.lrange(own, 0, -1) == ["expiring"]
    admin.delete(own)
    admin.set(own, "replacement")
    assert member.eval(UNLINK_PERSISTENT, 1, own) == 0
    assert admin.get(own) == "replacement"
    print("own atomic unlink allowed; foreign writes refused; expiring lists and replacement strings preserved")


if __name__ == "__main__":
    main()
