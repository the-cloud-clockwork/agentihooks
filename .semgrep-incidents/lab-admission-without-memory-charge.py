from typing import Any


def missing_charge(self: Any, units: Any, head: Any, job: Any) -> None:
    # ruleid: lab-admission-without-memory-charge
    self.queue.enqueue(units, head, {})
    # ruleid: lab-admission-without-memory-charge
    self.execution.queue.enqueue(units, head, {})
    # ruleid: lab-admission-without-memory-charge
    self.queue.claim(job, "worker", "token", 100, 0)


def charged(self: Any, units: Any, head: Any, job: Any, charges: Any, memory: Any) -> None:
    # ok: lab-admission-without-memory-charge
    self.queue.enqueue(units, head, charges)
    # ok: lab-admission-without-memory-charge
    self.execution.queue.enqueue(units, head, charges)
    # ok: lab-admission-without-memory-charge
    self.queue.claim(job, "worker", "token", 100, 0, memory)
