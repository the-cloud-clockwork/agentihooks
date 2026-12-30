import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from scripts.hive import launch, placement, registry
from scripts.hub import admission_seats
from scripts.routing.slots import account_key
from scripts.swarm import capacity, offer_quota, seat_classes
from scripts.swarm.store import SwarmConfig


@dataclass(frozen=True)
class Eligibility:
    rows: list[capacity.Account]
    hives: list[dict[str, Any]]
    advertised: dict[str, frozenset[str]]
    now: int
    seats: Callable[[], Any] | None = None

    def candidates(self, config: SwarmConfig, lane: str, task: dict[str, Any], harness: str) -> list[dict[str, Any]]:
        if harness not in offer_quota.permitted(config, lane, task):
            return []
        profile = task["profile"]
        held = seat_classes.settings(config, lane, profile)
        candidates = placement.of_class(
            launch.hosting(launch._by_origin(self.hives, config.repo), profile, self.advertised),
            seat_classes.tied(held),
        )
        candidates = [
            hive
            for hive in candidates
            if registry.live(hive, self.now)
            and placement.hosts(lane, hive, (profile,))
            and placement.repository(hive, config.repo)
        ]
        if seat_classes.starts_on_slot(held):
            candidates, eligible = launch.class_accounts(candidates, held, self.rows)
            accounts = {account_key(row.name) for row in eligible}
            return [
                hive
                for hive in candidates
                if accounts.intersection(account_key(name) for name in placement.master_accounts(hive, harness))
            ]
        accounts = {
            account_key(row.name)
            for row in self.rows
            if row.harness == harness
            and capacity.free_seats(row)
            and offer_quota.available(config, lane, task, [row], dict(os.environ))
        }
        return [hive for hive in candidates if self._pooled(hive, accounts, harness)]

    def _pooled(self, hive: dict[str, Any], accounts: set[str], harness: str) -> bool:
        slots = hive.get("slots")
        matching = [
            slot for slot in slots or () if slot["harness"] == harness and account_key(slot["account"]) in accounts
        ]
        return bool(
            accounts
            and (not slots or matching)
            and admission_seats.available(matching if slots else None, (harness,), self.now, self.seats)
        )
