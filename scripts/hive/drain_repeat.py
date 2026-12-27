"""The second hand off order of a hive drain, for a worker that left no handoff minutes after its first one."""

import contextlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from scripts.hive import master_notice
from scripts.hive.handoff_order import SENDER
from scripts.inbox.seats import seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm.naming import MASTER_KINDS

if TYPE_CHECKING:
    from scripts.inbox.store import InboxStore
    from scripts.swarm.store import AgentRecord

REPEAT_S = 300
LATE = (
    "{name} on task {task} runs on hive {hive}, which is stopping, and has written no handoff {minutes} minutes after "
    "its order. It just got the order once more; look at its session, because the stop ends it."
)
Key = tuple[str, str]


@dataclass
class Repeats:
    """What one drain knows of its second orders: when it first saw each order out, the items it sent again and the
    workers it named."""

    since: dict[Key, float] = field(default_factory=dict[Key, float])
    sent: dict[Key, str] = field(default_factory=dict[Key, str])
    named: set[Key] = field(default_factory=set[Key])

    def run(
        self,
        inbox: "InboxStore",
        ordered: dict[Key, str],
        waiting: "list[tuple[str, AgentRecord]]",
        text: str,
        hive: str,
        now: float,
    ) -> None:
        """Order each worker of ``waiting`` once more REPEAT_S after its first order and name it to the slave seat. A
        master or slave has its own order and time. Fixed item ids let a pass the store broke off run again."""
        for slug, agent in waiting:
            key = (slug, agent.name)
            if key not in ordered or key in self.named or agent.lane in MASTER_KINDS:
                continue
            if now - self.since.setdefault(key, now) < REPEAT_S:
                continue
            again = self.sent[key] = master_notice.once("drain-order-again", ordered[key])
            _send(inbox, SENDER, agent.name, text.format(hive=hive, slug=slug), again)
            late = LATE.format(name=agent.name, task=agent.task or "none", hive=hive, minutes=REPEAT_S // 60)
            note = master_notice.once("drain-order-late", ordered[key])
            _send(inbox, agent.name, seat_address(slug, "slave"), late, note, fyi=True)
            self.named.add(key)


def _send(inbox: "InboxStore", sender: str, address: str, text: str, item_id: str, fyi: bool = False) -> None:
    """Send one item unless the store holds it. The note to the slave seat goes out under the agent's own name, because
    the relay passes on only what an agent of the sending hive member sent."""
    from scripts.inbox.store import DuplicateItem

    with contextlib.suppress(DuplicateItem):
        inbox.send(sender, address, text, fyi=fyi, item_id=item_id)
