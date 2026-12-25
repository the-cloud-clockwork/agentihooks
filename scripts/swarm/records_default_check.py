"""The fresh session check that a swarm with nothing set keeps its keys in NATS records and its stack starts no Redis."""

from scripts.events import config
from scripts.swarm import stack_init

NATS = {config.BACKEND_ENV: "nats", config.URL_ENV: "nats://nats:4222", config.CREATE_ENV: "1"}
NAMED = {"AGENTIHOOKS_SWARM_REDIS_URL": "redis://keys.example:6379/0"}


def records_by_default() -> bool:
    """Whether the installed code follows the records when nothing is set, keeps a Redis that is named and opens no
    fresh store beside it, and packages a Compose stack with a NATS and no Redis."""
    stack = (stack_init.BUNDLED / "compose.yaml").read_text().splitlines()
    return (
        config.on_records({})
        and not config.on_records(NAMED)
        and config.creates_store(NATS)
        and not config.creates_store({**NATS, **NAMED})
        and "  nats:" in stack
        and "  redis:" not in stack
    )
