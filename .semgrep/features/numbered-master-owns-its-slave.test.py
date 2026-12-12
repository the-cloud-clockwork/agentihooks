from typing import Any

from scripts.inbox.seats import seat_address
from scripts.swarm_v2.slave_seats import master_of_slave


# ruleid: feature-numbered-master-owns-its-slave
def check_send(inbox: Any, sender: str, address: str) -> None:
    task = inbox.receiver_task(address)
    inbox.owner(f"tasks/{task}")


# ruleid: feature-numbered-master-owns-its-slave
def check_send(inbox: Any, sender: str, address: str) -> None:  # noqa: F811
    task = inbox.receiver_task(address)
    master_of_slave(task)
    inbox.owner(f"tasks/{task}")


# ok: feature-numbered-master-owns-its-slave
def check_send(inbox: Any, sender: str, address: str) -> None:  # noqa: F811
    task = inbox.receiver_task(address)
    paired = seat_address("swarm", master_of_slave(task))
    owner = paired if paired in inbox.live else inbox.lead
    inbox.deliver(owner)
