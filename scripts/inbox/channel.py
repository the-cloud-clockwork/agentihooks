"""The inbox as a Claude Code channel: an MCP server that pushes every inbox item for this session into the open
session the moment it lands, idle or busy, with a reply tool that answers it like msg reply. The harness runs the
prompt hook once for each push, so when more than WHOLE_MAX items wait it pushes one list that names them instead.

It serves the handshake protocol revisions alone: Claude Code registers no channel on a server that answers a later one.
A swarm Claude launch names it with --mcp-config and the development channels flag (launch_args). Each push claims
its item, so the next tool call hook never shows it again; the hook and the tick wake stay the path for a session
that runs without the channel.
"""

import json
import math
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts import tool_deps
from scripts.inbox import cron_text, outbox
from scripts.inbox.bus import FeedError, SeatFeed, feed_for
from scripts.inbox.cli import UNREAD, check_answer, identity, refuse_replaced
from scripts.inbox.look import Look, look_for
from scripts.inbox.seen import CLAIM_BATCH, claim, from_operator, leave_out
from scripts.inbox.store import NOTIFY, InboxError, InboxStore, Item, connect, now_ms, redelivery_ms

if TYPE_CHECKING:
    import anyio
    import mcp.types as types

NAME = "inbox"
FLAG = f"--dangerously-load-development-channels=server:{NAME}"
WARNING = "I am using this for local development"
ROOT = str(Path(__file__).resolve().parents[2])
RECHECK_S = 5.0
SETTLE_S = 1.0
RETRY_FIRST_S = 1.0
RETRY_MAX_S = 30.0
HEARTBEAT_S = 300.0
METHOD = "notifications/claude/channel"
UNSHOWN = "the inbox channel could not show it"
UNCONFIRMED_MAX = 10
WHOLE_MAX = 5
MINUTE_MS = 60_000
LIST_LINES = 10
LINE_MAX = 160


@dataclass
class Pushed:
    shown: set[str] = field(default_factory=set)
    held: set[str] = field(default_factory=set)
    poisoned: dict[str, int] = field(default_factory=dict)
    times: list[int] = field(default_factory=list)
    listed: set[str] = field(default_factory=set)
    listed_at: int = 0
    senders: dict[str, str] = field(default_factory=dict)


def launch_args(root: str = ROOT, python: str = "", *, active: bool = True) -> list[str]:
    python = python or str(tool_deps.command_python() or sys.executable)
    entry = "main()" if active else "main(active=False)"
    code = f"import sys; sys.path.insert(0, {root!r}); from scripts.inbox.channel import main; {entry}"
    config = {"mcpServers": {NAME: {"command": python, "args": ["-I", "-c", code]}}}
    return [f"--mcp-config={json.dumps(config)}", FLAG]


def register(environ: dict[str, str]) -> None:
    from scripts import claude_trust
    from scripts.claude_config import claude_json

    config = claude_json(environ)
    config.parent.mkdir(parents=True, exist_ok=True)
    lock = config.with_name(config.name + ".lock")
    deadline = time.monotonic() + 3
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            if claude_trust._reclaim(lock):  # pyright: ignore[reportPrivateUsage]
                continue
            if time.monotonic() >= deadline:
                raise OSError(f"{lock} is held") from None
            time.sleep(0.1)
    try:
        data = claude_trust._read(config)
        servers = data.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError(f"{config} mcpServers is not a JSON object")
        server = json.loads(launch_args(active=False)[0].removeprefix("--mcp-config="))["mcpServers"][NAME]
        if servers.get(NAME) != server:
            servers[NAME] = server
            claude_trust._write(config, data)
    finally:
        lock.rmdir()


def event(item):
    meta = {"item_id": item.id, "sender": item.sender, "sent_at_ms": str(item.created_at)}
    content = f"Information only; closes on read or confirmed receipt.\n{item.text}" if item.fyi else item.text
    return {"method": METHOD, "params": {"content": content, "meta": meta}}


def backlog(waiting: list[Item], now: int) -> dict[str, Any]:
    """One notification that counts the waiting items and names the newest, work before information. It delivers none of
    them, so no hook confirms or closes an item the session has not read."""
    newest = sorted(reversed(waiting), key=lambda item: item.fyi)[:LIST_LINES]
    lines = [
        f"{item.id} from {item.sender}{', information' if item.fyi else ''}: {item.text.strip().splitlines()[0][:LINE_MAX]}"
        for item in newest
    ]
    content = "\n".join(
        [
            f"{len(waiting)} messages wait in your inbox. The newest {len(lines)}, work before information:",
            *lines,
            "Your next tool calls hand over the waiting messages in full, oldest first. List them with agentihooks msg "
            "inbox --unread, read one with agentihooks msg read <id>, then answer or close each.",
        ]
    )
    meta = {"sender": NAME, "waiting": str(len(waiting)), "sent_at_ms": str(now)}
    return {"method": METHOD, "params": {"content": content, "meta": meta}}


