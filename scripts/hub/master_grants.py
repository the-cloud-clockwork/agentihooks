"""Hub grants of the Google sign in: one OpenBao token per master launch, ended when the master leaves.

A hive asks on its own subject for a master it launches and names a public key. The token goes back sealed to that key.
The hub keeps only its accessor, in one document of its own bucket, and writes the row before it mints: of two requests
one finds the row, and a launch that ended while its token was made has it revoked. A revoke that failed keeps its row
until a new delivery of the exit or the reconciler's next pass ends the token."""

import base64
import functools
import json
import os
import sys
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from scripts import openbao_kv
from scripts.events.bus import StateConflict
from scripts.events.envelope import Envelope
from scripts.events.subjects import GRANTS
from scripts.hive import agent_hives, auth, presence
from scripts.hub import lease
from scripts.hub.registry import Reactor
from scripts.swarm import naming, restore_parts
from scripts.swarm.default_models import MASTER_LANE
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import AgentRecord, RedisStore, connect
from scripts.updater import installed_version

QUEUE = BUCKET = "hub-master-grants"
INDEX = "grants"
ROLE = "agentihooks-master-google"
TOKEN_ENV = "AGENTIHOOKS_MASTER_GOOGLE_MINTER_TOKEN"
REQUEST_TIMEOUT_MS = 30_000
MINTING, GRANTED, ENDING, ENDED = "minting", "granted", "ending", "ended"
MALFORMED = "a grant request names an execution, its generation and a public key"
EXPIRED = "invalid accessor"
EDITS = 8
LOOKUP_TIMEOUT_S = 1.0
LOOKUP_WORKERS = threading.BoundedSemaphore(4)

Row = dict[str, Any]


class GrantRefused(RuntimeError):
    """The hub gives this request no token."""


@dataclass(frozen=True)
class Ask:
    swarm: str
    hive: str
    execution: str
    generation: int
    seal: Callable[[str], dict[str, str]]

    @property
    def row(self) -> str:
        return f"{self.swarm}/{self.execution}"


def minter(environ: Mapping[str, str]) -> openbao_kv.OpenBao | None:
    """The identity that mints and revokes the tokens, none while the hub's environment names no token of its own."""
    url, token = environ.get(openbao_kv.URL_ENV), environ.get(TOKEN_ENV)
    return openbao_kv.OpenBao(url, token) if url and token else None


def _sealer(public_key: str, bound: str) -> Callable[[str], dict[str, str]]:
    """Seals one text to an X25519 public key: the one time key is used once, so its nonce is zero, and the answer
    opens only for the launch bound names."""
    theirs = X25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
    ours = X25519PrivateKey.generate()
    shared, public = ours.exchange(theirs), ours.public_key().public_bytes_raw()
    secret = HKDF(SHA256(), 32, public + theirs.public_bytes_raw(), ROLE.encode()).derive(shared)

    def seal(text: str) -> dict[str, str]:
        sealed = ChaCha20Poly1305(secret).encrypt(bytes(12), text.encode(), bound.encode())
        return {"key": base64.b64encode(public).decode(), "sealed": base64.b64encode(sealed).decode()}

    return seal


def _asked(subject: str, data: bytes) -> Ask:
    parts = subject.split(".")
    if len(parts) != 3 or parts[0] != GRANTS:
        raise GrantRefused(f"not a grant request subject: {subject!r}")
    swarm, hive = parts[1], parts[2]
    try:
        asked = json.loads(data)
        execution, generation = asked["execution"], asked["generation"]
        if not isinstance(execution, str) or type(generation) is not int:
            raise TypeError
        seal = _sealer(asked["public_key"], f"{swarm}/{execution}/{generation}")
    except (KeyError, TypeError, ValueError):
        raise GrantRefused(MALFORMED) from None
    return Ask(swarm, hive, execution, generation, seal)


def _refused(row: Row | None, reason: str) -> Row | None:
    """The row after its grant ends: a token under way is revoked by the request that mints it."""
    if row is None or row["state"] in (ENDING, ENDED):
        return row
    return {**row, "state": ENDED if row["state"] == MINTING else ENDING, "reason": reason}


def _placed(store: RedisStore, ask: Ask, name: str) -> bool:
    """Whether the master was placed on the asking hive, since a member's own login may rewrite execution records. One
    with no placement passes only on a member that may start masters itself."""
    placed = agent_hives.hive_of(store, ask.swarm, name)
    return ask.hive in auth.masters(store.redis) if placed is None else placed == ask.hive


