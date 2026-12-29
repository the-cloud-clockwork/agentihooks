"""agentihooks msg: durable messages between any two sessions.

agentihooks msg send ADDRESS [--fyi] TEXT...  everything after the address is the text
agentihooks msg inbox [--of ADDRESS]          this session's items with their state, or another seat's and the stores read
agentihooks msg inbox --unread                only the items not confirmed, read or closed yet
agentihooks msg read ID                       show an item with its history, mark it read
agentihooks msg reply ID [--fyi] TEXT...      answer the item's sender and close the item done
agentihooks msg close ID done|handoff ADDRESS|blocked WHAT|cancel [WHY]

--fyi marks an item that needs no work (a thanks, a confirmation): its receiver closes it done with nothing to name.

The sender is this session: AGENTIHOOKS_AGENT_NAME, else CLAUDE_CODE_SESSION_ID.
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from hooks.context.conditions import INBOX_SEND
from hooks.filters import check as filters
from scripts.inbox import links, outbox
from scripts.inbox.seats import is_seat
from scripts.inbox.store import (
    OPERATOR,
    ROW_BATCH,
    DuplicateItem,
    InboxError,
    InboxStore,
    Item,
    Unreachable,
    close_reason,
    connect,
    handoff_address,
)
from scripts.storage.errors import NotPermitted
from scripts.swarm import seat_fence
from scripts.swarm.naming import lane_of
from scripts.swarm_ledger import ledger_comments
from scripts.swarm_v2 import master_fence

SWARM = "swarm"
BROADCAST = "broadcast"
NOTICE_SENDERS = frozenset({SWARM, "ledger", "doctor-timer", BROADCAST})
UNREAD = ("pending", "delivered")


FYI = "--fyi"


def identity(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    me = env.get("AGENTIHOOKS_AGENT_NAME", "") or registered_name() or env.get("CLAUDE_CODE_SESSION_ID", "")
    if not me:
        raise InboxError("this session has no identity: set AGENTIHOOKS_AGENT_NAME or run inside a Claude Code session")
    return me


def registered_name() -> str:
    from hooks.context.account_sessions import agent_pid
    from hooks.context.broadcast import session_name

    return session_name(agent_pid())


def check_for_operator(address: str, text: str, kind: str = "chat", by: str = "") -> None:
    """A message to the operator is shown on the ledger page, so it must pass its chat or comment word rules now,
    unless a master lane sends it."""
    if address != OPERATOR:
        return
    try:
        ledger_comments.check(text, kind, by=by)
    except ValueError as exc:
        raise InboxError(str(exc)) from exc


def check_answer(store: InboxStore, item_id: str, sender: str, text: str, by: str = "") -> None:
    """An answer to an operator item on a ledger entry lands as a comment there, under the comment word rules."""
    if sender == OPERATOR:
        check_for_operator(sender, text, "comment" if store.entry_of(item_id) else "chat", by)


def informational(words: list[str]) -> tuple[bool, list[str]]:
    text = list(words)
    fyi = False
    if text[:1] == [FYI]:
        fyi, text = True, text[1:]
    if text[-1:] == [FYI]:
        fyi, text = True, text[:-1]
    return fyi, text


def refuse_replaced(store: InboxStore | None, me: str) -> None:
    """Refuse every inbox call of a master that another one replaced while it was silent, and tell it to end. A replay
    of queued ledger writes has no store while Redis is down; the ledger server refuses that master itself."""
    if store is None or lane_of(me) != seat_fence.MASTER:
        return
    if text := seat_fence.refusal(store.redis, me):
        raise InboxError(text)


def cmd_send(store: InboxStore, me: str, args: argparse.Namespace) -> None:
    fyi, words = informational(args.text)
    check_for_operator(args.address, " ".join(words), by=me)
    try:
        text = filters.screen(INBOX_SEND, " ".join(words))
    except ValueError as exc:
        raise InboxError(str(exc)) from exc
    submit(store, outbox.record("send", me, {"address": args.address, "text": text, "fyi": fyi}))


def of_another(store: InboxStore, address: str) -> list[Item]:
    """The items of address from every store that can hold them, which one line on stderr names."""
    try:
        stores = store.holders(address)
        items = store.mailbox_across(address, stores)
    except NotPermitted as exc:
        raise InboxError(f"this login may not read the messages of {address}, so none are listed") from exc
    names = ", ".join(f"hive {held.world}" if held.world else "the main store" for held in stores)
    print(f"messages of {address} read from: {names}", file=sys.stderr)
    return items


def cmd_inbox(store: InboxStore, me: str, args: argparse.Namespace) -> None:
    refuse_replaced(store, me)
    if args.of:
        links.check_observe(store, me, args.of)
    items = of_another(store, args.of) if args.of else store.mailbox(me)
    if args.unread:
        items = [item for item in items if item.state in UNREAD]
    if args.page:
        items = items[(args.page - 1) * args.size : args.page * args.size]
    for item in items:
        print(f"{item.id}\t{item.state}\t{item.sender}\t{item.text.splitlines()[0]}")


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"{value} must be at least 1")
    return number


def cmd_read(store: InboxStore, me: str, args: argparse.Namespace) -> None:
    refuse_replaced(store, me)
    item = store.read(args.id, me)
    print(json.dumps({**asdict(item), "history": store.history(item.id)}))


def cmd_reply(store: InboxStore, me: str, args: argparse.Namespace) -> None:
    fyi, words = informational(args.text)
    submit(store, outbox.record("reply", me, {"id": args.id, "text": " ".join(words), "fyi": fyi}))


def cmd_close(store, me, args):
    detail = " ".join(args.detail)
    close_reason(args.kind, detail)
    submit(store, outbox.record("close", me, {"kind": args.kind, "detail": detail}, item=args.id))


def submit(store, record):
    print(json.dumps(outbox.submit(store, record, apply)))


def apply(store: InboxStore, record: dict) -> dict:
    """Run one outbox record against Redis: the command itself, live or replayed."""
    refuse_replaced(store, record["by"])
    return APPLY[record["op"]](store, record["by"], record)


def _apply_send(store: InboxStore, me: str, record: dict[str, Any]) -> dict[str, Any]:
    from scripts.inbox.addresses import check_address, dispatcher_status
    from scripts.inbox.recipient import empty_seat

    args = record["args"]
    address = _operator_door(store, me) if store.names.resolve(args["address"]) == OPERATOR else args["address"]
    check_address(store, me, address)
    links.check_send(store, me, address)
    status = dispatcher_status(store, address) if not args["fyi"] else {}
    address = status.get("dispatch", {}).get("owner", address)
    crossing = master_fence.check_send(store, me, address)
    hint = empty_seat(store, me, address)
    task = store.receiver_task(address)
    item = store.send(me, address, args["text"], fyi=args["fyi"], task=task, item_id=record["item"])
    master_fence.crossed(store, crossing, item.id)
    result = {"id": item.id, "from": item.sender, "to": item.address, "state": item.state}
    return result | status | hint


def _operator_door(store, me):
    """Only the front door master writes to the operator, and never first: any other agent's message goes to it."""
    door, holds = store.front_door_of(me)
    if holds or not door:
        raise InboxError(f"no agent writes to the operator first, so {me} cannot send to him; answer his item instead")
    return door


