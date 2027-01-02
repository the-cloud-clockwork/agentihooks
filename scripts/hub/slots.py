"""Account slot admission the hub answers for hive members, so one account total spans every swarm."""

import functools
import json
import os
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from scripts import seat_priority, session_bands
from scripts.events.bus import Bus, PayloadTooLarge
from scripts.events.subjects import SLOTS
from scripts.hive import account_slots, pod_identity, presence
from scripts.hub.claims_first import CLAIMS

if TYPE_CHECKING:
    from scripts.hub.admission import Admission
    from scripts.hub.free_hub import FreeHub

BUCKETS = ("account-slots", "hive-slot-accounts")
QUEUE = "hub-slots"


def _heartbeat(slots: account_slots.Slots, request: dict[str, Any]) -> dict[str, int]:
    slots.heartbeat(request["report"], request["executions"])
    return session_bands.ceiling_answer(os.environ)


OPERATIONS: dict[str, Callable[[account_slots.Slots, dict[str, Any]], Any]] = {
    "take": lambda slots, request: slots.take(
        request["execution"],
        request["harness"],
        request.get("preferred", ""),
        master=request.get("master", False),
        **({"priority": seat_priority.Request(**request["priority"])} if request.get("priority") else {}),
        **({"previous": request["previous"]} if request.get("previous") else {}),
    ),
    "heartbeat": _heartbeat,
    "wait": lambda slots, request: slots.wait(
        request["execution"],
        request["harness"],
        request["account"],
        seat_priority.Request(**request["priority"]),
        request["reason"],
    ),
    "seated": lambda slots, request: slots.seated(
        request["execution"],
        seat_priority.Request(**request["priority"]),
        previous=request.get("previous", ""),
    ),
    "release": lambda slots, request: slots.release(
        request["execution"],
        request["harness"],
        request["account"],
        **({"keep_wait": True} if request.get("keep_wait") else {}),
        **({"previous": request["previous"]} if request.get("previous") else {}),
    ),
}


def _answer(bus: Bus, subject: str, data: bytes, clock: Callable[[], int], admitter: "Admission | None") -> Any:
    from scripts.hive import machine, owned_machines
    from scripts.hive.fresh_receipts import OPERATION as FRESH_RECEIPT
    from scripts.hive.starts import OPERATION as CLAIM_START
    from scripts.hub import admission, fresh_receipts, starts
    from scripts.swarm import install_wait

    parts = subject.split(".")
    if len(parts) != 3 or parts[0] != SLOTS:
        raise ValueError(f"not a slot request subject: {subject!r}")
    request = json.loads(data)
    operation = OPERATIONS.get(request.get("op"))
    admit = request.get("op") in admission.OPERATIONS
    claimed = admitter if request.get("op") == CLAIM_START else None
    judged = request.get("op") in (FRESH_RECEIPT, install_wait.OPERATION)
    machines = admitter if request.get("op") == owned_machines.OPERATION else None
    if operation is None and not admit and claimed is None and not judged and machines is None:
        raise ValueError(f"unknown slot operation {request.get('op')!r}")
    if request["hive"] != parts[2]:
        refusal = (
            f"slot request names hive {request['hive']!r} but the sending credential is bound to hive {parts[2]!r}"
        )
        print(f"hub: refused a {request['op']} in swarm {parts[1]}: {refusal}", file=sys.stderr)
        raise PermissionError(refusal)
    if judged:
        if admitter is None:
            raise PermissionError("the hub store is unavailable")
        if request["op"] == install_wait.OPERATION:
            return install_wait.accept(admitter.store, parts[1], parts[2], request)
        return fresh_receipts.accept(admitter.store, parts[1], parts[2], request, clock())
    if machines is not None:
        return sorted(machine.owned(machines.store.redis))
    if claimed is not None:
        return starts.claim(claimed.store, parts[1], request)
    if request.get("op") == "admit":
        with CLAIMS.answering():
            return cast(Any, admitter).admit(parts[1], request)
    if admit:
        return getattr(admitter, request["op"])(parts[1], request)
    pod = pod_identity.named(request)
    return operation(account_slots.Slots(bus, request["hive"], lambda: request["report"], clock, pod), request)


def handle(
    bus: Bus, subject: str, data: bytes, clock: Callable[[], int] = presence.now_ms, admitter: "Admission | None" = None
) -> bytes:
    try:
        answer = {"ok": True, "result": _answer(bus, subject, data, clock, admitter)}
    except KeyError as exc:
        answer = {"ok": False, "error": f"slot request is missing {exc.args[0]!r}"}
    except Exception as exc:
        answer = {"ok": False, "error": str(exc) or type(exc).__name__}
    return json.dumps(answer).encode()


def refusal(subject: str, data: bytes, error: PayloadTooLarge, admitter: "Admission") -> bytes:
    """The answer to a slot request whose own answer cannot cross the bus even compressed: an admission releases what
    it claimed and is held with the reason, any other operation answers the error."""
    request = json.loads(data)
    if request.get("op") != "admit":
        return json.dumps({"ok": False, "error": str(error)}).encode()
    return json.dumps({"ok": True, "result": admitter.unsent(subject.split(".")[1], request, str(error))}).encode()


def serve(
    bus: Bus,
    clock: Callable[[], int] = presence.now_ms,
    admitter: "Admission | None" = None,
    free: "FreeHub | None" = None,
) -> None:
    """Answer every hive's slot requests; with free, a claim goes to the hub without loops while there is one."""
    from scripts.hub import admission

    judge = admitter or admission.Admission()
    for bucket in BUCKETS:
        bus.state(bucket)

    def own(subject: str, data: bytes) -> bytes:
        return handle(bus, subject, data, clock, judge)

    def answer(subject: str, data: bytes) -> bytes:
        passed = free.passed(subject, data) if free else None
        return own(subject, data) if passed is None else passed

    refused = functools.partial(refusal, admitter=judge)
    bus.serve(f"{SLOTS}.*.*", QUEUE, answer, wait_ms=account_slots.REQUEST_TIMEOUT_MS, refusal=refused)
    if free:
        free.serve(own, refused)
