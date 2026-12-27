import argparse
import json
import math
import re
from itertools import pairwise, takewhile
from pathlib import Path
from typing import Any, NamedTuple, TypeGuard, cast

from scripts.inbox.seats import seat_address
from scripts.scheduler.model import next_due
from scripts.swarm import progress_email, seat_crons

SERVICES = ("ledger", "inbox", "bus", "brain", "herdr", "serena")
LIVE = {"master:master", "master:master-2", "login", "remote-control", "merge", "service:brain", "service:serena"}
SCENARIOS = ("silence", "drain", "scheduler-death", "fallback", "stale-return")
STAND_IN, FAILOVER = "stand-in", "failover"
STATES = {STAND_IN: "stand in", FAILOVER: "failover"}
LIVE_SOURCE, DRILL_SOURCE = "live", "drill"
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
    """The time the duties were away from home: from the first line of the history after the before reading to the line
    that gave them back, or, for a front door with no other master, from the reading that found nobody acting to the
    start of the front door at home."""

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
        return seat not in self.pair(at) or not hive or hive == self.home

    def pair(self, at: float) -> tuple[str, str]:
        """The seat that acted at a time of the outage and the seat of its slave."""
        acting = next(line["seat"] for line in reversed(self.lines) if line["at"] <= at)
        return acting, slave_of(acting)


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


def runs_away(reading: dict[str, Any], hives: set[str]) -> bool:
    """Whether the front door acts in this reading, by its lease and its one session, on one of the hives."""
    return bool(reading["may_act"]) and reading["hive"] in hives and reading["front_sessions"] == [reading["hive"]]


def front_starts(record: dict[str, Any], front: str) -> list[dict[str, Any]]:
    """The front doors that took the seat since the before reading, in their order; no other master may start."""
    launches = record.get("launches")
    if not listing(launches):
        raise EvidenceError("missing launches")
    starts = [launch for launch in launches if mapping(launch)]
    for launch in launches:
        if not mapping(launch) or launch["seat"] != front or not launch["hive"]:
            raise EvidenceError(f"another master was launched during the outage: {launch}")
    return sorted(starts, key=seated_at)


def validate_failover(record: dict[str, Any], front: str) -> Outage:
    """The outage of a front door that was the only master: its successor started on another hive once it had stopped,
    and ended before the next one started at home."""
    before, during, after = record["before"], record["during"], record["after"]
    home = before["hive"]
    if others := sorted(set(before["masters"]) - {front}):
        raise EvidenceError(f"before: another master was alive: {', '.join(others)}")
    if after["epoch"] != before["epoch"]:
        raise EvidenceError("another master stood in for the front door")
    starts = front_starts(record, front)
    away = list(takewhile(lambda start: start["hive"] != home, starts))
    back = starts[len(away) :]
    if not away:
        raise EvidenceError("no front door was launched on another hive")
    if not back or any(start["hive"] != home for start in back) or not works_at_home(after, front, home):
        raise EvidenceError("duties not back after the return")
    left, returned, hives = away[0]["seated_at"], back[0]["seated_at"], {start["hive"] for start in away}
    stopped = [r["at"] for r in during if r["at"] < left and not r["may_act"] and not r["front_sessions"]]
    if not stopped:
        raise EvidenceError("during: missing reading of the old front door stopped before the next one started")
    seen = [reading for reading in during if stopped[0] <= reading["at"] < returned]
    if any(home in reading["front_sessions"] or (reading["may_act"] and reading["hive"] == home) for reading in seen):
        raise EvidenceError(f"during: the lost front door may act on {home}")
    for one, following in pairwise(reading["front_sessions"] for reading in seen):
        if one and following and one != following:
            raise EvidenceError(
                f"during: the front door on {one[0]} was not seen ended before the one on {following[0]}"
            )
    if not any(runs_away(reading, hives) for reading in seen):
        raise EvidenceError("during: missing reading while the new front door acts")
    if seen[-1]["front_sessions"]:
        raise EvidenceError("during: missing reading of the new front door ended before the one at home started")
    return Outage(front, home, stopped[0], returned, [{"seat": front, "at": stopped[0]}])


def seated_at(launch: dict[str, Any]) -> float:
    return launch["seated_at"]


