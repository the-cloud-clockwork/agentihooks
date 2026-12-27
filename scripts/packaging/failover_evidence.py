import argparse
import json
import math
import re
from itertools import takewhile
from pathlib import Path
from typing import Any, NamedTuple, TypeGuard, cast

from scripts.inbox.seats import seat_address
from scripts.scheduler.model import next_due
from scripts.swarm import progress_email, seat_crons

SERVICES = ("ledger", "inbox", "bus", "brain", "herdr", "serena")
LIVE = {"master:master", "master:master-2", "login", "remote-control", "merge", "service:brain", "service:serena"}
SCENARIOS = ("silence", "drain", "scheduler-death", "fallback", "stale-return")
STAND_IN = "stand-in"
READING = ("at", "seat", "epoch", "hive", "front_sessions", "acting_sessions", "may_act", "masters")
LATE_MS = progress_email.LOCK_S * 1000
WORKSTATION = re.compile(r"/workstation(?![\w-])")


class EvidenceError(ValueError):
    pass


def crons() -> tuple[str, ...]:
    return tuple(cron.name for cron in seat_crons.CRONS)


def inventory() -> tuple[str, ...]:
    return (
        "master:master",
        "master:master-2",
        "login",
        "remote-control",
        "scheduler",
        "payloads",
        "merge",
        *(f"cron:{name}" for name in crons()),
        *(f"service:{name}" for name in SERVICES),
    )


