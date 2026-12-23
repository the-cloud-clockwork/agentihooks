import os

REDIS_URL_ENV = "AGENTIHOOKS_HIVE_REDIS_URL"
REQUIRED = ("AGENTIHOOKS_HIVE_ID",)


def every_member(member: bool) -> tuple[str, ...]:
    # ruleid: feature-swarm-without-redis
    return (*REQUIRED, REDIS_URL_ENV) if member else ()


def members_of_a_swarm_on_redis(member: bool) -> tuple[str, ...]:
    url = () if os.environ.get("AGENTIHOOKS_SWARM_STORE") == "records" else (REDIS_URL_ENV,)
    # ok: feature-swarm-without-redis
    return (*REQUIRED, *url) if member else ()
