"""The CI lab command line: python -m scripts.ci_lab cutover --grader-root PATH, evidence --grade RUN,
shadow report --since REVISION, shadow report --gate GATE [--heads N] [--event merge_group], scheduler
[--interval S] [--passes N] to run the scheduler service, worker to run the worker service,
scheduler|worker --self-test, audit-compare [--run RUN] to cut a push grade's commit again and compare its units,
verdict-buckets to create the bus buckets of the verdict index, or folders to name
each expiry rule of the lab's bucket that expires no folder of the lab."""

import os
import sys
from collections.abc import Mapping, Sequence

from scripts.ci_lab import contract, delivery, evidence, shadow, shadow_report

SERVICES = {contract.SCHEDULER.name: contract.SCHEDULER, contract.WORKER.name: contract.WORKER}
SELF_TEST = "--self-test"
NEED_STORE = frozenset({contract.SCHEDULER.name, "audit", "audit-compare"})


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
    if argv and argv[0] == "audit-compare":
        from scripts.ci_lab import audit_compare

        return audit_compare.main(argv[1:], environ)
    if argv and argv[0] == "grade":
        from scripts.ci_lab import plant_grade

        return plant_grade.main(argv[1:], environ)
    if argv and argv[0] == "evidence":
        return evidence.main(argv[1:])
    if argv and argv[0] == "verdict-buckets":
        from scripts.ci_lab import verdict_bus

        return verdict_bus.main(argv[1:], environ)
    if argv and argv[0] == "folders":
        from scripts.ci_lab import folders

        return folders.main(argv[1:], environ)
    if argv and argv[0] == "shadow" and shadow_report.claims(argv[1:]):
        return shadow_report.main(argv[2:], environ)
    if argv and argv[0] == "shadow":
        return shadow.main(argv[1:], environ)
    return delivery.main(argv, environ)


if __name__ == "__main__":
    if {*sys.argv[1:2]} & NEED_STORE and SELF_TEST not in sys.argv and contract.store_missing(os.environ):
        raise SystemExit(1)
    raise SystemExit(main(sys.argv[1:], os.environ))
