from typing import Any

DONE = "done"


def decided_by_the_hub(orders: Any, hive: str, order: Any, waited: int, deadline: int) -> str:
    ack = orders.command(hive, order)
    if ack is None and waited < deadline:
        return "resume order unanswered"
    if ack is not None and ack.status == DONE:
        return "resume order done"
    # ruleid: late-resume-may-not-act
    return ack.failure if ack is not None else "its hive never answered"


def closed_by_the_order(orders: Any, hive: str, order: Any, waited: int, deadline: int) -> str:
    ack = orders.command(hive, order)
    if ack is None and waited >= deadline:
        ack = orders.abandoned(hive, order.id)
    if ack is None:
        return "resume order unanswered"
    # ok: late-resume-may-not-act
    return "resume order done" if ack.status == DONE else ack.failure
