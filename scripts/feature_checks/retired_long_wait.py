"""Live check that the long wait rule is a registered hold and looks at no waiting agent once it is retired, played over
a store held in memory."""

import json
from typing import Any
from unittest.mock import patch

HOLD = "long-wait"


def lets_go() -> bool:
    """Whether a pass looks at the waits while the hold is live and leaves them alone once it is retired."""
    from scripts.swarm import fresh_proof, hold_expiry, long_wait
    from scripts.swarm.store import RedisStore

    spec = hold_expiry.HOLDS.get(HOLD)
    if spec is None:
        return False
    store: Any = RedisStore(fresh_proof.memory_client())
    reads: Any = None
    work = long_wait.Pass(store, "probe", None, reads, 0, [], {})

    def looks() -> bool:
        with patch.object(long_wait, "_waiting", return_value=([], {}, long_wait.Seen({}, 0))) as waiting:
            long_wait.run(work)
        return bool(waiting.called)

    live = looks()
    store.redis.set(f"{hold_expiry.KEY}:{HOLD}", json.dumps({"metric": spec.metric, "status": hold_expiry.RETIRED}))
    return live and not looks()
