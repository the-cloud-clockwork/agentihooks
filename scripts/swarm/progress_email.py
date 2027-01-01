"""agentihooks progress-email: the settings, last send time and send lock of the operator's progress email, one record per
repository in the swarm store, so every computer gives the same due answer and the same late alarm.

A computer that still holds the folder the email skill once kept them in brings its values over at its first command,
while the store has no record of that repository; from then on nothing reads the folder.
"""

import argparse
import json
import os
import re
import socket
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

from scripts.events.bus import StateConflict
from scripts.events.redis_state import AtomicStateStore
from scripts.scheduler.model import next_due
from scripts.swarm import store as swarm_store
from scripts.swarm.store import RedisStore

BUCKET = "progress-email"
DOC_BUCKET = "progress-email-doc"
FOLDER = ".swarm-progress-notification-email"
LOCK_S = 15 * 60
EMAIL_CHECK, CHECK_EVERY_S = "13,43 * * * *", 30 * 60
WRITE_TRIES = 16
READING_BUCKET = "progress-email-reading"
READING_S = 120


class Lock(TypedDict):
    by: str
    at: float
    session: NotRequired[str]


class Sender(TypedDict):
    """The seat and agent of a sent email, the seat empty outside one; at is the last_sent it belongs to."""

    seat: str
    agent: str
    at: str


Review = TypedDict(
    "Review",
    {
        "digest": str,
        "facts": list[Any],
        "verdict": str,
        "at": float,
        "author": str,
        "reviewer": str,
        "doc_at": float | None,
        "left_at": float | None,
        "report_digest": str,
        "writing_session": NotRequired[str],
        "reading_session": NotRequired[str],
    },
)


class Record(TypedDict):
    """One repository's progress email; set_at is when its settings were last written, from which an email never sent
    is due."""

    state: dict[str, Any]
    history: dict[str, Any]
    lock: Lock | None
    set_at: float
    review: Review | None


