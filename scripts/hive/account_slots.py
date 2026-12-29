import hashlib
import json
import os
import time
from collections.abc import Callable, Mapping
from typing import Any, cast

from scripts import local_secret, seat_priority, session_bands
from scripts.events import subjects
from scripts.events.bus import Bus, StateConflict
from scripts.events.config import SWARMS_ENV
from scripts.hive import pod_identity, presence

TTL_MS = presence.TTL_MS
LIVE = frozenset({"working", "running", "idle", "waiting", "blocked"})
ENDED = frozenset({"exited", "dead"})


HIVE_ENV = "AGENTIHOOKS_SLOT_HIVE"
EXECUTION_ENV = "AGENTIHOOKS_SLOT_EXECUTION"
ADMITTED_HIVE = "AGENTIHOOKS_ADMITTED_HIVE"
ADMITTED_EXECUTION = "AGENTIHOOKS_ADMITTED_EXECUTION"
PREVIOUS_ENV = "AGENTIHOOKS_SLOT_PREVIOUS"
UNTIL_ENV = "AGENTIHOOKS_LAUNCH_UNTIL"
UNBOUND = "hive"
REQUEST_TIMEOUT_MS = 10_000
RETRY_MS = 1_000
LOGIN_KINDS = ("subscription", "interactive")
NO_SLOT = "No account slot available"
UNANSWERED = "Account slot admission failed"
LAUNCH_DECISION = ("harness", "profile", "account", "model", "effort")
LAUNCH_PLACEMENT = ("overlays", "profile_decision", "launch_timings")


class Unavailable(RuntimeError):
    pass


def key(harness: str, account: str) -> str:
    return hashlib.sha256(json.dumps([harness, account]).encode()).hexdigest()


def _change(state, name, edit):
    for _ in range(4):
        entry = state.get(name)
        value = json.loads(entry.value) if entry else {}
        result = edit(value)
        encoded = json.dumps(value).encode()
        try:
            state.update(name, encoded, entry.revision) if entry else state.create(name, encoded)
            return result
        except StateConflict:
            continue
    raise StateConflict


def _live(value, now):
    for field in ("holders", "hives"):
        value[field] = {name: row for name, row in value.get(field, {}).items() if row["expires_ms"] > now}


def _used(value: dict[str, Any]) -> int:
    holders = value["holders"]
    manual = sum(max(row["sessions"] - len(row["observed"]), 0) for row in value["hives"].values())
    return sum(not row.get("master") for row in holders.values()) + manual


def _replacement(
    value: dict[str, Any], report: dict[str, Any], hive: str, harness: str, account: str, previous: str, master: bool
) -> bool:
    holders = value["holders"]
    old = holders.get(previous)
    observed = report["sessions"].get("_executions", {}).get(f"{harness}:{account}", [])
    unused = previous and not any(row.get("previous") == previous for row in holders.values())
    eligible = old and old["hive"] == hive and (master or not old.get("master"))
    return bool(unused and (eligible or (not old and previous in observed)))


def _cap(value: dict[str, Any], slot: dict[str, Any]) -> int:
    reported = min((row["cap"] for row in value["hives"].values()), default=slot["cap"])
    if slot["harness"] == "claude" and slot.get("kind") in LOGIN_KINDS:
        return session_bands.shared_cap(reported, os.environ)
    return reported


def seat_free(value: dict[str, Any], slot: dict[str, Any], now: int) -> bool:
    """Whether a worker's take of the account would be granted; a slot's credit is a seat its holder is about to free."""
    _live(value, now)
    return _slot_allowed(value, _cap(value, slot), False, "", slot.get("credit", 0))


def _slot_allowed(value: dict[str, Any], cap: int, master: bool, previous: str, credit: int) -> bool:
    if master:
        return cap > 0 and not any(
            row.get("master") for name, row in value["holders"].items() if not (credit and name == previous)
        )
    return cap > 0 and _used(value) - credit < cap


