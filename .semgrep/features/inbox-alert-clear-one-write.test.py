from typing import Any

OUTCOME = "The message was closed."


def _alert_ids(inbox: Any, slug: str, limit: int | None) -> list[str]:
    return []


def a_write_for_each(inbox: Any, slug: str, ledger: Any) -> list[str]:
    actions = []
    for item_id in _alert_ids(inbox, slug, None):
        try:
            # ruleid: feature-inbox-alert-clear-one-write
            ledger.close_item_alerts(slug, item_id, OUTCOME)
        except RuntimeError:
            continue
        actions.append(item_id)
    return actions


def one_write(inbox: Any, slug: str, ledger: Any) -> list[str]:
    stale = []
    for item_id in _alert_ids(inbox, slug, None):
        stale.append(item_id)
    # ok: feature-inbox-alert-clear-one-write
    left = ledger.close_items_alerts(slug, stale, OUTCOME)
    for item_id in left:
        # ok: feature-inbox-alert-clear-one-write
        ledger.close_item_alerts(slug, item_id, OUTCOME)
    return [item_id for item_id in stale if item_id not in left]