def mapping(value: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def listing(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise EvidenceError(f"invalid {label}")
    return float(value)


def validate_details(duty: str, details: dict[str, Any], host: str) -> None:
    if duty.startswith("service:") and not details.get("receipt"):
        raise EvidenceError(f"{duty}: missing service receipt")
    if duty == "scheduler":
        if not details.get("dispatch_token") or details.get("dispatch_token") != details.get("current_token"):
            raise EvidenceError("scheduler: stale lease dispatch")
        if details.get("holder") != host:
            raise EvidenceError("scheduler: lease holder differs from observing host")
        if not details.get("seat"):
            raise EvidenceError("scheduler: lease names no seat")
    if duty.startswith("cron:") or duty == "payloads":
        if not details.get("receipt"):
            raise EvidenceError(f"{duty}: missing payload receipt")
    if duty.startswith("cron:"):
        if not all(details.get(key) for key in ("occurrence", "payload_sha256", "disposition")):
            raise EvidenceError(f"{duty}: incomplete occurrence receipt")
    if duty in LIVE and not details.get("receipt"):
        raise EvidenceError(f"{duty}: missing live receipt")
    if duty == "merge" and not all(details.get(key) for key in ("url", "merged_at", "head", "merge_commit")):
        raise EvidenceError("merge: incomplete live merge receipt")


def validate_row(row: dict[str, Any], *, live: bool) -> None:
    duty = row["duty"]
    if row.get("status") not in {"passed", "unproven"}:
        raise EvidenceError(f"{duty}: failed or invalid status")
    if not all(row.get(key) for key in ("host", "source", "command", "output")):
        raise EvidenceError(f"{duty}: missing provenance")
    number(row.get("at"), f"{duty} timestamp")
    details = row.get("details")
    if not mapping(details):
        raise EvidenceError(f"{duty}: missing details")
    if row["status"] == "unproven":
        return
    if row["host"] == "workstation" or WORKSTATION.search(json.dumps(details)):
        raise EvidenceError(f"{duty}: workstation dependency")
    if (duty in LIVE or live) and row["source"] != "live":
        raise EvidenceError(f"{duty}: fixture cannot prove live behavior")
    validate_details(duty, details, row["host"])


def validate_isolation(record: dict[str, Any]) -> None:
    isolation = record.get("isolation", {})
    shared = isolation.get("shared")
    if isolation.get("writable_mounts") != [] or shared != ["cluster", "nats"]:
        raise EvidenceError("isolation: undeclared shared dependency or writable mount")
    expected = "reachable" if record["scenario"] in ("drain", "scheduler-death") else "killed and disconnected"
    if isolation.get("workstation") != expected:
        raise EvidenceError("isolation: contradictory workstation reachability")
    replies = record.get("seat_replies", [])
    if {reply.get("seat") for reply in replies} != {"master", "master-2"} or len(replies) != 2:
        raise EvidenceError("missing both seat replies")
    if any(not reply.get("receipt") or not reply.get("probe") for reply in replies):
        raise EvidenceError("missing seat reply receipt")


def validate_scenario(record: dict[str, Any]) -> None:
    validate_isolation(record)
    if record["scenario"] == "drain":
        drain = record.get("drain", {})
        if not drain.get("source_reachable") or not drain.get("host_reachable"):
            raise EvidenceError("drain: source must remain reachable")
        if len(drain.get("receipts", [])) != 2 or len(drain.get("orders", [])) != 2:
            raise EvidenceError("drain: missing orderly handoff receipts")
    if record["scenario"] == "scheduler-death":
        death = record.get("death", {})
        if death.get("running") is not False or not death.get("container") or not death.get("lease", {}).get("pid"):
            raise EvidenceError("scheduler death: missing killed holder receipt")
    if record["scenario"] == "stale-return":
        returned = record.get("return", {})
        if len(returned.get("fenced", [])) != 2 or returned.get("stale_lease") != "refused":
            raise EvidenceError("stale return: missing fence and lease refusal")


class Outage(NamedTuple):
    """The time another master acted, from the first line of the history after the before reading to the line that gave
    the duties back."""

    front: str
    home: str
    opened: float
    closed: float
    lines: list[dict[str, Any]]

    def holds(self, at: object) -> TypeGuard[float]:
        return isinstance(at, (int, float)) and self.opened <= at < self.closed

    def silent(self, at: float, seat: str, hive: str) -> bool:
        """Whether a seat on a hive had no duty at a time of the outage: neither the acting master nor its slave, or on
        the lost hive."""
        acting = next(line["seat"] for line in reversed(self.lines) if line["at"] <= at)
        return seat not in (acting, slave_of(acting)) or not hive or hive == self.home


def slave_of(master: str) -> str:
    return "slave" + master.removeprefix("master")


def validate_reading(value: object, phase: str) -> dict[str, Any]:
    """One reading with every value in it and at most one seat that may act."""
    if not mapping(value):
        raise EvidenceError(f"{phase}: missing reading")
    for key in READING:
        if value.get(key) is None:
            raise EvidenceError(f"{phase}: missing {key}")
    for key in ("mail", "phone"):
        if key not in value:
            raise EvidenceError(f"{phase}: missing {key}")
    number(value["at"], f"{phase} time")
    if len(value["may_act"]) > 1:
        raise EvidenceError(f"{phase}: more than one acting seat: {', '.join(value['may_act'])}")
    if len(value["front_sessions"]) > 1:
        raise EvidenceError(f"{phase}: more than one front door session")
    if len(value["acting_sessions"]) > 1:
        raise EvidenceError(f"{phase}: more than one session in the acting seat {value['seat']}")
    return value


def works_at_home(reading: dict[str, Any], front: str, home: str) -> bool:
    return (
        reading["seat"] == front
        and reading["hive"] == home
        and reading["may_act"] == [front]
        and reading["front_sessions"] == [home]
    )


def validate_outage(record: dict[str, Any], front: str) -> Outage:
    """The outage the readings span. An epoch of the before reading or older belongs to an earlier one. A return marks
    the record as returning, which raises the epoch and writes no line, and then closes it, so its closing line is two
    epochs past the last acting one; a close one epoch past it is a failover."""
    before, after = record["before"], record["after"]
    history = record.get("history")
    if not listing(history):
        raise EvidenceError("missing history")
    lines = sorted((line for line in history if mapping(line) and line["epoch"] > before["epoch"]), key=epoch)
    acting = list(takewhile(lambda line: line["seat"] != front, lines))
    if not acting:
        raise EvidenceError("no master stood in for the front door")
    closing = lines[len(acting) :]
    returned = len(closing) == 1 and closing[0]["epoch"] == acting[-1]["epoch"] + 2 == after["epoch"]
    if not returned or not works_at_home(after, front, before["hive"]):
        raise EvidenceError("duties not back after the return")
    return Outage(front, before["hive"], acting[0]["at"], closing[0]["at"], acting)


def epoch(line: dict[str, Any]) -> int:
    return line["epoch"]


def validate_launches(record: dict[str, Any], front: str) -> None:
    """No master starts but a successor on the hive its seat had before the outage."""
    launches, seats = record.get("launches"), record["before"]["masters"]
    if not listing(launches):
        raise EvidenceError("missing launches")
    for launch in launches:
        if not mapping(launch) or not launch["hive"] or seats.get(launch["seat"]) != launch["hive"]:
            raise EvidenceError(f"a master was launched during the outage: {launch}")
    for reading in record["during"]:
        if reading["front_sessions"] not in ([], [record["before"]["hive"]]):
            raise EvidenceError(f"a master was launched during the outage: {front} on {reading['front_sessions'][0]}")


def validate_cron(name: str, record: dict[str, Any], outage: Outage) -> int:
    """How often the cron reached the acting pair, 0 when no slot was due. A slot of the last minutes before the close
    may still be on its way, so on its own it is not due."""
    held = record["crons"].get(name)
    if not mapping(held) or not listing(held.get("receipts")) or not listing(held.get("slots")):
        raise EvidenceError(f"cron {name}: missing reading")
    receipts = cast("list[dict[str, Any]]", held["receipts"])
    fired = [receipt["slot"] for receipt in receipts]
    if None in fired:
        raise EvidenceError(f"cron {name}: fired with no slot due")
    if len(set(fired)) != len(fired):
        raise EvidenceError(f"cron {name}: fired twice in one slot")
    reached = 0
    for receipt in receipts:
        taken = [take for take in receipt["taken"] if outage.holds(take["at"])]
        stuck = not receipt["taken"] and not receipt["given_back"] and outage.holds(receipt["at"])
        if stuck and receipt["address"] in (outage.front, slave_of(outage.front)):
            raise EvidenceError(f"cron {name}: fired at a silent seat: {receipt['address']}")
        for take in taken:
            if outage.silent(take["at"], take["seat"], take["hive"]):
                raise EvidenceError(
                    f"cron {name}: fired at a silent seat: {take['seat']} on {take['hive'] or 'no hive'}"
                )
        reached += bool(taken)
    if not reached and any(outage.opened <= slot < outage.closed - LATE_MS for slot in held["slots"]):
        raise EvidenceError(f"cron {name}: missing receipt")
    return reached


def validate_mail(record: dict[str, Any], outage: Outage) -> str:
    """The seat that sent the status mail of the outage, empty when none was due. A mail recorded without its sender
    counts as sent by the session that last took the due check before the send."""
    mails = [reading["mail"] for reading in (*record["during"], record["after"]) if reading["mail"]]
    mail = max((mail for mail in mails if outage.holds(mail["sent_at"])), key=mailed_at, default=None)
    if mail is None:
        for due in (unsent["due_at"] for unsent in mails):
            if due is None or due >= outage.closed:
                continue
            check = next_due(progress_email.EMAIL_CHECK, "UTC", max(due, outage.opened) / 1000 - 0.001)
            if check * 1000 < outage.closed - LATE_MS:
                raise EvidenceError("mail: due during the outage and not sent")
        return ""
    sender = mail.get("sender") or due_check_taker(record, mail["sent_at"])
    if outage.silent(mail["sent_at"], sender["seat"], sender["hive"]):
        raise EvidenceError(f"mail: sent by {sender['seat'] or sender['name']}, which did not act")
    return sender["seat"]


def due_check_taker(record: dict[str, Any], sent: float) -> dict[str, Any]:
    checks = [take for receipt in record["crons"]["progress-email"]["receipts"] for take in receipt["taken"]]
    before = [take for take in checks if take["at"] <= sent]
    if not before:
        raise EvidenceError("mail: missing sender")
    return max(before, key=taken_at)


def mailed_at(mail: dict[str, Any]) -> float:
    return mail["sent_at"]


def taken_at(take: dict[str, Any]) -> float:
    return take["at"]


def validate_phone(record: dict[str, Any], outage: Outage) -> str:
    """The acting master whose answer the drill saw on his phone while the store said that he talks to it."""
    for reading in record["during"]:
        phone = reading["phone"]
        if phone and phone["receipt"] and phone["talks"] is True and outage.holds(reading["at"]):
            if not outage.silent(reading["at"], phone["seat"], phone["hive"]):
                return phone["seat"]
    raise EvidenceError("phone: missing answer of the acting master")


def grade_stand_in(record: dict[str, Any], *, live: bool) -> dict[str, Any]:
    """Grade one outage of the front door's hive while another master stood in. What was not due is named and keeps the
    record from being accepted."""
    if live and record.get("source") != "live":
        raise EvidenceError("stand in: fixture cannot prove live behavior")
    before = validate_reading(record.get("before"), "before")
    during = record.get("during")
    readings = [validate_reading(value, "during") for value in (during if listing(during) and during else [None])]
    after = validate_reading(record.get("after"), "after")
    times = [reading["at"] for reading in (before, *readings, after)]
    if times != sorted(set(times)):
        raise EvidenceError("readings out of order")
    front = seat_address(str(record.get("slug")), "master")
    if not works_at_home(before, front, before["hive"]):
        raise EvidenceError("before: the front door does not act alone at home")
    validate_launches(record, front)
    outage = validate_outage(record, front)
    seen = [reading for reading in readings if outage.holds(reading["at"])]
    if not any(reading["may_act"] == [reading["seat"]] for reading in seen):
        raise EvidenceError("during: missing reading while another master acts")
    for reading in seen:
        if outage.silent(reading["at"], reading["seat"], reading["hive"]):
            raise EvidenceError(f"during: {reading['seat']} acts on {reading['hive']} against the history")
    if not mapping(record.get("crons")) or record.get("unnamed_crons") != []:
        raise EvidenceError("crons: missing reading or a firing no standing cron explains")
    fired = {name: validate_cron(name, record, outage) for name in crons()}
    mail, phone = validate_mail(record, outage), validate_phone(record, outage)
    not_due = [f"cron:{name}" for name, count in fired.items() if not count] + ["mail"] * (not mail)
    acted = list(dict.fromkeys(line["seat"] for line in outage.lines))
    return {"accepted": not not_due, "not_due": not_due, "acted": acted, "crons": fired, "mail": mail, "phone": phone}


def grade(record: dict[str, Any], *, live: bool = False) -> dict[str, Any]:
    if record.get("scenario") == STAND_IN:
        try:
            return grade_stand_in(record, live=live)
        except (AttributeError, KeyError, TypeError) as exc:
            raise EvidenceError(f"malformed stand in record: {exc!r}") from exc
    if record.get("scenario") not in SCENARIOS:
        raise EvidenceError("unknown scenario")
    budget = number(record.get("lease_seconds"), "lease budget") + number(record.get("launch_seconds"), "launch budget")
    if number(record.get("elapsed"), "elapsed budget") > budget:
        raise EvidenceError("recovery exceeded budget")
    candidates: object = record.get("rows")
    if not listing(candidates):
        raise EvidenceError("invalid inventory")
    rows = [row for row in candidates if mapping(row)]
    if len(rows) != len(candidates):
        raise EvidenceError("invalid inventory")
    duties = [row.get("duty") for row in rows]
    if len(duties) != len(inventory()) or set(duties) != set(inventory()):
        raise EvidenceError("missing, duplicate or unknown inventory row")
    for row in rows:
        validate_row(row, live=live)
    if any(row["status"] == "passed" for row in rows):
        validate_scenario(record)
    unproven = sorted(row["duty"] for row in rows if row["status"] == "unproven")
    if live and unproven:
        raise EvidenceError(f"unproven: {', '.join(unproven)}")
    return {"accepted": not unproven, "unproven": unproven, "rows": len(rows), "budget": budget}


def collect(path: Path, phase: str, slug: str, phone: str = "") -> dict[str, Any]:
    """Add one reading of a live swarm to the stand in record of the file, which the first reading makes."""
    from scripts.packaging import stand_in_evidence
    from scripts.swarm import store

    record = json.loads(path.read_text()) if path.exists() else {"scenario": STAND_IN, "slug": slug, "source": "live"}
    if (record.get("scenario"), record.get("slug")) != (STAND_IN, slug):
        raise EvidenceError(f"{path} holds no stand in record of swarm {slug}")
    if phase != "before" and not record.get("before"):
        raise EvidenceError(f"the before reading comes before the {phase} reading")
    found = stand_in_evidence.add(record, phase, store.connect(), phone)  # pyright: ignore[reportUnknownMemberType]
    path.write_text(json.dumps(record, indent=2, sort_keys=True))
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--read", choices=("before", "during", "after"), help="add a stand in reading, grade nothing")
    parser.add_argument("--swarm", default="", help="the swarm that --read reads")
    parser.add_argument("--phone", default="", help="with --read during, the answer seen on the operator's phone")
    args = parser.parse_args()
    if args.read and not args.swarm:
        parser.error("--read needs --swarm")
    if args.read:
        print(json.dumps(collect(args.evidence, args.read, args.swarm, args.phone), sort_keys=True))
        return
    print(json.dumps(grade(json.loads(args.evidence.read_text()), live=args.live), sort_keys=True))


if __name__ == "__main__":
    main()
