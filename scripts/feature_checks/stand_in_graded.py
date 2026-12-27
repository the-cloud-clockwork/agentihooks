"""Live check of the installed failover grader: a made up outage in which master two stands in is accepted, and refused
once two seats may act. The record of who acted is played over a store in memory; nothing of a real swarm is read,
written or sent."""

from copy import deepcopy
from typing import Any, cast

SLUG, HOME, AWAY = "probe", "home", "spare"
START_MS = 1_800_000_000_000
MINUTE_MS = 60_000
OPENED, CLOSED, ENDED = START_MS + 10 * MINUTE_MS, START_MS + 80 * MINUTE_MS, START_MS + 90 * MINUTE_MS
REFUSED = "during: more than one acting seat"


def outage() -> dict[str, Any]:
    """A stand in record of seventy minutes with every seat cron, a status mail and a phone answer in it."""
    from scripts.packaging.stand_in_evidence import slots
    from scripts.swarm import fresh_proof, seat_crons
    from scripts.swarm.store import MASTER
    from scripts.swarm_v2 import masters, slave_seats, stand_in

    front, second = masters.seats(SLUG, 2)
    slave = slave_seats.slave_seat_address(SLUG, second)
    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    stand_in.open_record(redis, SLUG, 0, stand_in.Candidate(second, AWAY), HOME, "a play", OPENED)
    stand_in.mark_returning(redis, SLUG, 1)
    stand_in.close_record(redis, SLUG, 2, CLOSED)

    def reading(
        at: int, seat: str, epoch: int, hive: str, sent_at: int, phone: dict[str, Any] | None
    ) -> dict[str, Any]:
        return {
            "at": at,
            "seat": seat,
            "epoch": epoch,
            "hive": hive,
            "front_sessions": [HOME] if seat == front else [],
            "acting_sessions": [hive],
            "may_act": [seat],
            "masters": {front: HOME, second: AWAY},
            "mail": {"sent_at": sent_at, "due_at": None},
            "phone": phone,
        }

    def cron(expression: str, seat: str) -> dict[str, Any]:
        due = slots(expression, START_MS, ENDED)
        taken = {"name": MASTER, "seat": seat, "hive": AWAY}
        receipts = [
            {"slot": slot, "at": slot, "address": seat, "given_back": False, "taken": [{"at": slot + 1, **taken}]}
            for slot in due
            if OPENED <= slot < CLOSED
        ]
        return {"slots": due, "receipts": receipts}

    sent = START_MS + 45 * MINUTE_MS
    phone = {"seat": second, "hive": AWAY, "receipt": "a play", "talks": True}
    return {
        "scenario": "stand-in",
        "slug": SLUG,
        "source": "fixture",
        "before": reading(START_MS, front, 0, HOME, 0, None),
        "during": [reading(START_MS + 50 * MINUTE_MS, second, 1, AWAY, sent, phone)],
        "after": reading(ENDED, front, 3, HOME, sent, None),
        "history": stand_in.history(redis, SLUG),
        "launches": [],
        "crons": {row.name: cron(row.expression, second if row.master else slave) for row in seat_crons.CRONS},
        "unnamed_crons": [],
    }


def verdicts() -> tuple[str, str]:
    """What the grader says of the outage, and of the same one with two seats that may act."""
    from scripts.packaging import failover_evidence

    def verdict(record: dict[str, Any]) -> str:
        try:
            return "accepted" if failover_evidence.grade(record)["accepted"] else "not accepted"
        except failover_evidence.EvidenceError as refusal:
            return str(refusal)

    good = outage()
    two = deepcopy(good)
    two["during"][0]["may_act"].append(two["before"]["seat"])
    return verdict(good), verdict(two)


def graded() -> bool:
    good, two = verdicts()
    return good == "accepted" and two.startswith(REFUSED)


def main() -> int:
    if graded():
        print("the failover grader accepts an outage with one acting master and refuses two")
        return 0
    print(f"FAIL: the grader said {verdicts()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