def answer(store: InboxStore, me: str, item_id: str, text: str, to: str = "") -> str:
    """Answer an item; to is its sender where the session was shown it, who still gets a queued answer as a plain
    message once the item itself is gone."""

    def reply(live: InboxStore, entry: dict[str, Any]) -> dict[str, Any]:
        refuse_replaced(live, me)
        check_answer(live, item_id, live.get(item_id).sender, text, me)
        sent = live.reply(item_id, me, text, answer_id=entry["item"])
        return {"id": sent.id, "to": sent.address}

    try:
        outbox.flush(store)
        args = {"id": item_id, "text": text, "fyi": False} | ({"to": to} if to else {})
        found = outbox.submit(store, outbox.record("reply", me, args), reply)
    except InboxError as exc:
        return f"not sent: {exc}"
    if found.get("state") == "queued":
        return f"queued as message {found['id']}: the message store does not answer now; do not send it again"
    return f"sent to {found['to']} as message {found['id']}; message {item_id} is closed"


def _instructions(me):
    return (
        f'Inbox items for {me} arrive as <channel source="{NAME}" item_id="..." sender="..." sent_at_ms="...">. '
        "Act on the text. Answer one with the reply tool, passing item_id from the tag; close one that needs no "
        "answer with agentihooks msg close <item_id> done."
    )


def _tool() -> "types.Tool":
    import mcp.types as types

    return types.Tool(
        name="reply",
        description="Answer an inbox item: sends the text to its sender and closes the item done",
        input_schema={
            "type": "object",
            "properties": {"item_id": {"type": "string"}, "text": {"type": "string"}},
            "required": ["item_id", "text"],
        },
    )


async def _recheck(store: InboxStore, me: str, pubsub: Any, look: Look | None = None) -> None:
    import anyio

    from scripts.storage.errors import StoreError

    finished, error = anyio.Event(), None

    def listen() -> None:
        if look is None:
            pubsub.get_message(timeout=RECHECK_S)
        else:
            look.wait(pubsub, RECHECK_S)

    async def wait() -> None:
        nonlocal error
        try:
            await anyio.to_thread.run_sync(listen)
        except StoreError as exc:
            error = exc
        finally:
            finished.set()

    async with anyio.create_task_group() as group:
        group.start_soon(wait)
        try:
            await finished.wait()
        finally:
            if not finished.is_set():
                try:
                    store.redis.publish(NOTIFY, me)
                except StoreError:
                    pass
    if error is not None:
        raise error


async def _deliver(store: InboxStore, me: str, write: Any, pushed: Pushed) -> bool:
    """Push what the session has room for; whether any mail waited."""
    import mcp.types as types
    from mcp.shared.message import SessionMessage

    now, rest, waited = now_ms(), list[Item](), False
    pushed.held.intersection_update([item_id for item_id in pushed.held if _held(store, item_id)])
    pushed.times = [at for at in pushed.times if now - at < MINUTE_MS]
    room = max(0, min(UNCONFIRMED_MAX - len(pushed.held), WHOLE_MAX - len(pushed.times)))

    def choose(waiting: list[Item]) -> list[Item]:
        nonlocal waited
        waited = bool(waiting)
        rest.extend(item for item in waiting if not from_operator(item))
        his = [item for item in waiting if from_operator(item)]
        return his if len(rest) > WHOLE_MAX else his + rest[:room]

    claimed = claim(store, me, CLAIM_BATCH, pushed.poisoned, choose)
    items = [item for item in claimed if item.id not in pushed.shown]
    for index, item in enumerate(items):
        try:
            note = types.JSONRPCNotification(jsonrpc="2.0", **event(cron_text.shown(store, item)))
        except Exception:
            store.requeue(item.id, me, UNSHOWN)
            leave_out(pushed.poisoned, item.id)
            continue
        try:
            await write.send(SessionMessage(note))
        except BaseException:
            for unsent in items[index:]:
                store.requeue(unsent.id, me, UNSHOWN)
            raise
        pushed.shown.add(item.id)
        pushed.senders[item.id] = item.sender
        pushed.held.add(item.id)
        if not from_operator(item):
            pushed.times.append(now)
    if _list_due(pushed, rest, now):
        await write.send(SessionMessage(types.JSONRPCNotification(jsonrpc="2.0", **backlog(rest, now))))
        pushed.listed, pushed.listed_at = {item.id for item in rest}, now
    return waited


def _list_due(pushed: Pushed, rest: list[Item], now: int) -> bool:
    """Whether more items wait than come whole and the session has no list of them: none yet, one a redelivery window
    old, or one a minute old that misses a newer item."""
    if len(rest) <= WHOLE_MAX:
        return False
    since = now - pushed.listed_at
    return since >= MINUTE_MS and (since >= redelivery_ms() or any(item.id not in pushed.listed for item in rest))


def _held(store: InboxStore, item_id: str) -> bool:
    try:
        return store.get(item_id).state in UNREAD
    except InboxError:
        return False


async def _look(
    store: InboxStore, me: str, write: Any, pushed: Pushed, feed: SeatFeed | None, look: Look | None
) -> None:
    """Push the mail that waits, unless look says that nothing changed since the last time."""
    if look is None:
        await _deliver(store, me, write, pushed)
        return
    if not look.news():
        return
    waited = await _deliver(store, me, write, pushed)
    held = {*pushed.held}
    if feed is not None:
        await _receipts(feed)
        held.update(feed.held)
    look.read(waited, held, RECHECK_S)


