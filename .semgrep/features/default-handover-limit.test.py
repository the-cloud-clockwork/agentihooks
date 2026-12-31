import os

from hooks import config

# ruleid: feature-default-handover-limit
DEFAULT_COMPACT_LIMIT = 600


def typed_beside_the_variable() -> int:
    # ruleid: feature-default-handover-limit
    return int(os.getenv("AGENTIHOOKS_COMPACT_LIMIT", "600"))


def typed_in_the_environ_read() -> int:
    # ruleid: feature-default-handover-limit
    return int(os.environ.get("AGENTIHOOKS_COMPACT_LIMIT", "600"))


def typed_as_a_number() -> int:
    # ruleid: feature-default-handover-limit
    return int(os.getenv("AGENTIHOOKS_COMPACT_LIMIT", 600))


def typed_after_or() -> int:
    # ruleid: feature-default-handover-limit
    return int(os.environ.get("AGENTIHOOKS_COMPACT_LIMIT") or 600)


def the_one_default() -> int:
    # ok: feature-default-handover-limit
    return int(os.environ.get("AGENTIHOOKS_COMPACT_LIMIT") or config.DEFAULT_COMPACT_LIMIT)
