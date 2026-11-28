import json

from scripts.inbox.seats import SeatError
from scripts.swarm.store import RedisStore, SwarmError


def prune(store: RedisStore, slug: str, text: str, at: int) -> None:
    if text:
        raise SwarmError("learned --prune does not take a note")
    try:
        counts = store.memory.prune(slug, at)
    except SeatError as exc:
        raise SwarmError(str(exc)) from exc
    print(json.dumps({"retired": counts}))
