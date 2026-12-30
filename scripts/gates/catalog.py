"""Every swarm gate by name with its default mode: the keys swarm set takes and the controls the ledger page shows."""

from scripts.gates import modes
from scripts.gates.enforcement import ENFORCEMENTS
from scripts.gates.entry import GATES


def defaults() -> dict[str, str]:
    from scripts.swarm.long_wait import GATE as LONG_WAIT
    from scripts.swarm.trace_plan import GATE as TRACE_PLAN

    gates = {**GATES, TRACE_PLAN.name: TRACE_PLAN, **ENFORCEMENTS, LONG_WAIT.name: LONG_WAIT}
    return {name: gate.default_mode for name, gate in gates.items()}


def current(gates):
    return {
        name: gates.get(name) if gates.get(name) in modes.supported(name) else default
        for name, default in defaults().items()
    }