def validate_stand_in(record: dict[str, Any], front: str) -> Outage:
    """The outage in which other masters stood in, with a reading that shows one of them act."""
    validate_launches(record, front)
    outage = validate_outage(record, front)
    seen = [reading for reading in record["during"] if outage.holds(reading["at"])]
    if not any(reading["may_act"] == [reading["seat"]] for reading in seen):
        raise EvidenceError("during: missing reading while another master acts")
    for reading in seen:
        if reading["may_act"] and outage.silent(reading["at"], reading["seat"], reading["hive"]):
            raise EvidenceError(f"during: {reading['seat']} acts on {reading['hive']} against the history")
    return outage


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
        home_pair = {outage.front, slave_of(outage.front)}
        if stuck and receipt["address"] in home_pair.difference(outage.pair(receipt["at"])):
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
    """The acting master whose answer the drill saw on his phone while the store said that he talks to it, empty when
    nobody saw one."""
    seen = [reading for reading in record["during"] if reading["phone"] and outage.holds(reading["at"])]
    for reading in seen:
        phone = reading["phone"]
        backed = phone["receipt"] and phone["talks"] is True
        if backed and not outage.silent(reading["at"], phone["seat"], phone["hive"]):
            return phone["seat"]
    if seen:
        raise EvidenceError("phone: the store does not back the answer seen")
    return ""


def grade_outage(record: dict[str, Any], *, live: bool) -> dict[str, Any]:
    """Grade one outage of the front door's hive. What was not due and an answer on his phone nobody saw are named and
    keep the record from being accepted."""
    state = record["scenario"]
    if live and record.get("source") != LIVE_SOURCE:
        raise EvidenceError(f"{STATES[state]}: {record.get('source')} cannot prove live behavior")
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
    outage = validate_failover(record, front) if state == FAILOVER else validate_stand_in(record, front)
    if not mapping(record.get("crons")) or record.get("unnamed_crons") != []:
        raise EvidenceError("crons: missing reading or a firing no standing cron explains")
    fired = {name: validate_cron(name, record, outage) for name in crons()}
    mail, phone = validate_mail(record, outage), validate_phone(record, outage)
    not_due = [f"cron:{name}" for name, count in fired.items() if not count] + ["mail"] * (not mail)
    not_seen = ["phone"] * (not phone)
    return {
        "accepted": not not_due and not not_seen,
        "not_due": not_due,
        "not_seen": not_seen,
        "acted": list(dict.fromkeys(line["seat"] for line in outage.lines)),
        "crons": fired,
        "mail": mail,
        "phone": phone,
    }


def grade(record: dict[str, Any], *, live: bool = False) -> dict[str, Any]:
    if record.get("scenario") in STATES:
        try:
            return grade_outage(record, live=live)
        except (AttributeError, KeyError, TypeError) as exc:
            raise EvidenceError(f"malformed {STATES[record['scenario']]} record: {exc!r}") from exc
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


def collect(
    path: Path, phase: str, slug: str, phone: str = "", *, state: str = STAND_IN, source: str = LIVE_SOURCE
) -> dict[str, Any]:
    """Add one reading of a swarm to the outage record of the file. The first reading makes it and names its state and
    its source."""
    from scripts.packaging import stand_in_evidence
    from scripts.swarm import store

    record = json.loads(path.read_text()) if path.exists() else {"scenario": state, "slug": slug, "source": source}
    if record.get("scenario") not in STATES or record.get("slug") != slug:
        raise EvidenceError(f"{path} holds no outage record of swarm {slug}")
    if phase != "before" and not record.get("before"):
        raise EvidenceError(f"the before reading comes before the {phase} reading")
    found = stand_in_evidence.add(record, phase, store.connect(), phone)  # pyright: ignore[reportUnknownMemberType]
    path.write_text(json.dumps(record, indent=2, sort_keys=True))
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--read", choices=("before", "during", "after"), help="add an outage reading, grade nothing")
    parser.add_argument("--swarm", default="", help="the swarm that --read reads")
    parser.add_argument("--phone", default="", help="with --read during, the answer seen on the operator's phone")
    parser.add_argument(
        "--state",
        choices=tuple(STATES),
        default=STAND_IN,
        help="with the first reading, whether another master stands in or the next front door starts on another hive",
    )
    parser.add_argument("--drill", action="store_true", help="with the first reading, mark a record of a scratch swarm")
    args = parser.parse_args()
    if args.read and not args.swarm:
        parser.error("--read needs --swarm")
    if args.read:
        source = DRILL_SOURCE if args.drill else LIVE_SOURCE
        found = collect(args.evidence, args.read, args.swarm, args.phone, state=args.state, source=source)
        print(json.dumps(found, sort_keys=True))
        return
    print(json.dumps(grade(json.loads(args.evidence.read_text()), live=args.live), sort_keys=True))


if __name__ == "__main__":
    main()
