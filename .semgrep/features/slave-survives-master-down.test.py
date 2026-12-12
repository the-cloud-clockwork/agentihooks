from typing import Any


def down_records(store: Any, slug: str) -> dict[str, dict[str, Any]]:
    return {}


class Bad:
    # ruleid: feature-slave-survives-master-down
    def _retire_orphans(self, slug: str, store: Any, live_bares: set[str]) -> list[str]:
        return sorted(live_bares)


class Good:
    # ok: feature-slave-survives-master-down
    def _retire_orphans(self, slug: str, store: Any, live_bares: set[str]) -> list[str]:
        kept = {address for address, record in down_records(store, slug).items() if not record.get("expired")}
        return sorted(live_bares | kept)
