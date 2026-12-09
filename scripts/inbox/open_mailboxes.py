from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.inbox.store import InboxStore

ADDRESSES = "open-addresses"
BOOTSTRAPPED = "open-addresses-bootstrapped"
BATCH = 256
PRUNE = """
local opened = {}
for i, address in ipairs(ARGV) do
    if redis.call('ZCARD', KEYS[i + 1]) > 0 then
        table.insert(opened, address)
    else
        redis.call('SREM', KEYS[1], address)
    end
end
return opened
"""


def _bootstrap(inbox: "InboxStore") -> None:
    prefix = inbox.key("address", "")
    cursor_key = inbox.key("open-addresses-cursor")
    cursor, keys = inbox.redis.scan(cursor=int(inbox.redis.get(cursor_key) or 0), match=f"{prefix}*", count=4096)
    addresses = sorted(key.removeprefix(prefix) for key in keys)
    candidates = sorted(set(addresses) - inbox.quiet(addresses)) if addresses else []
    with inbox.redis.pipeline(transaction=False) as pipe:
        for address in candidates:
            pipe.zcard(inbox.key("open", address))
        counts = pipe.execute()
    opened = [address for address, count in zip(candidates, counts) if count]
    if opened:
        inbox.redis.sadd(inbox.key(ADDRESSES), *opened)
    unindexed = [address for address, count in zip(candidates, counts) if not count]
    for address in unindexed[:16]:
        if inbox.open_items(address):
            inbox.redis.sadd(inbox.key(ADDRESSES), address)
    if len(unindexed) > 16:
        return
    inbox.redis.set(cursor_key, cursor)
    if cursor == 0:
        inbox.redis.set(inbox.key(BOOTSTRAPPED), 1)


def discover(inbox: "InboxStore") -> set[str]:
    if not inbox.redis.exists(inbox.key(BOOTSTRAPPED)):
        _bootstrap(inbox)
    candidates = sorted(inbox.redis.smembers(inbox.key(ADDRESSES)))
    opened: set[str] = set()
    for start in range(0, len(candidates), BATCH):
        batch = candidates[start : start + BATCH]
        keys = [inbox.key(ADDRESSES), *(inbox.key("open", address) for address in batch)]
        opened.update(inbox.redis.eval(PRUNE, len(keys), *keys, *batch))
    return opened
