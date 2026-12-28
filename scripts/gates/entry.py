"""The gate entry point a condition shim runs: python -m scripts.gates NAME [NAME ...], the hook payload on stdin.

Several names are judged in order on the one payload and the first gate that does not let the call through ends it; a
name BEFORE lists is preceded by its gates, so the build gate's callers judge the recon gate first.

Exit 2 with the reason on stderr denies the call; exit 0 lets it through; an unknown gate exits 1, which the
condition engine logs and skips. A RETIRED name, still passed by an old bundle's condition shim, exits 0. A gate in
observe mode, an operator lift and a gate that raises let the call through and write the gate log row instead.
"""

import json
import os
import sys
from collections import ChainMap
from collections.abc import Callable, Iterator, Mapping, MutableMapping
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from scripts.gates import lift, log, modes
from scripts.gates.base import Call, Decision, Gate, Who
from scripts.gates.verdicts import Verdicts

LIFTED = "lifted by the operator: "
FAILED_OPEN = Decision()


class GateRegistry(MutableMapping[str, Gate]):
    def __init__(self, declarations: dict[str, Callable[[], Gate]]) -> None:
        self._entries: dict[str, Gate | tuple[Callable[[], Gate]]] = {
            key: (factory,) for key, factory in declarations.items()
        }

    def __getitem__(self, key: str) -> Gate:
        value = self._entries[key]
        if isinstance(value, tuple):
            gate = value[0]()
            self._entries[key] = gate
            return gate
        return value

    def __setitem__(self, key: str, value: Gate) -> None:
        self._entries[key] = value

    def __delitem__(self, key: str) -> None:
        del self._entries[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, key: object) -> bool:
        return key in self._entries


GATES = GateRegistry(
    {
        "first-read": lambda: import_module("scripts.gates.first_read").FirstRead(),
        "identity": lambda: import_module("scripts.gates.identity").PinnedIdentity(),
        "watch": lambda: import_module("scripts.gates.watch").WatchBudget(),
        "subagents": lambda: import_module("scripts.gates.subagents").from_environ(os.environ),
        "reruns": lambda: import_module("scripts.gates.reruns").RerunBudget(),
        "intent": lambda: import_module("scripts.gates.intent").IntentGate(),
        "recon": lambda: import_module("scripts.gates.recon").ReconGate(),
        "build": lambda: import_module("scripts.gates.build").BuildGate(),
        "build-landing": lambda: import_module("scripts.gates.build_landing").BuildLandingGate(),
        "claim-stop": lambda: import_module("scripts.gates.claim_stop").ClaimStop(),
        "expert-stop": lambda: import_module("scripts.gates.expert_stop").ExpertStop(),
        "push-stop": lambda: import_module("scripts.gates.push_stop").PushStop(),
        "quiet": lambda: import_module("scripts.gates.quiet").QuietClaim(),
        "one-push": lambda: import_module("scripts.gates.one_push").OnePush(),
    }
)
HOST_GATES = GateRegistry(
    {
        "placement": lambda: import_module("scripts.gates.placement").PlacementGate(),
        "prompts": lambda: import_module("scripts.gates.prompts").PromptGuard(),
        "front-lease": lambda: import_module("scripts.gates.front_lease").GATE,
    }
)
BEFORE = {"build": ("recon",)}
RETIRED = frozenset({"node-caps", "terminations", "sign-ins"})


class Stdin(Protocol):
    def read(self) -> str: ...


class ModeGate(Protocol):
    """A gate whose decision also takes the mode of its swarm."""

    def decide(self, call: Call, who: Who, state: Verdicts, mode: str) -> Decision: ...


def main(
    argv: list[str] | None = None,
    stdin: Stdin | None = None,
    environ: MutableMapping[str, str] | None = None,
    home: Path | str | None = None,
) -> int:
    """Judge the payload by each named gate, after the gates BEFORE lists for it, in order; the first that does not let
    it through gives the exit code."""
    argv = sys.argv[1:] if argv is None else argv
    kept = [name for name in argv if name not in RETIRED]
    if argv and not kept:
        return 0
    environ = os.environ if environ is None else environ
    named = ChainMap(HOST_GATES, GATES)
    names = [first for name in kept for first in (*BEFORE.get(name, ()), name)]
    if not names or not all(name in named for name in names):
        print(f"agentihooks gate: name one gate of: {', '.join(sorted(named))}", file=sys.stderr)
        return 1
    payload = json.loads((stdin or sys.stdin).read() or "{}")
    call = Call.from_payload(payload)
    gates = [gate for name in names if (gate := _resolve(named, name, call, environ, home)) is not None]
    return next((code for gate in gates if (code := evaluate(gate, call, environ, home))), 0)


def _resolve(
    named: Mapping[str, Gate], name: str, call: Call, environ: Mapping[str, str] | None, home: Path | str | None
) -> Gate | None:
    """The named gate, or None once a gate whose implementation cannot be imported is reported and let through."""
    try:
        return named[name]
    except ImportError as exc:
        from scripts.gates import import_failure

        failure = import_failure.Failure(name, f"{type(exc).__name__}: {exc}", sys.executable, call.tool)
        import_failure.report(failure, environ, home)
        return None


def evaluate(gate: Any, call: Call, environ: Mapping[str, str] | None = None, home: Path | str | None = None) -> int:
    reason = refused(gate, call, os.environ if environ is None else environ, home)
    if reason is None:
        return 0
    print(reason, file=sys.stderr)
    return 2


def refused(gate: Any, call: Call, environ: Mapping[str, str], home: Path | str | None = None) -> str | None:
    """Why the gate denies the call, or None when it passes, is lifted or is only logged."""
    if not gate.matches(call):
        return None
    who = Who.from_env(environ)
    mode = modes.mode(gate, environ, modes.swarm_gates(who.swarm, environ))
    if mode == "off":
        return None
    decision = _decide(gate, call, who, home, mode)
    if decision.allowed:
        return None
    if lift.lifted(who.swarm, call.session, gate.name, home) or lift.held(
        who.swarm, who.name, who.task, gate.name, home, command=call.command
    ):
        _record(who, log.Row.of(gate.name, "observe", who, call.tool, LIFTED + decision.reason), home)
        return None
    if mode == "observe":
        _record(who, log.Row.of(gate.name, "observe", who, call.tool, decision.reason), home)
        return None
    _record(who, log.Row.of(gate.name, "deny", who, call.tool, decision.reason), home)
    return decision.reason


def _decide(gate: Gate, call: Call, who: Who, home: Path | str | None, mode: str = "enforce") -> Decision:
    try:
        state = Verdicts(who.swarm, gate.name, home)
        if "scripts.gates.intent" in sys.modules:
            from scripts.gates.intent import IntentGate

            if isinstance(gate, IntentGate):
                return _decide_in_mode(gate, call, who, state, mode)
        return gate.decide(call, who, state)
    except Exception as exc:
        _record(who, log.Row.of(gate.name, "fail-open", who, call.tool, f"{type(exc).__name__}: {exc}"), home)
        return FAILED_OPEN


def _decide_in_mode(gate: ModeGate, call: Call, who: Who, state: Verdicts, mode: str) -> Decision:
    """Ask the intent gate, the one gate whose decision takes the mode of its swarm."""
    return gate.decide(call, who, state, mode)


def _record(who, row, home):
    if who.swarm:
        log.append(who.swarm, row, home)
