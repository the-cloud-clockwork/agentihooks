from scripts.inbox.store import CLOSED, InboxStore


def resolution(held: dict, rows: dict, inbox: InboxStore) -> str:
    # ruleid: wait-reads-relay-copy
    item = inbox.locate(held["target"])
    return item.state


def _still_open(inbox: InboxStore, item_id: str) -> bool:
    # ruleid: wait-reads-relay-copy
    return inbox.locate(item_id).state not in CLOSED


def received_resolution(held: dict, rows: dict, inbox: InboxStore) -> str:
    # ok: wait-reads-relay-copy
    return inbox.receiving(held["target"]).state


def _still_receiving(inbox: InboxStore, item_id: str) -> bool:
    # ok: wait-reads-relay-copy
    return inbox.receiving(item_id).state not in CLOSED


def replied(inbox: InboxStore, key: str) -> str:
    # ok: wait-reads-relay-copy
    return inbox.locate(key).ref
