"""Alerts: the server raises one from each new ledger warning and sends it to its target's inbox; anyone claims it
and closes it done with an outcome."""

from typing import Any

from scripts.swarm_ledger import ports
from scripts.swarm_ledger.op_context import OpContext

SETTLING = ("alert_claim", "alert_close")
OPS = (*SETTLING, "alert_raise")
SIZE, SYNC, PROMOTION, RELEASE = "size", "sync", "promotion", "release"
SEAT, SPAWN, MERGE = "seat", "spawn", "merge"
INBOX, SETUP, AUTOSCALER, SLAVE = "inbox", "setup", "autoscaler", "slave"
WRITER = "writer"
TARGETS = {
    WRITER: "master",
    SIZE: "master",
    SYNC: "master",
    PROMOTION: "master",
    RELEASE: "master",
    SEAT: "master",
    SPAWN: "master",
    MERGE: "master",
    INBOX: "master",
    SETUP: "master",
    AUTOSCALER: "master",
    SLAVE: "master",
}
RAISED = (PROMOTION, RELEASE, SEAT, SPAWN, MERGE, INBOX, SETUP, AUTOSCALER, SLAVE)
ITEMIZED = (INBOX, SETUP, SLAVE)
OPEN, CLAIMED, DONE = "open", "claimed", "done"
OPERATOR = "operator"
SENDER = "ledger"
DONE_KEPT = 200
MAX_OUTCOME = 2000
SENT_TTL_S = 30 * 24 * 3600


UNREAD_ADDRESS = "inbox-address:"


def check_raise(op):
    by, text, item = op.get("by"), op.get("text"), op.get("item", "")
    if (
        set(op) - {"item"} != {"op", "id", "by", "source", "text"}
        or op["source"] not in RAISED
        or not isinstance(by, str)
        or not by.strip()
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > MAX_OUTCOME
        or not isinstance(item, str)
        or ("item" in op or op["source"] in ITEMIZED)
        and not (op["source"] in ITEMIZED and item)
    ):
        raise ValueError(
            f"alert_raise takes by, a source among {RAISED}, a text of up to {MAX_OUTCOME} characters "
            f"and, for {' and '.join(ITEMIZED)}, an item"
        )


def raise_source(doc: dict[str, Any], ctx: OpContext, source: str, text: str, item: str | None = None) -> bool:
    rows = doc.setdefault("alerts", [])
    for alert in rows:
        if alert["source"] == source and alert.get("item") == item and alert["state"] != DONE:
            if source == INBOX and item and item.startswith(UNREAD_ADDRESS) and alert["text"] != text:
                alert["text"] = text
                ctx.dirty = True
            return True
    if item:
        new_alert(doc, ctx, source, text, TARGETS[source])["item"] = item
    else:
        raise_warning(doc, ctx, (source, text), [])
    return True


def check(op):
    if op["op"] == "alert_raise":
        return check_raise(op)
    closing = op["op"] == "alert_close"
    allowed = {"op", "id", "target", "by", *(("outcome", "item") if closing else ())}
    keys = [key for key in ("target", "item") if key in op]
    if set(op) - allowed or len(keys) != 1 or not isinstance(op[keys[0]], str) or not op[keys[0]]:
        instead = ", or an inbox item instead of target" if closing else ""
        raise ValueError(f"{op['op']} takes target, an alert id, and an optional by{instead}")
    if "by" in op and (not isinstance(op["by"], str) or not op["by"].strip()):
        raise ValueError(f"{op['op']} by must be a name")
    if closing:
        outcome = op.get("outcome")
        if not isinstance(outcome, str) or not outcome.strip() or len(outcome) > MAX_OUTCOME:
            raise ValueError(f"alert_close needs an outcome of up to {MAX_OUTCOME} characters")


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    if op["op"] == "alert_raise":
        return raise_source(doc, ctx, op["source"], op["text"].strip(), op.get("item"))
    if "item" in op:
        return close_item(doc, op, ctx)
    alert = next((a for a in doc.setdefault("alerts", []) if a["id"] == op["target"]), None)
    who = op.get("by", OPERATOR)
    if alert is None or alert["state"] == DONE:
        return settled(alert, op, ctx, who)
    target = f"alerts/{alert['id']}"
    if op["op"] == "alert_claim":
        if alert["state"] == CLAIMED:
            claimant = alert["claimed_by"]
            return claimant == who or refuse(ctx, f"alert_claim refused: alert {alert['id']} is claimed by {claimant}")
        alert.update(state=CLAIMED, claimed_by=who, claimed_at=ctx.at)
        ctx.record(who, "alert claimed", target, text=alert["text"])
        return True
    outcome = op["outcome"].strip()
    alert.update(state=DONE, closed_by=who, closed_at=ctx.at, outcome=outcome)
    ctx.record(who, "alert closed", target, text=outcome)
    return True


