import os

from hooks import config

# ruleid: feature-compaction-handoff
DEFAULT_AUTO_COMPACT_AT = 900


def typed_beside_the_variable() -> int:
    # ruleid: feature-compaction-handoff
    return int(os.getenv("AGENTIHOOKS_AUTO_COMPACT_AT", "900"))


def typed_in_the_environ_read() -> int:
    # ruleid: feature-compaction-handoff
    return int(os.environ.get("AGENTIHOOKS_AUTO_COMPACT_AT", "900"))


def typed_as_a_number() -> int:
    # ruleid: feature-compaction-handoff
    return int(os.getenv("AGENTIHOOKS_AUTO_COMPACT_AT", 900))


def typed_after_or() -> int:
    # ruleid: feature-compaction-handoff
    return int(os.environ.get("AGENTIHOOKS_AUTO_COMPACT_AT") or 900)


def idle_compaction_turned_on(doc: dict) -> dict:
    # ruleid: feature-compaction-handoff
    doc["idleCompaction"] = True
    return doc


def the_one_default() -> int:
    # ok: feature-compaction-handoff
    return int(os.environ.get("AGENTIHOOKS_AUTO_COMPACT_AT") or config.DEFAULT_AUTO_COMPACT_AT)


def idle_compaction_held_off(doc: dict) -> dict:
    # ok: feature-compaction-handoff
    doc["idleCompaction"] = False
    return doc