def _apply_reply(store: InboxStore, me: str, record: dict[str, Any]) -> dict[str, Any]:
    from scripts.inbox.addresses import check_address

    args = record["args"]
    item = store.get(args["id"])
    sender = item.sender
    if sender in NOTICE_SENDERS:
        close = {"kind": "done", "detail": args["text"]}
        return _apply_close(store, me, {**record, "item": args["id"], "args": close})
    check_address(store, me, sender)
    crossing = None
    if not store.reached_through_pool(item, me):
        crossing = master_fence.check_send(store, me, sender)
    check_answer(store, args["id"], sender, args["text"], me)
    answer = store.reply(args["id"], me, args["text"], fyi=args["fyi"], answer_id=record["item"])
    master_fence.crossed(store, crossing, answer.id)
    return {"id": answer.id, "to": answer.address, "closed": args["id"]}


def _apply_close(store: InboxStore, me: str, record: dict[str, Any]) -> dict[str, Any]:
    args = record["args"]
    state, reason = close_reason(args["kind"], args["detail"])
    handoff_id = ""
    address = handoff_address(args["detail"])
    if args["kind"] == "handoff" and is_seat(address):
        handoff_id = args.get("handoff_id") or record.get("sum", "")
        history = store.history(record["item"]) or store.home_store(address).history(record["item"])
        if any(
            entry.get("handoff_id") == handoff_id and store.names.resolve(entry["by"]) == store.names.resolve(me)
            for entry in history
        ):
            raise DuplicateItem(f"message {record['item']} was already {reason}")
    item = store.get(record["item"])
    if (item.state, item.reason) == (state, reason) and _closed_by(store, item, me):
        raise DuplicateItem(f"message {item.id} is already closed: {item.reason}")
    if handoff_id:
        item = store.close(record["item"], me, args["kind"], args["detail"], handoff_id=handoff_id)
    else:
        item = store.close(record["item"], me, args["kind"], args["detail"])
    assert item is not None
    result: dict[str, Any] = {"id": item.id, "state": item.state, "reason": item.reason}
    if args["kind"] == "handoff" and item.state == "handed_off":
        note = f"nothing was delivered: {address} has no live receiver, so the item is only closed here"
        result |= {"delivered": False, "note": note}
    return result


