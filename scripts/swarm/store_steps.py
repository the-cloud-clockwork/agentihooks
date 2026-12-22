"""The swarm store's atomic changes of several keys: one script on Redis, one step on NATS records."""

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
