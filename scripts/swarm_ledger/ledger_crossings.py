"""The message of a master, or of its slave, to the holder of a task another master seat owns. The master fence admits
the op and writes its row in the cross write record; the op itself changes nothing else."""

import re
from typing import Any

from scripts.swarm_ledger import ledger_relay
from scripts.swarm_ledger.op_context import OpContext

OPS = ("cross_message",)
FIELDS = {"op", "id", "by", "item", "message"}
ITEM_RE = re.compile(r"^tasks/[^/]+$")
SHAPE = "cross_message takes id, by, item tasks/<id> and message, the message id"


def check(op: dict[str, Any]) -> None:
    texts = set(op) == FIELDS and all(isinstance(value, str) and value for value in op.values())
    named = texts and ledger_relay.AUTHOR_RE.match(op["by"]) and op["by"] != "operator"
    if not (named and ITEM_RE.fullmatch(op["item"])):
        raise ValueError(SHAPE)


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    if not any(f"tasks/{task['id']}" == op["item"] for task in doc["tasks"]):
        ctx.refused.append(f"cross_message on {op['item']} refused: the ledger holds no such task")
        return False
    ctx.dirty = True
    return True