def _lookup_claim(row: Row | None, field: str, stamp: Row, generation: int | None) -> Row | None:
    if row is None or field in row or (field == "live_lookup" and row["state"] != GRANTED):
        return row
    return {**row, "generation": generation, field: stamp}


def _lookup(bao: openbao_kv.OpenBao, accessor: str, report: Callable[[str], None]) -> None:
    began = monotonic()
    completed = threading.Event()
    lock = threading.Lock()
    slots = LOOKUP_WORKERS

    def finish(state: str) -> None:
        with lock:
            if completed.is_set():
                return
            completed.set()
        timer.cancel()
        try:
            report(state)
        except Exception:
            pass

    def lookup() -> None:
        state = "unknown"
        try:
            answer = openbao_kv.lookup_accessor(bao, accessor)
            if monotonic() - began < LOOKUP_TIMEOUT_S and answer in ("valid", "invalid"):
                state = answer
        except Exception:
            pass
        finally:
            slots.release()
        finish(state)

    timer = threading.Timer(LOOKUP_TIMEOUT_S, finish, args=("unknown",))
    timer.daemon = True
    if not slots.acquire(blocking=False):
        finish("unknown")
        return
    try:
        timer.start()
        threading.Thread(target=lookup, daemon=True).start()
    except Exception:
        slots.release()
        finish("unknown")


