"""The outcomes a lab unit ends with, named once for the worker, the leases, the retry policy and the scheduler.

A worker completes a lease with one of COMPLETED; the queue sets lost on an expired lease and the scheduler sets
dropped on a job a newer head removed, so neither is ever a completion. UNGRADED names the outcomes that end a unit
without a verdict: the store keeps none for them, a gate never fails on them and the queue starts such a job again.
MISSING_MANIFEST fails a test or mutant unit whose stored manifest was gone at lease; UNSTORED names the outcomes
the store keeps no verdict for and the queue starts again, UNGRADED and it. UNSERVED ends a unit whose commit the
remote no longer serves: it fails its gate closed and the store keeps no verdict for it; the scheduler retires it
only when no ref GitHub serves reaches its head, and the queue never restarts a retired one. UNBUILT ends every open
unit of a head whose environment the lab's package cache cannot build; the leases set it on the unit whose worker
named the missing packages and the scheduler on the rest, so no worker completes with it, and no policy retries it.
RETRIED is no outcome: it is how a completed check words a unit that failed, then passed on identical inputs.
"""

from collections.abc import Sequence

__all__ = [
    "CANNOT_RUN",
    "COMPLETED",
    "CRASH",
    "CRASH_CHARS",
    "DROPPED",
    "FAILED",
    "GATE_FAILED",
    "KEYS_NAMED",
    "LOSSES",
    "LOST",
    "MISSING_MANIFEST",
    "PASSED",
    "RETRIED",
    "SURVIVED",
    "UNBUILT",
    "UNGRADED",
    "UNSERVED",
    "UNSTORED",
    "key_list",
    "lost_units",
    "missing_manifests",
    "unmerged",
]

PASSED = "passed"
RETRIED = "passed only on its retry"
FAILED = "failed"
GATE_FAILED = "gate_failed"
SURVIVED = "survived"
CRASH = "crash"
CANNOT_RUN = "cannot_run"
LOST = "lost"
DROPPED = "dropped"
MISSING_MANIFEST = "missing_manifest"
UNSERVED = "unserved"
UNBUILT = "unbuilt"
LOSSES = frozenset({LOST, CRASH})
COMPLETED = frozenset({PASSED, FAILED, GATE_FAILED, SURVIVED, CRASH, CANNOT_RUN, MISSING_MANIFEST, UNSERVED})
UNGRADED = frozenset({*LOSSES, CANNOT_RUN, DROPPED, UNBUILT})
UNSTORED = frozenset({*UNGRADED, MISSING_MANIFEST, UNSERVED})
KEYS_NAMED = 50
CRASH_CHARS = 2_000


def key_list(keys: Sequence[str]) -> str:
    """Return the first KEYS_NAMED unit keys and how many more there are, so a check summary that names a grade's units
    stays under GitHub's limit however many units it has."""
    rest = len(keys) - KEYS_NAMED
    return ", ".join(keys[:KEYS_NAMED]) + (f" and {rest} more" if rest > 0 else "")


def lost_units(keys: Sequence[str]) -> str:
    """Return the line the summary of a check that concludes neutral adds for its units that ended without a
    verdict: how many, their keys and the command that grades them again."""
    return (
        f"\n{len(keys)} units ended without a verdict, lost by the lab: {key_list(keys)}. "
        "Run agentihooks ci lab rerequest on this check run url to grade them again."
    )


def missing_manifests(keys: Sequence[str]) -> str:
    """Return the line a check's summary adds for its units that ended missing their stored manifest, empty
    when none did."""
    if not keys:
        return ""
    return (
        f"\n{len(keys)} units failed because their stored manifest expired before their lease: "
        f"{key_list(keys)}. A rerun of this check does not grade them again; a requeue or a new push regrades them."
    )


def unmerged(head: str, tries: int) -> str:
    """Return the line the summary of a fallback grade's required check adds: that the lab got no test merge of the
    head from GitHub within the bound of tries and graded the head itself against its event base."""
    return (
        f"\nThe lab got no test merge of {head} from GitHub within {tries} tries, so it graded "
        "the head itself against its event base."
    )