class Slots:
    def __init__(
        self,
        bus: Bus,
        hive: str,
        read: Callable[[], dict],
        clock: Callable[[], int] = presence.now_ms,
        member: str = "",
        priority_redis: Any = None,
    ) -> None:
        self.bus, self.hive, self.read, self.clock, self.member = bus, hive, read, clock, member
        self.priority_redis = priority_redis

    def _place(self) -> dict[str, str]:
        """The hive, and the pod where it names its pods, that a seat of this one is held from."""
        return {"hive": self.hive, **({pod_identity.FIELD: self.member} if self.member else {})}

    def _own(self, row: dict[str, Any]) -> bool:
        return row["hive"] == self.hive and self.member in ("", row.get(pod_identity.FIELD))

    def _accounts(self, slots):
        def remember(value):
            accounts = {tuple(item) for item in value.get("accounts", [])}
            accounts.update((item["harness"], item["account"]) for item in slots)
            value["accounts"] = sorted(accounts)
            return value["accounts"]

        return _change(self.bus.state("hive-slot-accounts"), key("hive", self.hive), remember)

    def heartbeat(self, report: dict, executions: dict) -> None:
        slots = {(item["harness"], item["account"]): item for item in report["slots"]}
        for harness, account in self._accounts(report["slots"]):

            def renew(value: dict[str, Any]) -> None:
                now = self.clock()
                _live(value, now)
                owned = {name: row for name, row in value["holders"].items() if row["hive"] == self.hive}
                for execution, row in owned.items():
                    state = executions.get(execution, {}).get("pane", {}).get("state")
                    if state in ENDED:
                        del value["holders"][execution]
                    elif state in LIVE:
                        row["expires_ms"] = now + TTL_MS
                observed = [
                    name
                    for name in report["sessions"].get("_executions", {}).get(f"{harness}:{account}", [])
                    if name in value["holders"] and value["holders"][name]["hive"] == self.hive
                ]
                slot = slots.get((harness, account))
                place = "/".join(self._place().values())
                if slot is not None or any(self._own(row) for row in value["holders"].values()):
                    value["hives"][place] = {
                        "cap": slot["cap"] if slot is not None else 0,
                        "sessions": report["sessions"].get(f"{harness}:{account}", 0),
                        "observed": observed,
                        "expires_ms": now + TTL_MS,
                    }
                else:
                    value["hives"].pop(place, None)

            _change(self.bus.state("account-slots"), key(harness, account), renew)

    def take(
        self,
        execution: str,
        harness: str,
        preferred: str = "",
        *,
        master: bool = False,
        previous: str = "",
        request: seat_priority.Request | None = None,
    ) -> str | None:
        report = cast(dict[str, Any], self.read())
        self.heartbeat(report, {})
        request = request or (
            seat_priority.recorded(self.priority_redis, execution, self.hive, "master" if master else "eng")
            if self.priority_redis is not None
            else seat_priority.Request("", execution, "master" if master else "eng", hive=self.hive)
        )
        for slot in report["slots"]:
            if slot["harness"] != harness or (preferred and slot["account"] != preferred):
                continue

            def reserve(value: dict[str, Any]) -> bool:
                now = self.clock()
                _live(value, now)
                holders = value["holders"]
                holder = holders.get(execution)
                cap = _cap(value, slot)
                old = holders.get(previous)
                credit = (
                    _replacement(value, report, self.hive, harness, slot["account"], previous, master)
                    if previous != execution
                    else 0
                )
                decision = seat_priority.decide(
                    self.priority_redis if self.priority_redis is not None else value,
                    request,
                    seat_priority.Resource(
                        f"account:{harness}:{slot['account']}", _used(value), cap, credit + int(bool(holder))
                    ),
                    now_ms=now,
                )
                if not decision.allowed or (not holder and not _slot_allowed(value, cap, master, previous, credit)):
                    return False
                if holder:
                    return holder["hive"] == self.hive
                row: dict[str, Any] = {**self._place(), "expires_ms": now + TTL_MS}
                if credit:
                    row["previous"] = previous
                    if old:
                        row["previous_holder"] = {
                            key: value
                            for key, value in holders.pop(previous).items()
                            if key in ("hive", pod_identity.FIELD, "expires_ms", "master")
                        }
                if master:
                    row["master"] = True
                holders[execution] = row
                return True

            if _change(self.bus.state("account-slots"), key(harness, slot["account"]), reserve):
                return slot["account"]
        return None

    def release(self, execution: str, harness: str, account: str, *, previous: str = "") -> None:
        def remove(value: dict[str, Any]) -> None:
            holders = value.get("holders", {})
            holder = holders.get(execution, {})
            if holder.get("hive") == self.hive:
                del holders[execution]
                if previous and holder.get("previous") == previous and holder.get("previous_holder"):
                    restored = holder["previous_holder"]
                    restored["expires_ms"] = self.clock() + TTL_MS
                    holders.setdefault(previous, restored)

        _change(self.bus.state("account-slots"), key(harness, account), remove)

    def launch(
        self,
        execution: str,
        harness: str,
        preferred: str,
        invoke: Callable[[str], Any],
        *,
        master: bool = False,
        previous: str = "",
    ) -> Any:
        try:
            options = {"previous": previous} if previous else {}
            account = self.take(execution, harness, preferred, master=master, **options)
        except Exception as exc:
            raise Unavailable(UNANSWERED) from exc
        if account is None:
            raise Unavailable(NO_SLOT)
        try:
            return invoke(account)
        except Exception as exc:
            if getattr(exc, "status", "") != "ambiguous":
                self.release(execution, harness, account, **options)
            raise