async def _push(
    store: "InboxStore",
    me: str,
    write: Any,
    ready: "anyio.Event",
    feed: SeatFeed | None = None,
    pushed: Pushed | None = None,
) -> None:
    import anyio

    pubsub, delay, beat = None, RETRY_FIRST_S, -math.inf
    pushed, look = pushed or Pushed(), look_for(store, me)
    hears = feed is None or look is not None
    try:
        _log(f"push loop for {me} waiting for the tools list")
        await ready.wait()
        await anyio.sleep(SETTLE_S)
        while True:
            try:
                beat = _heartbeat(me, beat, len(pushed.shown))
                if pubsub is None and hears:
                    pubsub = store.redis.pubsub()
                    pubsub.subscribe(NOTIFY)
                await _look(store, me, write, pushed, feed, look)
                if hears:
                    await _recheck(store, me, pubsub, look)
                else:
                    await _pull(feed)
                delay = RETRY_FIRST_S
            except Exception:
                if isinstance(sys.exc_info()[1], (anyio.BrokenResourceError, anyio.ClosedResourceError)):
                    raise
                _log(f"push pass failed for {me}; retrying in {delay:g}s\n{traceback.format_exc()}")
                if pubsub is not None:
                    _close(pubsub)
                    pubsub = None
                await anyio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX_S)
    finally:
        if pubsub is not None:
            pubsub.close()
        if feed is not None:
            feed.close()


def _log(text: str) -> None:
    try:
        print(f"agentihooks inbox channel: {text}", file=sys.stderr)
    except (OSError, ValueError):
        pass


def _close(pubsub: Any) -> None:
    try:
        pubsub.close()
    except Exception:
        _log(f"closing the inbox subscription failed\n{traceback.format_exc()}")


def _feed(store: "InboxStore", me: str) -> SeatFeed | None:
    try:
        return feed_for(store, me)
    except Exception:
        _log(f"seat feed failed for {me}; pushing from Redis notify\n{traceback.format_exc()}")
        return None


def _heartbeat(me: str, last: float, shown: int) -> float:
    now = time.monotonic()
    if now - last < HEARTBEAT_S:
        return last
    _log(f"push loop alive for {me}; {shown} items pushed")
    return now


async def _pull(feed):
    import anyio

    try:
        await anyio.to_thread.run_sync(feed.settle)
        await anyio.to_thread.run_sync(feed.wait, int(RECHECK_S * 1000))
    except FeedError:
        pass


async def _receipts(feed: SeatFeed) -> None:
    """Take the receipts that came for the seat and settle those of items the session is done with."""
    import anyio

    try:
        await anyio.to_thread.run_sync(feed.wait, 0)
        await anyio.to_thread.run_sync(feed.settle)
    except FeedError:
        pass


async def run(
    store: "InboxStore | None", me: str, read: Any, write: Any, active: bool = True, feed: SeatFeed | None = None
) -> None:
    import anyio
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.server.runner import serve_loop

    ready, pushed = anyio.Event(), Pushed()

    async def list_tools(context: object, params: object) -> types.ListToolsResult:
        ready.set()
        return types.ListToolsResult(tools=[_tool()])

    async def call_tool(context: object, params: types.CallToolRequestParams) -> types.CallToolResult:
        sent = params.arguments or {}
        if store is None:
            text = "not sent: Redis is unavailable; retry once it returns"
        else:
            text = answer(store, me, sent["item_id"], sent["text"], pushed.senders.get(sent["item_id"], ""))
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)])

    server = Server(NAME, instructions=_instructions(me), on_list_tools=list_tools, on_call_tool=call_tool)

    async def push() -> None:
        nonlocal store
        delay = 1.0
        while store is None:
            try:
                store = await anyio.to_thread.run_sync(connect)
            except Exception:
                _log(f"inbox connect failed for {me}; retrying in {delay:g}s\n{traceback.format_exc()}")
                await anyio.sleep(delay)
                delay = min(delay * 2, 30.0)
        await _push(store, me, write, ready, feed if feed is not None else _feed(store, me), pushed)

    options = server.create_initialization_options(experimental_capabilities={"claude/channel": {}})
    async with anyio.create_task_group() as group:
        if active:
            group.start_soon(push)
        await serve_loop(server, read, write, lifespan_state={}, init_options=options)
        group.cancel_scope.cancel()


async def serve(store, me, active=True):
    from mcp.server.stdio import stdio_server

    async with stdio_server() as (read, write):
        await run(store, me, read, write, active)


def main(active: bool = True) -> None:
    import anyio

    sys.argv[0] = "inbox-channel"
    try:
        me = identity() if active else ""
    except InboxError as exc:
        print(f"agentihooks inbox channel: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    try:
        store = connect() if active else None
    except InboxError:
        store = None
    if active:
        anyio.run(serve, store, me)
    else:
        anyio.run(serve, store, me, False)
