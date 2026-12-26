"""Keep every test off the production swarm's key names.

Imported by the root conftest before any test module: the key prefix must be set before a swarm store binds it at
import. The store double asks refuse_production before each command; one outside the read list that names a production
key is refused and recorded, and the root conftest fails the test that sent it.
"""

import os

from tests.swarm_v2_isolation import RUN_PREFIX

os.environ["AGENTIHOOKS_SWARM_KEY_PREFIX"] = RUN_PREFIX

from scripts.swarm import keyspace  # noqa: E402

PRODUCTION = (f"{keyspace.PRODUCTION}:", "agenticore:")
READS = frozenset(
    """
    BITCOUNT BITPOS CLIENT COMMAND DBSIZE DISCARD DUMP ECHO EXEC EXISTS EXPIRETIME GET GETBIT GETRANGE HELLO HEXISTS
    HGET HGETALL HKEYS HLEN HMGET HRANDFIELD HSCAN HSTRLEN HVALS INFO KEYS LCS LINDEX LLEN LPOS LRANGE MEMORY MGET
    MULTI OBJECT PEXPIRETIME PFCOUNT PING PSUBSCRIBE PTTL PUBSUB RANDOMKEY SCAN SCARD SDIFF SELECT SINTER SINTERCARD
    SISMEMBER SMEMBERS SMISMEMBER SRANDMEMBER SSCAN STRLEN SUBSCRIBE SUNION TIME TTL TYPE UNWATCH WATCH XINFO XLEN
    XPENDING XRANGE XREAD XREVRANGE ZCARD ZCOUNT ZDIFF ZINTER ZLEXCOUNT ZMSCORE ZRANDMEMBER ZRANGE ZRANGEBYLEX
    ZRANGEBYSCORE ZRANK ZREVRANGE ZREVRANGEBYLEX ZREVRANGEBYSCORE ZREVRANK ZSCAN ZSCORE ZUNION
    """.split()
)
written: list[str] = []


class ProductionKey(RuntimeError):
    pass


def refuse_production(args: tuple[object, ...]) -> None:
    """Refuse and record a command that writes a production key; the store double asks here too."""
    command = str(args[0]).upper() if args else ""
    if not command or command in READS:
        return
    for arg in args[1:]:
        text = arg.decode(errors="replace") if isinstance(arg, bytes) else arg
        if isinstance(text, str) and text.startswith(PRODUCTION):
            written.append(text)
            raise ProductionKey(f"a test wrote the production Redis key {text}")
