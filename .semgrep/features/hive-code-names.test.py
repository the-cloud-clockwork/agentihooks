from scripts.hive import names

# ruleid: feature-hive-code-names
NAME_PREFIX = "swarm-hive-"
# ruleid: feature-hive-code-names
FIRST = "swarm-hive-001"


def counted(ordinal: int) -> str:
    # ruleid: feature-hive-code-names
    return f"{NAME_PREFIX}{ordinal:03d}"


def counted_again(ordinal: int) -> str:
    # ruleid: feature-hive-code-names
    return f"hive-{ordinal:03d}"


def counted_by_percent(ordinal: int) -> str:
    # ruleid: feature-hive-code-names
    return "hive-%03d" % ordinal


def coded(held: set[str]) -> str:
    # ok: feature-hive-code-names
    return names.fresh(held)


# ok: feature-hive-code-names
EXAMPLE = "hive-jr63"
# ok: feature-hive-code-names
USER = f"hive-{EXAMPLE}"