def settled(alert: dict[str, Any] | None, op: dict[str, Any], ctx: OpContext, who: str) -> bool:
    """A claim or close of a missing or closed alert: its own writer's succeeds unchanged, any other is refused."""
    if alert is None:
        return refuse(ctx, f"{op['op']} refused: alert {op['target']} does not exist on this ledger")
    if who == alert.get("writer"):
        return True
    closer, outcome = alert.get("closed_by"), alert.get("outcome")
    return refuse(ctx, f"{op['op']} refused: alert {alert['id']} is already closed by {closer}: {outcome}")


def settling_refusal(text: str) -> bool:
    """Whether a refusal is an alert claim's or close's own reason, which raises no new alert."""
    return text.startswith(tuple(f"{kind} refused: " for kind in SETTLING))


def awaits_build(text: str) -> bool:
    """Whether a close is refused only until the next update, which brings the check its task names; nobody has
    anything to do for it, so it raises no alert."""
    proof = ports.swarm().fresh_proof
    return proof.NAMELESS in text and proof.UNBUILT in text


def refuse(ctx: OpContext, reason: str) -> bool:
    """Record the server's reason for a refused alert op and refuse it."""
    ctx.refused.append(reason)
    return False


def close_item(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    who, outcome = op.get("by", OPERATOR), op["outcome"].strip()
    for alert in doc.setdefault("alerts", []):
        if alert["source"] in ITEMIZED and alert.get("item") == op["item"] and alert["state"] != DONE:
            alert.update(state=DONE, closed_by=who, closed_at=ctx.at, outcome=outcome)
            ctx.record(who, "alert closed", f"alerts/{alert['id']}", text=outcome)
    return True


def item(op: dict) -> str:
    if "task" in op:
        return f"tasks/{op['task']}"
    return op.get("item") or op.get("thread") or op.get("target") or op["op"]


def writer(op: dict, ctx: OpContext) -> str | None:
    return ctx.author(op["by"]) if op.get("by") else None


def close_refusal(alert: dict, ctx: OpContext, outcome: str) -> None:
    who = alert.get("writer") or SENDER
    alert.update(state=DONE, closed_by=who, closed_at=ctx.at, outcome=outcome)
    ctx.record(who, "alert closed", f"alerts/{alert['id']}", text=outcome)


def recovered(doc: dict, op: dict, ctx: OpContext) -> None:
    by, target_item = writer(op, ctx), item(op)
    for alert in doc.get("alerts", []):
        if (
            alert["state"] != DONE
            and alert["source"] == SYNC
            and alert.get("writer") == by
            and alert.get("item") == target_item
        ):
            close_refusal(alert, ctx, "The writer succeeded on the same item.")


def expired(alert: dict, at: int) -> bool:
    return (
        alert.get("source") == SYNC
        and alert["state"] != DONE
        and at - alert.get("last_refused_at", alert["at"]) >= 3600000
    )


def warning_raised(doc: dict, rev: int, at: int, warning: tuple, before: list) -> bool:
    source, text, *owner = warning
    writer, target_item = owner if owner else (None, None)
    rows = doc["alerts"]
    matching = [
        a
        for a in rows
        if a["text"] == text and (source != SYNC or (a.get("writer"), a.get("item")) == (writer, target_item))
    ]
    live = next((a for a in matching if a["state"] != DONE), None)
    if live:
        if source == SYNC and owner:
            live["last_refused_at"] = at
            return True
        return False
    if matching and text in before and not owner:
        return False
    alert = alert_row(doc, rev, at, source, text, writer if writer and writer != OPERATOR else TARGETS[source])
    if source == SYNC:
        alert.update(writer=writer, item=target_item, last_refused_at=at)
    return True


def raise_warning(doc: dict, ctx: OpContext, warning: tuple, before: list) -> None:
    if warning_raised(doc, ctx.rev, ctx.at, warning, before):
        ctx.dirty = True


def alert_row(doc: dict[str, Any], rev: int, at: int, source: str, text: str, target: str) -> dict[str, Any]:
    rows = doc["alerts"]
    alert = {
        "id": f"al-{rev}-{len(rows)}",
        "text": text,
        "source": source,
        "target": target,
        "state": OPEN,
        "at": at,
        "rev": rev,
    }
    rows.append(alert)
    return alert


def new_alert(doc: dict[str, Any], ctx: OpContext, source: str, text: str, target: str) -> dict[str, Any]:
    alert = alert_row(doc, ctx.rev, ctx.at, source, text, target)
    ctx.dirty = True
    return alert


def derive(doc: dict[str, Any], ctx: OpContext, raised: list[tuple], before: list) -> None:
    rows = doc.setdefault("alerts", [])
    for warning in raised:
        raise_warning(doc, ctx, warning, before)
    for alert in rows:
        if expired(alert, ctx.at):
            close_refusal(alert, ctx, "No repeat refusal for one hour.")
    done = [a for a in rows if a["state"] == DONE]
    gone = {id(a) for a in done[: max(0, len(done) - DONE_KEPT)]}
    if gone:
        doc["alerts"] = [a for a in rows if id(a) not in gone]


def message(slug, alert, tier="", doc=None):
    from scripts.swarm_ledger import ledger_blockers

    item = alert.get("item") or "<the item it concerns>"
    row = ledger_blockers.find(doc, item) if doc and ledger_blockers.ITEM_RE.match(item) else None
    step = ledger_blockers.notice(slug, tier, item, ledger_blockers.record(row))
    return (
        f"On ledger {slug}: alert {alert['id']} ({alert['source']}): {alert['text']}. Claim it with agentihooks "
        f"ledger --slug {slug} --as <you> alert claim {alert['id']}, then close it with alert close "
        f'{alert["id"]} "<outcome>". {step}'
    )


def deliver(
    inbox: Any,
    slug: str,
    alerts: list[dict[str, Any]],
    rev: int,
    master: str,
    since: int | None = None,
    render: Any = message,
) -> list[Any]:
    """Send each alert raised from since through rev to its target's inbox, once."""
    from scripts.inbox import outbox as sends

    outbox: Any = sends
    since = rev if since is None else since
    sent: list[Any] = []
    for alert in alerts:
        if alert["state"] != OPEN or not since <= alert.get("rev", -1) <= rev:
            continue
        mark = inbox.key("alert-sent", slug, alert["id"])
        if inbox.redis.exists(mark):
            continue
        address = master if alert["target"] in ("master", OPERATOR) else alert["target"]
        ref = ""
        if alert["source"] == INBOX and (alert.get("item") or "").startswith(UNREAD_ADDRESS):
            address, ref = f"master@{slug}", f"inbox-escalation:{alert['item']}"
        notice = outbox.Post(
            SENDER, address, render(slug, alert), ref=ref, item=outbox.stable_id("alert", slug, alert["id"])
        )
        item = outbox.post(inbox, notice)
        inbox.redis.set(mark, 1, ex=SENT_TTL_S)
        sent += [item] if item else []
    return sent
