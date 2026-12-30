import json
from typing import Any, cast


def holds() -> bool:
    from scripts.inbox.record_client import GATE, ON_RECORDS
    from scripts.inbox.record_sweep import HEADS, PARTS, PLACE, Sweeper
    from scripts.storage.errors import StoreGone
    from scripts.swarm import fresh_proof

    base: Any = getattr(fresh_proof, "_LabRecords")

    class Pages(base):
        def __init__(self) -> None:
            super().__init__()
            self.heads: list[str] = []
            self.parts = {f"{PARTS}.{key}.kept.0": index for index, key in enumerate(("first", "second"), 1)}
            self.put(GATE, ON_RECORDS.encode())
            for key in ("first", "second"):
                self.put(f"{HEADS}.{key}", json.dumps({"g": "kept"}).encode())

        def many(self, keys: list[str]) -> dict[str, Any]:
            if sum(key.startswith(f"{HEADS}.") for key in keys) > 1:
                raise TimeoutError("planted grouped head timeout")
            return super().many(keys)

        def get(self, key: str) -> Any:
            if key.startswith(f"{HEADS}."):
                self.heads.append(key)
            return super().get(key)

        def stored(self, after: int) -> tuple[dict[str, int], int]:
            return {key: at for key, at in self.parts.items() if at > after}, 0

        def load(self, writes: dict[str, Any]) -> None:
            for key, value in writes.items():
                self.put(key, value.value)

    records = Pages()
    try:
        result = Sweeper(cast(Any, records)).sweep()
    except (TimeoutError, OSError, StoreGone):
        return False
    return (
        result is not None
        and result.looked == result.gone == 0
        and not result.more
        and records.heads == [f"{HEADS}.first", f"{HEADS}.second"]
        and records.get(PLACE).value == b"0"
    )
