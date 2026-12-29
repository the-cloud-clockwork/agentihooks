from typing import Any

OUTCOME = "The message was closed."


def _alert_ids(inbox: Any, slug: str, limit: int | None) -> list[str]:
    return []


def a_write_for_each_alerted_id(inbox: Any, slug: str, ledger: Any) -> list[str]:
    actions = []
    for item_id in _alert_ids(inbox, slug, None):
        try:
            # ruleid: feature-inbox-alert-clear-one-write
            ledger.close_item_alerts(slug, item_id, OUTCOME)
        except RuntimeError:
            continue
        actions.append(item_id)
    return actions


def a_write_for_each_stale_id(slug: str, ledger: Any, stale: list[str]) -> list[str]:
    for item_id in stale:
        # ruleid: feature-inbox-alert-clear-one-write
        ledger.close_item_alerts(slug, item_id, OUTCOME)
    return stale


def _alerts_closed(ledger: Any, slug: str, stale: list[str]) -> list[str]:
    # ok: feature-inbox-alert-clear-one-write
    left = set(ledger.close_items_alerts(slug, stale, OUTCOME))
    for item_id in [one for one in stale if one in left]:
        try:
            # ok: feature-inbox-alert-clear-one-write
            ledger.close_item_alerts(slug, item_id, OUTCOME)
        except RuntimeError:
            continue
        left.discard(item_id)
    return [item_id for item_id in stale if item_id not in left]
