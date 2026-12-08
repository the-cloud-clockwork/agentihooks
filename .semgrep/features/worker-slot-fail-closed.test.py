def slot_gate(harness: str, environ: object) -> object:
    try:
        return load_inventory(harness, environ)
    except OSError:
        # ruleid: feature-worker-slot-gate-fail-closed
        return SlotGate(harness, frozenset())


def slot_gate(harness: str, environ: object) -> object:
    try:
        return load_inventory(harness, environ)
    except OSError:
        # ok: feature-worker-slot-gate-fail-closed
        return SlotGate(harness, frozenset(), unavailable=True)


def _forced_credential(credential: object, environ: object) -> object:
    # ruleid: feature-worker-slot-gate-fail-closed
    if any(closes(result) for result in results):
        raise RoutingError(gate.reason, results)
    return credential


def _forced_credential(credential: object, environ: object) -> object:
    # ok: feature-worker-slot-gate-fail-closed
    if not results or any(closes(result) for result in results):
        raise RoutingError(gate.reason, results)
    return credential