class MasterGrants:
    def __init__(
        self,
        bus: Any,
        bao: openbao_kv.OpenBao | None,
        store: Callable[[], RedisStore] = connect,
        clock: lease.Clock = lease.wall_ms,
    ) -> None:
        self._bus = bus
        self._bao = bao
        self._store = functools.cache(store)
        self._clock = clock
        self._lost: dict[str, int] = {}
        self._observer = uuid.uuid4().hex

    @property
    def configured(self) -> bool:
        return self._bao is not None

    def reactor(self) -> Reactor:
        return Reactor("master-grants", "swarm.*.execution.exited", self.exited)

    def grant(self, subject: str, data: bytes) -> dict[str, str]:
        """Mint the token of a launching master and return it sealed; a second request ends the first token."""
        bao = self._bao
        if bao is None:
            raise GrantRefused("not configured")
        ask = _asked(subject, data)
        row = self._admitted(ask)
        if self._change(ask.row, lambda found: found or row)[0] is not None:
            self._second(ask)
        meta = {"swarm": ask.swarm, "hive": ask.hive, "execution": ask.execution}
        try:
            token, accessor = openbao_kv.create_token(bao, ROLE, {"display_name": "master-google", "meta": meta})
        except openbao_kv.OpenBaoError as exc:
            self._unminted(ask, exc)
            raise
        self._keep(bao, ask, {**row, "accessor": accessor})
        return ask.seal(token)

    def _admitted(self, ask: Ask) -> Row:
        """The first row of a request the hub may grant; an earlier request of the execution is answered here too."""
        named = f"execution {ask.execution}"
        store = self._store()
        registry = store.execution_registry
        agent = registry.find(ask.swarm, ask.execution)
        if agent is None or agent.hive != ask.hive:
            raise GrantRefused(f"{named} does not run on hive {ask.hive!r}")
        if {agent.lane, naming.lane_of(agent.name)} != {MASTER_LANE}:
            raise GrantRefused(f"{named} is not a master")
        if not _placed(store, ask, agent.name):
            raise GrantRefused(f"{named} does not run on hive {ask.hive!r}")
        if not agent_hives.may_host_master(store.redis, ask.hive, ask.swarm, agent.name):
            raise GrantRefused(f"{named} runs on hive {ask.hive!r}, which is not in masterMembers")
        if agent.generation != ask.generation:
            raise GrantRefused(f"{named} is not generation {ask.generation}")
        if ask.row in self._rows():
            self._second(ask)
        occupant = registry.occupants(ask.swarm).get(agent.seat)
        if agent.state != "launching" or occupant is None or occupant.execution_id != ask.execution:
            raise GrantRefused(f"{named} is not launching")
        where = {
            "swarm": ask.swarm,
            "hive": ask.hive,
            "seat": agent.seat,
            "agent": agent.name,
            "execution": ask.execution,
        }
        return {**where, "generation": ask.generation, "state": MINTING, "accessor": "", "reason": ""}

    def _second(self, ask: Ask) -> None:
        """Refuse a request after the first and journal it. Only the one that ends the grant calls OpenBao, so
        repeated requests hold no serve thread."""
        entry = {"swarm": ask.swarm, "hive": ask.hive, "execution": ask.execution}
        print(json.dumps({"event": "master_grant_second_request", **entry}), file=sys.stderr)
        before, after = self._change(ask.row, lambda row: _refused(row, "second request"))
        if before != after:
            self._try_end(ask.row, "second request")
        raise GrantRefused(f"execution {ask.execution} asked for its token before; its grant is over")

    def _unminted(self, ask: Ask, error: openbao_kv.OpenBaoError) -> None:
        """Free the launch to ask again after a refused mint; one with no clear answer may have made a token, so its
        row stays ended."""
        refused = 400 <= error.status < 500

        def end(row: Row | None) -> Row | None:
            return None if refused and row and row["state"] == MINTING else _refused(row, "mint unanswered")

        self._change(ask.row, end)

    def _keep(self, bao: openbao_kv.OpenBao, ask: Ask, minted: Row) -> None:
        """Record the accessor before the token goes out, and end the token when its grant ended meanwhile."""

        def held(row: Row | None) -> Row:
            if row is not None and row["state"] == MINTING:
                return {**minted, "state": GRANTED}
            return {**minted, "state": ENDING, "reason": row["reason"] if row else "forgotten"}

        try:
            _, after = self._change(ask.row, held)
        except Exception:
            openbao_kv.revoke_accessor(bao, minted["accessor"])
            raise
        if after is not None and after["state"] == ENDING:
            self._try_end(ask.row, after["reason"])
            raise GrantRefused(f"execution {ask.execution} lost its grant while the token was made")
        if after is not None:
            self._observe(ask.row, after, "live")

    def exited(self, event: Envelope) -> None:
        """End the token of an exited execution; a failed revoke is raised, so the exit is delivered again."""
        if event.type == "execution.exited" and self.configured:
            self._end(f"{event.swarm}/{event.key}", "exited")

    def sweep(self, store: RedisStore, guard: Callable[[], bool] = lambda: True) -> None:
        """End the token of every master that left with no exit the hub saw, and try failed revokes again."""
        if not self.configured:
            return
        rows = self._rows()
        self._lost = {name: since for name, since in self._lost.items() if name in rows}
        for name, row in rows.items():
            if not guard():
                return
            if restore_parts.refusal(store, row["swarm"]):
                continue
            left = self._left(store, row)
            reason = left or self._silent(name, row) or (row["reason"] if row["state"] == ENDING else "")
            if not reason:
                self._observe(name, row, "live")
                continue
            if restore_parts.refusal(store, row["swarm"]):
                continue
            if self._try_end(name, reason) and left:
                self._change(name, lambda found: None if found and found["state"] == ENDED else found)

    def _left(self, store: RedisStore, row: Row) -> str:
        """Why the execution of the row is no longer its seat's master, empty while it is."""
        agent: AgentRecord | None = store.execution_registry.find(row["swarm"], row["execution"])
        if agent is None:
            return "dropped"
        if agent.state in TERMINAL_STATES:
            return "ended"
        occupant = store.execution_registry.occupants(row["swarm"]).get(row["seat"])
        return "" if occupant is not None and occupant.execution_id == row["execution"] else "replaced"

    def _silent(self, name: str, row: Row) -> str:
        """Names a hive lost once it stayed so for a whole presence life, since after a bus outage every hive reads as
        lost until its next beat."""
        now = self._clock()
        if not presence.lost(self._bus.for_swarm(row["swarm"]), row["hive"], now):
            self._lost.pop(name, None)
            return ""
        return "hive lost" if now - self._lost.setdefault(name, now) >= presence.TTL_MS else ""

    def _try_end(self, name: str, reason: str) -> bool:
        try:
            self._end(name, reason)
        except (openbao_kv.OpenBaoError, StateConflict) as exc:
            swarm, execution = name.split("/")
            print(
                f"hub: the Google token of {execution} in swarm {swarm} was not revoked, trying again next pass ({exc})",
                file=sys.stderr,
            )
            return False
        return True

    def _end(self, name: str, reason: str) -> None:
        """Revoke the token of a grant and mark its row ended, once; a token that expired by itself is ended too."""
        _, row = self._change(name, lambda found: _refused(found, reason))
        if self._bao is None or row is None or row["state"] != ENDING:
            return
        try:
            openbao_kv.revoke_accessor(self._bao, row["accessor"])
        except openbao_kv.OpenBaoError as exc:
            if EXPIRED not in exc.message:
                raise
        before, after = self._change(name, lambda found: found and {**found, "state": ENDED, "accessor": ""})
        if before != after:
            print(
                json.dumps(
                    {
                        "event": "master_grant_ended",
                        "swarm": row["swarm"],
                        "agent": row.get("agent"),
                        "execution": row["execution"],
                        "generation": row.get("generation"),
                        "reason": row["reason"],
                        "at": datetime.fromtimestamp(self._clock() / 1000, UTC).isoformat(),
                    }
                ),
                file=sys.stderr,
            )
        self._observe(name, row, "live")
        self._observe(name, row, "revoked")

    def _observe(self, name: str, row: Row, phase: str) -> None:
        bao = self._bao
        if bao is None:
            return
        try:
            generation = self._generation(row)
            field = f"{phase}_lookup"
            held = row.get(field)
            if held is not None:
                if not held.get("reported", True) and held["owner"] != self._observer:
                    self._observed(name, row, phase, held, generation, "unknown")
                return
            if not row["accessor"]:
                return
            stamp = {
                "state": "unknown",
                "at": datetime.fromtimestamp(self._clock() / 1000, UTC).isoformat(),
                "release": installed_version(),
                "owner": self._observer,
                "reported": False,
            }
            before, after = self._change(name, lambda found: _lookup_claim(found, field, stamp, generation))
            if before == after:
                return
            _lookup(bao, row["accessor"], lambda state: self._observed(name, row, phase, stamp, generation, state))
        except Exception:
            return

    def _generation(self, row: Row) -> int | None:
        generation = row.get("generation")
        if generation is None:
            agent = self._store().execution_registry.find(row["swarm"], row["execution"])
            return agent.generation if agent else None
        return generation

    def _observed(self, name: str, row: Row, phase: str, stamp: Row, generation: int | None, state: str) -> None:
        field = f"{phase}_lookup"

        def record(found: Row | None) -> Row | None:
            nonlocal state
            if phase == "live" and (found is None or found["state"] != GRANTED):
                state = "unknown"
            if found is None or found.get(field) != stamp:
                return found
            return {**found, field: {**stamp, "state": state, "reported": True}}

        try:
            before, after = self._change(name, record)
            if before == after and after is not None:
                return
        except Exception:
            state = "unknown"
        print(
            json.dumps(
                {
                    "event": "master_token_lookup",
                    "execution": row["execution"],
                    "generation": generation,
                    "at": stamp["at"],
                    "release": stamp["release"],
                    "state": state,
                    "phase": phase,
                }
            ),
            file=sys.stderr,
        )

    def _rows(self) -> dict[str, Row]:
        entry = self._bus.state(BUCKET).get(INDEX)
        return json.loads(entry.value) if entry else {}

    def _change(self, name: str, change: Callable[[Row | None], Row | None]) -> tuple[Row | None, Row | None]:
        """Write what change makes of one row, dropping a row it answers None for, and return the row before and
        after."""
        state = self._bus.state(BUCKET)
        for _ in range(EDITS):
            entry = state.get(INDEX)
            rows: dict[str, Row] = json.loads(entry.value) if entry else {}
            before = rows.pop(name, None)
            after = change(before)
            if after == before:
                return before, after
            value = json.dumps({**rows, name: after} if after is not None else rows).encode()
            try:
                if entry:
                    state.update(INDEX, value, entry.revision)
                else:
                    state.create(INDEX, value)
                return before, after
            except StateConflict:
                continue
        raise StateConflict("master grants remained contended")


def handle(grants: Any, subject: str, data: bytes) -> bytes:
    """Answer one grant request with the sealed token or why there is none."""
    try:
        answer = {"ok": True, "result": grants.grant(subject, data)}
    except Exception as exc:
        answer = {"ok": False, "error": str(exc) or type(exc).__name__}
    return json.dumps(answer).encode()


def serve(bus: Any, grants: Any = None) -> None:
    """Serve every hive's grant subject in one hub queue group, dropping a request its hive no longer waits for."""
    grants = grants or MasterGrants(bus, minter(os.environ))
    bus.serve(f"{GRANTS}.*.*", QUEUE, functools.partial(handle, grants), wait_ms=REQUEST_TIMEOUT_MS)
