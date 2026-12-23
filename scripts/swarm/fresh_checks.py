import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch


def how_we_work_open() -> bool:
    from hooks.context import enforcement

    rows = enforcement.load_all_enforcements()
    text = next((str(row.get("message", "")) for row in rows if row.get("id") == "bundle-how-we-work"), "").casefold()
    return "the swarm is open" in text and "paused" not in text and "the swarm is closed" not in text


def quota_refresh_answer() -> bool:
    from scripts import agents_quota
    from scripts.swarm import capacity, command_runner, quota_refresh

    pages: dict[str, Any] = {}

    def keep(key: str, value: str, ex: int) -> None:
        pages[key] = json.loads(value)

    def key(slug: str, name: str) -> str:
        return f"{slug}:{name}"

    def probe(read: Callable[[], str]) -> str:
        return read()

    store = cast(Any, SimpleNamespace(key=key, redis=SimpleNamespace(set=keep)))
    before = capacity.Account("codex", "fresh", "OPEN", 1, None, 60.0, observed_at=100.0)
    after = capacity.Account("codex", "fresh", "OPEN", 1, None, 40.0, observed_at=200.0)
    with (
        patch.object(agents_quota, "refresh_page_quota", side_effect=probe),
        patch.object(command_runner, "run", return_value="") as refresh,
        patch.object(capacity, "read", return_value={"accounts": [capacity.record(before)]}),
        patch.object(capacity, "accounts", return_value=[after]),
    ):
        error = cast(Any, command_runner).execute(store, "probe", {"command": "quota", "argv": []})
    rows = pages.get(quota_refresh.page_key(store, "probe"), {}).get("rows", [])
    return (
        not error
        and refresh.call_args is not None
        and refresh.call_args.args[0] == ["quota", "--refresh", "--json"]
        and [(row["account"], row["seven_day_left"]) for row in rows] == [("fresh", 40.0)]
    )
