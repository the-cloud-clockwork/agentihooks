import json
from typing import TYPE_CHECKING

from scripts.inbox.record_step import Script, step
from scripts.swarm.store import RedisStore

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.inbox.record_store import Commands

ENDINGS = "launch-endings"
RECORD_REFUSAL = """
local previous = redis.call('HGET', KEYS[1], ARGV[1])
local ending = cjson.decode(ARGV[2])
ending.diagnostic = not previous or cjson.decode(previous).diagnostic == true
return redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(ending))
"""


def _client(store: RedisStore) -> "StoreClient":
    return store.redis  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def record_refusal(store: RedisStore, slug: str, execution_id: str, reason: str, generation: int) -> None:
    ending, key = {"reason": reason, "generation": generation}, store.key(slug, ENDINGS)

    def body(commands: "Commands") -> int:
        previous = commands.hget(key, execution_id)
        diagnostic = previous is None or json.loads(previous).get("diagnostic") is True
        return commands.hset(key, execution_id, json.dumps({**ending, "diagnostic": diagnostic}))

    step(_client(store), body, Script(RECORD_REFUSAL, (key,), (execution_id, json.dumps(ending))))


def terminal(store: RedisStore, slug: str, execution_id: str) -> bool:
    client = _client(store)
    raw = client.hget(store.key(slug, ENDINGS), execution_id)
    return raw is not None and json.loads(raw).get("diagnostic") is not True
