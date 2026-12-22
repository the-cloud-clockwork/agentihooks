"""The swarm store's atomic changes and reads of several keys: one script on Redis, one step on NATS records."""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from scripts.inbox.record_step import Script, step

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

RETIRE_ROW = """
if (redis.call('HGET', KEYS[1], ARGV[1]) or '') ~= ARGV[2] then return 0 end
if ARGV[3] ~= '' then
  redis.call('RPUSH', KEYS[#KEYS], ARGV[3])
  redis.call('LTRIM', KEYS[#KEYS], -tonumber(ARGV[4]), -1)
end
for index = 1, #KEYS - 1 do redis.call('HDEL', KEYS[index], ARGV[1]) end
return 1
"""
DUMP_KEYS = """
local read = {
  string = function(key) return redis.call('GET', key) end,
  hash = function(key) return redis.call('HGETALL', key) end,
  list = function(key) return redis.call('LRANGE', key, 0, -1) end,
  set = function(key) return redis.call('SMEMBERS', key) end,
  zset = function(key) return redis.call('ZRANGE', key, 0, -1, 'WITHSCORES') end,
}
local values = tonumber(ARGV[1])
local out, members, at = {}, {}, 2
for index = 1, values do
  local key = KEYS[index]
  local kind = redis.call('TYPE', key)['ok']
  local value = false
  if read[kind] then value = read[kind](key) end
  out[index] = {kind, value, redis.call('PTTL', key)}
end
for index = values + 1, #KEYS do
  local count, found = tonumber(ARGV[at]), {}
  for offset = 1, count do
    if redis.call('SISMEMBER', KEYS[index], ARGV[at + offset]) == 1 then found[#found + 1] = ARGV[at + offset] end
  end
  members[#members + 1] = found
  at = at + count + 1
end
return {out, members}
"""


def retire_row(client: Any, parts: Sequence[str], history: str, name: str, previous: str, row: str, kept: int) -> bool:
    """Take name out of every hash of parts and add row to history, if the first hash still holds previous for it."""

    def body(commands: "Commands") -> int:
        if (commands.hget(parts[0], name) or "") != previous:
            return 0
        if row:
            commands.rpush(history, row)
            commands.ltrim(history, -kept, -1)
        for part in parts:
            commands.hdel(part, name)
        return 1

    return bool(step(client, body, Script(RETIRE_ROW, (*parts, history), (name, previous, row, kept))))


def _value(commands: "Commands", kind: str, key: str) -> Any:
    """What the script answers for a key of this kind."""
    if kind == "string":
        return commands.get(key)
    if kind == "hash":
        return [word for pair in commands.hgetall(key).items() for word in pair]
    if kind == "list":
        return commands.lrange(key, 0, -1)
    if kind == "set":
        return list(commands.smembers(key))
    if kind == "zset":
        return [word for pair in commands.zrange(key, 0, -1, withscores=True) for word in pair]
    return None


def dump_keys(client: Any, keys: Sequence[str], pairs: Sequence[tuple[str, list[str]]]) -> list[Any]:
    """Each key's type, raw value and time to live, and which of its candidates each set of pairs holds, all read at
    one moment."""

    def body(commands: "Commands") -> list[Any]:
        rows = [[kind := commands.type(key), _value(commands, kind, key), commands.pttl(key)] for key in keys]
        return [rows, [[word for word in words if commands.sismember(key, word)] for key, words in pairs]]

    flat = [word for _, words in pairs for word in (str(len(words)), *words)]
    return step(client, body, Script(DUMP_KEYS, (*keys, *(key for key, _ in pairs)), (len(keys), *flat)))