def request_subject(swarm: str, hive: str) -> str:
    return subjects.slot_request(swarm, hive)


def asker(bus: Any, swarm: str, hive: str, timeout_ms: int = REQUEST_TIMEOUT_MS) -> Callable[[dict], Any]:
    try:
        subject = request_subject(swarm, hive)
    except ValueError as exc:
        raise Unavailable(f"hive {hive!r} cannot ask for account slots ({exc})") from None

    def ask(request: dict) -> Any:
        answer = json.loads(bus.request(subject, json.dumps(request).encode(), timeout_ms))
        if not answer["ok"]:
            raise Unavailable(answer["error"])
        return answer["result"]

    return ask


class Remote(Slots):
    def __init__(
        self,
        ask: Callable[[dict], Any],
        hive: str,
        read: Callable[[], dict] | None = None,
        until_ms: int = 0,
        clock: Callable[[], int] = presence.now_ms,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.ask, self.hive, self.read = ask, hive, read
        self.until_ms, self.clock, self.sleep = until_ms, clock, sleep

    def _answered(self, request: dict[str, Any]) -> Any:
        """The hub's answer, asked for again after each unanswered request until the launch deadline. The hub grants
        one execution one slot, so a request whose answer was lost is safe to send again."""
        while True:
            try:
                return self.ask(request)
            except TimeoutError:
                if self.clock() + RETRY_MS >= self.until_ms:
                    raise
                self.sleep(RETRY_MS / 1_000)

    def heartbeat(self, report: dict, executions: dict) -> Any:
        request = {"op": "heartbeat", "hive": self.hive, "report": report, "executions": executions}
        return self.ask({**request, **pod_identity.own()})

    def take(
        self, execution: str, harness: str, preferred: str = "", *, master: bool = False, previous: str = ""
    ) -> str | None:
        request: dict[str, Any] = {
            "execution": execution,
            "harness": harness,
            "preferred": preferred,
            "report": self.read(),
        }
        if master:
            request["master"] = True
        if previous:
            request["previous"] = previous
        return self._answered({"op": "take", "hive": self.hive, **request, **pod_identity.own()})

    def release(self, execution: str, harness: str, account: str, *, previous: str = "") -> None:
        request = {"op": "release", "hive": self.hive, "execution": execution, "harness": harness, "account": account}
        if previous:
            request["previous"] = previous
        self.ask(request)


def _swarm(environ: Mapping[str, str]) -> str:
    return next((swarm for swarm in environ.get(SWARMS_ENV, "").split(",") if swarm), UNBOUND)


def _slots(bus: Bus, backend: str, hive: str, read: Callable[[], dict], environ: Mapping[str, str]) -> Slots:
    if backend == "memory":
        return Slots(bus, hive, read, member=pod_identity.name())
    return Remote(asker(bus, _swarm(environ), hive), hive, read, int(environ.get(UNTIL_ENV) or 0))


def _reading(hive: str, previous: str = "") -> dict[str, Any]:
    from hooks.context import account_sessions
    from scripts.hive import daemon
    from scripts.swarm.store import connect

    processes = account_sessions.local_processes()
    redis = connect().redis
    report = daemon.observe(processes=processes)
    daemon.adopt_caps(redis, report)
    observed = daemon._executions(redis, hive, processes)
    for harness, found in processes.items():
        for pid, account in found.items():
            if previous == f"pid:{hive}:{pid}":
                observed.setdefault(f"{harness}:{account}", []).append(previous)
    report["sessions"]["_executions"] = observed
    return report


def execute(
    harness: str,
    account: str,
    environ: Mapping[str, str],
    invoke: Callable[[dict[str, str]], Any],
    *,
    master: bool = False,
) -> Any:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.launch_admission import EXPORTS, MARK, check_account

    if held := local_secret.refusal():
        raise Unavailable(held)
    try:
        check_account(harness, account, environ)
    except RuntimeError as exc:
        raise Unavailable(str(exc)) from exc
    consumed = (UNTIL_ENV, *(EXPORTS if environ.get(MARK) else (HIVE_ENV, EXECUTION_ENV, PREVIOUS_ENV)))
    child = {name: value for name, value in environ.items() if name not in consumed}
    hive = environ.get(HIVE_ENV)
    if not hive:
        return invoke(child)
    config = BusConfig.from_environ()
    bus = open_bus(config)
    try:
        previous = environ.get(PREVIOUS_ENV, "")
        slots = _slots(
            bus, config.backend, hive, lambda: _reading(hive, previous) if previous else _reading(hive), environ
        )
        if environ.get(MARK):
            child.update({ADMITTED_HIVE: hive, ADMITTED_EXECUTION: environ[EXECUTION_ENV]})
        return slots.launch(
            environ[EXECUTION_ENV],
            harness,
            account,
            lambda selected: invoke(child),
            master=master or environ.get("AGENTIHOOKS_SUCCESSOR_MASTER") == "1",
            **({"previous": environ[PREVIOUS_ENV]} if environ.get(PREVIOUS_ENV) else {}),
        )
    finally:
        bus.close()


def room(hive: str, execution: str, harness: str, account: str) -> bool:
    """Whether the hub holds or takes a worker slot on ``account`` for ``execution`` on ``hive``, reserving it so the
    launcher's own take for the same execution finds the holder."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    config = BusConfig.from_environ()
    bus = open_bus(config)
    try:
        slots = _slots(bus, config.backend, hive, lambda: _reading(hive), os.environ)
        return slots.take(execution, harness, account) == account
    except Exception as exc:
        raise Unavailable(UNANSWERED) from exc
    finally:
        bus.close()


def release(hive: str, execution: str, harness: str, account: str) -> None:
    _remote(hive, lambda slots: slots.release(execution, harness, account))


def _remote(hive: str, act: Callable[["Remote"], Any]) -> Any:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    config = BusConfig.from_environ()
    if config.backend == "memory":
        return None
    bus = open_bus(config)
    try:
        return act(Remote(asker(bus, _swarm(os.environ), hive), hive))
    finally:
        bus.close()


def publish(hive: str, report: dict, hosted: dict) -> Any:
    """Renews the hive's slots and returns the hub's answer, which carries the swarm's session ceiling."""
    return _remote(hive, lambda slots: slots.heartbeat(report, hosted["executions"]))