def _closed_by(store: InboxStore, item, me: str) -> bool:
    closing = [entry for entry in store.history(item.id) if "state" in entry][-1]
    return closing["state"] == item.state and store.names.resolve(closing["by"]) == store.names.resolve(me)


def _apply_say(store, me, record):
    from scripts.swarm import delivery

    return delivery.apply_say(store, me, record)


APPLY = {
    "send": _apply_send,
    "reply": _apply_reply,
    "close": _apply_close,
    "post": outbox.apply_post,
    "say": _apply_say,
    "ledger": outbox.apply_ledger,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentihooks msg", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    send = sub.add_parser("send")
    send.add_argument("address")
    send.add_argument("text", nargs=argparse.REMAINDER)
    send.set_defaults(func=cmd_send)
    inbox = sub.add_parser("inbox")
    inbox.add_argument("--of", default="", metavar="ADDRESS")
    inbox.add_argument(
        "--status",
        action="store_true",
        help="read only seat consumer and timer metadata as JSON; requires --of SEAT@SWARM",
    )
    inbox.add_argument("--unread", action="store_true", help="only the items nobody confirmed, read or closed")
    inbox.add_argument("--page", type=positive_int)
    inbox.add_argument("--size", type=positive_int, default=ROW_BATCH)
    inbox.set_defaults(func=cmd_inbox)
    read = sub.add_parser("read")
    read.add_argument("id")
    read.set_defaults(func=cmd_read)
    reply = sub.add_parser("reply")
    reply.add_argument("id")
    reply.add_argument("text", nargs=argparse.REMAINDER)
    reply.set_defaults(func=cmd_reply)
    close = sub.add_parser("close")
    close.add_argument("id")
    close.add_argument("kind", nargs="?", default="")
    close.add_argument("detail", nargs=argparse.REMAINDER)
    close.set_defaults(func=cmd_close)
    return parser


def connected(cmd: str) -> InboxStore | None:
    try:
        return connect()
    except Unreachable:
        if cmd in APPLY:
            return None
        raise


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "inbox" and args.status:
            from scripts.inbox.inspection import read

            print(json.dumps(read(args.of), sort_keys=True))
            return 0
        me = identity()
        args.func(connected(args.cmd), me, args)
    except InboxError as exc:
        print(f"agentihooks msg: {exc}", file=sys.stderr)
        return 1
    return 0
