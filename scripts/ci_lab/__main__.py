"""The CI lab command line: python -m scripts.ci_lab cutover --grader-root PATH, evidence --grade RUN,
shadow report --since REVISION, shadow report --gate GATE [--heads N] [--event merge_group], scheduler
[--interval S] [--passes N] to run the scheduler service, worker to run the worker service,
scheduler|worker --self-test, compact to move the test batch manifests older lab Redis records carry to the object
store, verdict-expiry [--apply | --clear] to count, expire or keep the verdicts stored before their kinds expired,
verdict-buckets to create the bus buckets of the verdict index, or warm-heads UV_CACHE to load the packages refused
heads asked the node cache for."""

import os
import sys
from collections.abc import Mapping, Sequence

from scripts.ci_lab import contract, delivery, evidence, shadow, shadow_report

SERVICES = {contract.SCHEDULER.name: contract.SCHEDULER, contract.WORKER.name: contract.WORKER}
SELF_TEST = "--self-test"
NEED_STORE = frozenset({contract.SCHEDULER.name, "audit", "compact"})


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Dispatch a CI lab command and return its exit code."""
    if argv[:1] == [contract.SCHEDULER.name] and SELF_TEST not in argv:
        from scripts.ci_lab import scheduler

        return scheduler.main(argv[1:], environ)
    if argv[:1] == [contract.WORKER.name] and SELF_TEST not in argv:
        from scripts.ci_lab import executors

        return executors.main(argv[1:], environ)
    if argv and argv[0] in SERVICES:
        return contract.run(SERVICES[argv[0]], argv[1:], environ)
    if argv and argv[0] == "audit":
        from scripts.ci_lab import audit_command

        return audit_command.main(argv[1:], environ)
    if argv and argv[0] == "grade":
        from scripts.ci_lab import plant_grade

        return plant_grade.main(argv[1:], environ)
    if argv and argv[0] == "evidence":
        return evidence.main(argv[1:])
    if argv and argv[0] == "compact":
        from scripts.ci_lab import compact

        return compact.main(argv[1:], environ)
    if argv and argv[0] == "verdict-expiry":
        from scripts.ci_lab import verdict_expiry

        return verdict_expiry.main(argv[1:], environ)
    if argv and argv[0] == "verdict-buckets":
        from scripts.ci_lab import verdict_bus

        return verdict_bus.main(argv[1:], environ)
    if argv and argv[0] == "warm-heads":
        from scripts.ci_lab import head_cache

        return head_cache.main(argv[1:], environ)
    if argv and argv[0] == "shadow" and shadow_report.claims(argv[1:]):
        return shadow_report.main(argv[2:], environ)
    if argv and argv[0] == "shadow":
        return shadow.main(argv[1:], environ)
    return delivery.main(argv, environ)


if __name__ == "__main__":
    if {*sys.argv[1:2]} & NEED_STORE and SELF_TEST not in sys.argv and contract.store_missing(os.environ):
        raise SystemExit(1)
    raise SystemExit(main(sys.argv[1:], os.environ))
