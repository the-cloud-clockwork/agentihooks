"""Live check that a new ledger snapshots table is born with its time index, asked of the installed metrics code."""


def born() -> bool:
    """Whether the snapshots table and no ordinary table declares the index, and the writer never asks to add it."""
    from scripts.swarm import metrics_ledger

    declared = "INDEX by_time ts TYPE minmax"
    snapshots, events = metrics_ledger.SNAPSHOTS, metrics_ledger.EVENTS
    return declared in snapshots.ddl() and "INDEX" not in snapshots.widen() + events.ddl()