def _document(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return cast(dict[str, Any], found) if isinstance(found, dict) else {}


def _folder(repo: str, home: Path) -> Record | None:
    folder = home / FOLDER / repo
    if not (state := _document(folder / "state.json")):
        return None
    set_at = (folder / "state.json").stat().st_mtime
    return Record(state=state, history=_document(folder / "history.json"), lock=None, set_at=set_at, review=None)


def read(store: RedisStore, repo: str, home: Path) -> Record | None:
    """The repository's record, or the values of this computer's folder while the store holds none."""
    entry = AtomicStateStore(store.redis, BUCKET).get(repo)
    return _folder(repo, home) if entry is None else json.loads(entry.value)


def change[T](store: RedisStore, repo: str, home: Path, edit: Callable[[Record], T]) -> T:
    """Edit the record in one step no other computer can come between. The folder's values are written even when the
    edit changes nothing; with neither record nor folder an edit that changes nothing writes nothing."""
    states = AtomicStateStore(store.redis, BUCKET)
    for _ in range(WRITE_TRIES):
        entry = states.get(repo)
        found = _folder(repo, home) if entry is None else None
        record: Record = (
            json.loads(entry.value)
            if entry
            else found or Record(state={}, history={}, lock=None, set_at=0, review=None)
        )
        before = json.dumps(record)
        result = edit(record)
        after = json.dumps(record)
        if after == before and found is None:
            return result
        try:
            if entry is None:
                states.create(repo, after.encode())
            else:
                states.update(repo, after.encode(), entry.revision)
            return result
        except StateConflict:
            continue
    raise StateConflict(f"the progress email record of {repo} kept changing")


def sent_at(record: Record) -> float | None:
    """When the last email left, None while none did."""
    try:
        return datetime.fromisoformat(record["history"]["last_sent"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def due_at(record: Record) -> float | None:
    """When the next email is due, None while the email is off or has no cadence. It counts from the check that sent the
    last one, the last at or before that send, so the time a send takes never moves the next email to a later check."""
    try:
        every = float(record["state"]["cadence_hours"]) * 3600
    except (KeyError, TypeError, ValueError):
        return None
    if record["state"].get("enabled") is not True:
        return None
    last = sent_at(record)
    return record["set_at"] if last is None else next_due(EMAIL_CHECK, "UTC", last - CHECK_EVERY_S) + every


def check_at(record: Record) -> float | None:
    """When the check runs that sends the next email, the first at or after its due time."""
    due = due_at(record)
    return None if due is None else next_due(EMAIL_CHECK, "UTC", due - 0.001)


def due(record: Record, now: float) -> bool:
    at = due_at(record)
    return not record["history"].get("pending") and at is not None and now >= at


def locked(record: Record, now: float) -> bool:
    held = record["lock"]
    return bool(record["history"].get("pending")) or (held is not None and now - held["at"] < LOCK_S)


def lock(record: Record, by: str, now: float, session: str = "") -> bool:
    if not due(record, now) or locked(record, now):
        return False
    held = Lock(by=by, at=now)
    if session:
        held["session"] = session
    record["lock"] = held
    return True


def renew(record: Record, by: str, now: float) -> bool:
    """Hold the send lock for another LOCK_S seconds right before the send; a caller whose lock was taken over, or ended
    by the send of the one that took it, is refused and must not send."""
    held = record["lock"]
    if held is None or held["by"] != by:
        return False
    held["at"] = now
    return True


def unlock(record: Record, by: str) -> None:
    if (held := record["lock"]) is not None and held["by"] == by:
        record["lock"] = None


def settings(record: Record, given: dict[str, Any], now: float) -> None:
    record["state"].update(given)
    record["set_at"] = now


def review_save(record: Record, given: dict[str, Any], now: float, reviewer: str = "") -> None:
    held = record["lock"]
    proof: dict[str, Any] = given.get("_reading") or {}
    reviewer = proof.get("agent_id") or proof.get("by") or reviewer
    record["review"] = Review(
        digest=given["digest"],
        facts=given["facts"],
        verdict=given["verdict"],
        at=now,
        author=held["by"] if held else "",
        reviewer=reviewer or given.get("reviewer", ""),
        doc_at=given.get("doc_at"),
        left_at=given.get("left_at"),
        report_digest=given.get("report_digest", ""),
    )
    reading = proof.get("agent_id") or proof.get("session") or given.get("_writing_session", "")
    writing = held.get("session") if held else ""
    if writing:
        record["review"]["writing_session"] = writing
        record["review"]["reading_session"] = reading


def _valid_review(given: Any) -> bool:
    if not isinstance(given, dict):
        return False
    review = cast(dict[str, Any], given)
    return all(key in review for key in ("digest", "facts", "verdict")) and isinstance(review["facts"], list)


def review_errors(review: Any, digest: str, now: float) -> list[str]:
    if not review or not _valid_review(review):
        return ["no independent fact review"]
    checked = cast(dict[str, Any], review)
    errors: list[str] = []
    if not digest or checked.get("digest") != digest:
        errors.append("the review is of different text")
    stamp = checked.get("at")
    if not isinstance(stamp, (int, float)) or not 0 <= now - stamp <= 900:
        errors.append("the review is missing a fresh time")
    if checked.get("writing_session") and not checked.get("reading_session"):
        errors.append("the reading session is unproven")
    same_session = bool(checked.get("writing_session")) and checked.get("writing_session") == checked.get(
        "reading_session"
    )
    if (
        not checked.get("author")
        or not checked.get("reviewer")
        or checked.get("author") == checked.get("reviewer")
        or same_session
    ):
        errors.append("the writer cannot review the mail")
    if checked.get("verdict") != "ok" or not checked.get("facts"):
        errors.append("not every fact is proven right")
    for value in checked.get("facts", []):
        fact = cast(dict[str, Any], value) if isinstance(value, dict) else {}
        if fact.get("verdict") != "right" or not all(
            isinstance(fact.get(key), str) and fact[key].strip() for key in ("fact", "looked_at")
        ):
            errors.append("a fact is wrong or lacks live evidence")
    for key, limit in (("doc_at", 1800), ("left_at", 21600)):
        stamp = checked.get(key)
        if not isinstance(stamp, (int, float)) or not 0 <= now - stamp <= limit:
            errors.append("the document or remaining work is stale or unproven")
    return errors


def sent(record: Record, report: dict[str, Any], now: float, by: tuple[str, str] | None = None) -> None:
    history = record["history"]
    digest = report.get("digest")
    pending = history.get("pending")
    if not pending:
        if digest and history.get("receipt_digest") == digest and history.get("message_id") == report.get("message_id"):
            return
        raise ValueError("no approved send")
    if not digest or pending.get("digest") != digest:
        raise ValueError("the receipt is of different text")
    history["review"] = pending["review"]
    commits = {*history.get("reported_commits", []), *pending["commits"]}
    history["last_sent"] = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    history["sender"] = None if by is None else Sender(seat=by[0], agent=by[1], at=history["last_sent"])
    history["left"], history["reported_commits"] = pending["left"], sorted(commits)
    history["receipt_digest"], history["message_id"] = digest, report.get("message_id")
    del history["pending"]
    record["review"], record["lock"] = None, None


def sent_by(record: Record) -> Sender | None:
    """Who sent the last email; None for one recorded without its sender. An older install leaves the name of an earlier
    send in place, whose time is not that of the last."""
    sender: Sender | None = record["history"].get("sender")
    return sender if sender and sender["at"] == record["history"].get("last_sent") else None


def save_copy(store: RedisStore, repo: str, copy: dict[str, Any]) -> None:
    """Keep the operator's doc as a master with the Google sign in just read it, for a sender on any computer. It is the
    repository's only copy; of two saves at the same time the later write stays."""
    states = AtomicStateStore(store.redis, DOC_BUCKET)
    value = json.dumps(copy).encode()
    for _ in range(WRITE_TRIES):
        entry = states.get(repo)
        try:
            if entry is None:
                states.create(repo, value)
            else:
                states.update(repo, value, entry.revision)
            return
        except StateConflict:
            continue
    raise StateConflict(f"the doc copy of {repo} kept changing")


def newest_copy(store: RedisStore, repo: str) -> dict[str, Any] | None:
    entry = AtomicStateStore(store.redis, DOC_BUCKET).get(repo)
    return None if entry is None else json.loads(entry.value)


def _session(store: RedisStore) -> tuple[str, str, str] | None:
    """The swarm of this session with the seat and name of its agent, both empty when it holds no seat; None outside a
    swarm."""
    from scripts.seat_brief import sources

    if (session := sources.swarm_seat(os.environ)) is None:
        return None
    agent = session.agent(store)
    return (session.slug, agent.seat, agent.name) if agent else (session.slug, "", "")


def _sender(store: RedisStore, name: str) -> tuple[str, str] | None:
    """The seat and agent of this session, the given name standing for an agent without a seat. None while the agents
    cannot be read: a mail that left must be recorded, or it goes out again."""
    from scripts.swarm import fencing

    try:
        _, seat, agent = _session(store) or ("", "", "")
    except fencing.unavailable():
        return None
    return seat, agent or name


def may_send(store: RedisStore) -> bool:
    """Whether this session may send the email: a session outside a swarm, or the agent in the seat that acts as front
    door or in its slave seat. An agent that holds no seat may not."""
    from scripts.swarm_v2 import slave_seats, stand_in

    if (session := _session(store)) is None:
        return True
    slug, seat, _ = session
    acting = stand_in.acting_seat(store.redis, slug)
    return seat in (acting, slave_seats.slave_seat_address(slug, acting))


def _act(
    action: str, record: Record, given: dict[str, Any], now: float, by: str, store: RedisStore, address: bool
) -> tuple[int, str]:
    from scripts.routing import login_notices

    match action:
        case "due":
            return 0, "yes" if may_send(store) and due(record, now) else "no"
        case "lock":
            return (
                (0, "locked")
                if may_send(store) and lock(record, by, now, given.get("_writing_session", ""))
                else (1, "refused")
            )
        case "renew":
            return (0, "locked") if may_send(store) and renew(record, by, now) else (1, "refused")
        case "unlock":
            unlock(record, by)
            return 0, "unlocked"
        case "settings":
            settings(record, given, now)
            return 0, "saved"
        case "sent":
            try:
                sent(record, given, now, _sender(store, by))
            except ValueError:
                return 1, "refused"
            return 0, "recorded"
        case "logins":
            return 0, login_notices.line(store, sent_at(record), now)
        case "review":
            return 0, json.dumps(record.get("review"))
        case "review-save":
            if not _valid_review(given):
                return 1, "refused"
            review_save(record, given, now, by)
            return 0, "saved"
        case _:
            hidden = () if address else ("recipient",)
            state = {key: value for key, value in record["state"].items() if key not in hidden}
            return 0, json.dumps({"state": state, "history": record["history"]})


def server_now(store: RedisStore) -> float:
    seconds, micros = store.redis.time()
    return float(seconds) + float(micros) / 1_000_000


def mail_digest(mail: dict[str, Any]) -> str:
    fields = {key: mail[key] for key in ("subject", "html", "text")}
    return sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def approve(record: Record, report: dict[str, Any], now: float, by: str) -> None:
    held, review = record["lock"], record.get("review")
    if record["history"].get("pending") or not due(record, now):
        raise ValueError("the send is already approved or not due")
    if not held or held["by"] != by or not 0 <= now - held["at"] < LOCK_S:
        raise ValueError("the sender does not hold a fresh lock")
    errors = review_errors(review, report.get("digest", ""), now)
    if review and review.get("author") != by:
        errors.append("the review names another lock holder")
    if review and report.get("report_digest", "") != review.get("report_digest", ""):
        errors.append("the reviewed report changed")
    if errors:
        raise ValueError("; ".join(errors))
    record["history"]["pending"] = {**report, "at": now, "review": review}
    record["review"] = None


def left_time(document: dict[str, Any]) -> float | None:
    tabs = cast(list[dict[str, Any]], document.get("tabs") or [])
    body = cast(dict[str, Any], tabs[0]["documentTab"]["body"] if tabs else document.get("body", {}))
    for element in cast(list[dict[str, Any]], body.get("content", [])):
        paragraph = cast(dict[str, Any], element.get("paragraph", {}))
        runs = cast(list[dict[str, Any]], paragraph.get("elements", []))
        text = "".join(cast(dict[str, Any], run.get("textRun", {})).get("content", "") for run in runs)
        style = cast(dict[str, Any], paragraph.get("paragraphStyle", {})).get("namedStyleType", "")
        if style.startswith("HEADING_") and text.casefold().startswith("what is left"):
            match = re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", text)
            return datetime.fromisoformat(match[0]).timestamp() if match else None
    return None


def file_values(
    store: RedisStore, repo: str, mail_path: str, report_path: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    raw = json.loads(Path(mail_path).read_text())
    if not isinstance(raw, dict):
        raise ValueError("the rendered mail is incomplete")
    mail = cast(dict[str, Any], raw)
    report: dict[str, Any] = json.loads(Path(report_path).read_text())
    if not all(isinstance(mail.get(key), str) and mail[key] for key in ("subject", "html", "text")):
        raise ValueError("the rendered mail is incomplete")
    if report.get("repo") != repo:
        raise ValueError("the report names another repository")
    copy = newest_copy(store, repo)
    if not copy or report.get("doc_at") != copy.get("saved_at"):
        raise ValueError("the report does not name the saved document")
    if left_time(copy["document"]) != report.get("left_at") or report.get("left_at") is None:
        raise ValueError("the report does not name the remaining work timestamp")
    values: dict[str, Any] = {
        "digest": mail_digest(mail),
        "left": report["doc"]["left"],
        "commits": [sha for item in report["details"] for sha in item.get("shas") or [item["sha"]]],
        "doc_at": copy["saved_at"],
        "left_at": report.get("left_at"),
        "report_digest": sha256(json.dumps(report, sort_keys=True).encode()).hexdigest(),
    }
    return mail, values


def send_file(store: RedisStore, repo: str, mail: dict[str, Any], report: dict[str, Any], by: str) -> tuple[int, str]:
    from scripts.swarm import operator_email

    bearer, url = os.environ.get(operator_email.GATEWAY_KEY), os.environ.get(operator_email.GATEWAY_URL)
    record = read(store, repo, Path.home())
    recipient = record["state"].get("recipient") if record else None
    transport = cast(Callable[[str, str, dict[str, Any]], dict[str, Any]], operator_email.gateway_send)
    if not bearer or not url or not recipient or not may_send(store):
        return 1, "refused"
    try:
        change(store, repo, Path.home(), lambda record: approve(record, report, server_now(store), by))
    except ValueError:
        return 1, "refused"
    try:
        reply = transport(
            url,
            bearer,
            {"to": recipient, "subject": mail["subject"], "body": mail["html"], "html": True, "use_template": True},
        )
        if reply.get("status") != "sent":
            return 1, "the transport outcome is unconfirmed; the send remains held"
    except Exception:
        return 1, "the transport outcome is unknown; the send remains held"
    receipt = {**report, "message_id": reply.get("message_id") or reply.get("id") or report["digest"]}
    change(store, repo, Path.home(), lambda record: sent(record, receipt, server_now(store), _sender(store, by)))
    return 0, "recorded"


def reading_session() -> str:
    return (
        os.environ.get("CLAUDE_CODE_SESSION_ID")
        or os.environ.get("CLAUDE_SESSION_ID")
        or os.environ.get("CODEX_THREAD_ID", "")
    )


def reading_key(session: str, repo: str, action: str, digest: str) -> str:
    return sha256(json.dumps([session, repo, action, digest]).encode()).hexdigest()


def issue_reading(store: RedisStore, identity: dict[str, Any], reference: str = "") -> None:
    key = reference or reading_key(identity["session"], identity["repo"], identity["action"], identity["digest"])
    states = AtomicStateStore(store.redis, READING_BUCKET)
    entry = states.get(key)
    value = json.dumps({**identity, "at": server_now(store)}).encode()
    if entry is None:
        states.create(key, value)
    else:
        states.update(key, value, entry.revision)


def take_reading(
    store: RedisStore, repo: str, action: str, values: dict[str, Any], reference: str = ""
) -> dict[str, Any]:
    session = reading_session()
    key = reference or reading_key(session, repo, action, values.get("digest", ""))
    states = AtomicStateStore(store.redis, READING_BUCKET)
    entry = states.get(key)
    if entry is None:
        return {}
    try:
        states.delete(key, entry.revision)
    except StateConflict:
        return {}
    proof: dict[str, Any] = json.loads(entry.value)
    stamp = proof.get("at")
    matches = all(
        proof.get(key) == value
        for key, value in (
            ("repo", repo),
            ("action", action),
            ("digest", values.get("digest", "")),
            ("report_digest", values.get("report_digest", "")),
        )
    )
    if not matches or (session and session != proof.get("session")):
        return {}
    if not isinstance(stamp, (int, float)) or not 0 <= server_now(store) - stamp <= READING_S:
        return {}
    return proof


def reading_values(
    store: RedisStore, repo: str, action: str, given: dict[str, Any], reference: str
) -> tuple[dict[str, Any], str]:
    values = {key: value for key, value in given.items() if not key.startswith("_")}
    proof = take_reading(store, repo, action, values, reference)
    values["_writing_session"] = proof.get("agent_id") or proof.get("session") or reading_session()
    if proof:
        values["_reading"] = proof
    return values, proof.get("by", "")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks progress-email")
    parser.add_argument(
        "action",
        choices=(
            "read",
            "due",
            "lock",
            "renew",
            "unlock",
            "settings",
            "sent",
            "logins",
            "save-doc",
            "doc",
            "review-save",
            "review",
            "clock",
            "send",
        ),
    )
    parser.add_argument("repo")
    parser.add_argument("--address", action="store_true")
    parser.add_argument("--mail")
    parser.add_argument("--report")
    parser.add_argument("--review-proof", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    by = os.environ.get("AGENTIHOOKS_AGENT_NAME") or socket.gethostname()
    given: dict[str, Any] = (
        json.load(sys.stdin) if args.action in ("settings", "sent", "save-doc", "review-save") else {}
    )
    store: RedisStore = swarm_store.connect()
    now = server_now(store)
    if args.action in ("review-save", "send") and (args.mail or args.report):
        try:
            mail, values = file_values(store, args.repo, args.mail, args.report)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            print(f"refused: {exc}")
            return 1
        if args.action == "send":
            code, text = send_file(store, args.repo, mail, values, by)
            print(text)
            return code
        given = {**given, **values, "verdict": given.get("verdict", "ok")}
    elif args.action == "send":
        print("refused")
        return 1
    if args.action in ("lock", "review-save") and isinstance(cast(object, given), dict):
        given, proven_by = reading_values(store, args.repo, args.action, given, args.review_proof)
        by = proven_by or by
    if args.action == "clock":
        code, text = 0, str(now)
    elif args.action == "doc":
        code, text = 0, json.dumps(newest_copy(store, args.repo))
    elif args.action != "save-doc":
        code, text = change(
            store, args.repo, Path.home(), lambda record: _act(args.action, record, given, now, by, store, args.address)
        )
    elif given and isinstance(cast(object, given), dict):
        save_copy(store, args.repo, {"saved_at": now, "by": by, "document": given})
        code, text = 0, "saved"
    else:
        code, text = 1, "refused"
    print(text)
    return code
