"""The outcomes a lab unit ends with, named once for the worker, the leases, the retry policy and the scheduler.

A worker completes a lease with one of COMPLETED; the queue sets lost on an expired lease and the scheduler sets
dropped on a job a newer head removed, so neither is ever a completion. UNGRADED names the outcomes that end a unit
without a verdict: the store keeps none for them, a gate never fails on them and the queue starts such a job again.
MISSING_MANIFEST fails a test unit whose stored dependency manifest was gone at lease; UNSTORED names the outcomes
the store keeps no verdict for and the queue starts again, UNGRADED and it. UNSERVED ends a unit whose commit the
remote no longer serves: it fails its gate closed and the store keeps no verdict for it; the scheduler retires it
only when no ref GitHub serves reaches its head, and the queue never restarts a retired one.
"""

from collections.abc import Sequence

__all__ = [
    "CANNOT_RUN",
    "COMPLETED",
    "CRASH",
    "DROPPED",
    "FAILED",
    "GATE_FAILED",
    "LOSSES",
    "LOST",
    "MISSING_MANIFEST",
    "PASSED",
    "SURVIVED",
    "UNGRADED",
    "UNSERVED",
    "UNSTORED",
    "missing_manifests",
]

PASSED = "passed"
FAILED = "failed"
GATE_FAILED = "gate_failed"
SURVIVED = "survived"
CRASH = "crash"
CANNOT_RUN = "cannot_run"
LOST = "lost"
DROPPED = "dropped"
MISSING_MANIFEST = "missing_manifest"
UNSERVED = "unserved"
LOSSES = frozenset({LOST, CRASH})
COMPLETED = frozenset({PASSED, FAILED, GATE_FAILED, SURVIVED, CRASH, CANNOT_RUN, MISSING_MANIFEST, UNSERVED})
UNGRADED = frozenset({*LOSSES, CANNOT_RUN, DROPPED})
UNSTORED = frozenset({*UNGRADED, MISSING_MANIFEST, UNSERVED})


def missing_manifests(keys: Sequence[str]) -> str:
    """Return the line a check's summary adds for its units that ended missing their stored dependency manifest, empty
    when none did."""
    if not keys:
        return ""
    return (
        f"\n{len(keys)} units failed because their stored dependency manifest expired before their lease: "
        f"{', '.join(keys)}. A rerun of this check does not grade them again; a requeue or a new push regrades them."
    )
