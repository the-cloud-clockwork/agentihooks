import json
from typing import Any

from scripts.hive import admitted_wait


class Bad:
    def _spawn(self, outcome: Any, claims: Any, key: str, revision: int) -> None:
        # ruleid: hive-account-capacity-unconditional-reopen
        if not outcome.ok:
            claims.update(key, json.dumps({"state": "ready"}).encode(), revision)
            raise RuntimeError("failed")


class Good:
    def _spawn(self, outcome: Any, claims: Any, key: str, revision: int) -> None:
        # ok: hive-account-capacity-unconditional-reopen
        if not outcome.ok:
            if admitted_wait.capacity(outcome):
                claims.update(key, json.dumps({"state": "account_wait"}).encode(), revision)
                return
            claims.update(key, json.dumps({"state": "ready"}).encode(), revision)
            raise RuntimeError("failed")
