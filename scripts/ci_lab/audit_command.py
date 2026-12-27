from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
import uuid
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from scripts.ci_lab import audit, contract, lab_records, scheduler, verdict_bus
from scripts.ci_lab.audit_runtime import Execution, Lab
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.measured_times import CutTimes, copied
from scripts.ci_lab.objects import Objects
from scripts.ci_lab.queue import Queue
from scripts.ci_lab.units import Priority, Unit
from scripts.ci_lab.worker_image import WorkerImage
from scripts.ci_lab.worktrees import START_FETCH_TIMEOUT_S
from scripts.github_app import GitHubAppAuth
from scripts.swarm.ledger_client import LedgerClient


@dataclass(frozen=True)
class Options:
    head: str
    run: str
    repo: str
    ledger: str
    url: str
    timeout: float


@dataclass(frozen=True)
class Runtime:
    ports: audit.Ports
    lab: Lab


def _times(objects: Objects, path: str) -> CutTimes:
    """Return the test times a grade names as the ones it was cut with; without them nothing can say whether it holds
    its complete suite."""
    if not path:
        raise ValueError("audit source is not auditable: it names no test times it was cut with")
    if not objects.exists(path):
        raise ValueError(f"audit source is not auditable: its test times {path} are gone")
    try:
        return copied(objects, path)
    except (EOFError, OSError, ValueError, zlib.error) as error:
        raise ValueError(f"audit source is not auditable: its test times {path} cannot be read") from error


def build(options: Options, environ: Mapping[str, str]) -> Runtime:
    client = lab_records.opened(environ)
    objects = scheduler.storage(environ)
    raw = scheduler.stored_grade(client, scheduler.GRADES + options.run)
    if raw is None:
        raise ValueError("audit source grade is missing")
    source = scheduler.parse_grade(raw)
    if source.repo != options.repo or source.head != options.head:
        raise ValueError("audit source repository or head differs")
    times = _times(objects, source.times)
    store = verdict_bus.opened(environ, client, objects)

    def auth(repo: str) -> GitHubAppAuth:
        return GitHubAppAuth(
            f"github.com/{scheduler.repository_slug(repo.removeprefix('github.com/'))}",
            permissions={"contents": "read"},
        )

    toolchain = Toolchain(sys.version.split()[0], {}, "", "", WorkerImage(environ)(), {})
    expander = scheduler.MirrorExpander(
        Path(environ[contract.GIT_MIRROR]),
        Path(environ[scheduler.MIRROR_STORE]),
        toolchain,
        scheduler.StoredManifests(objects),
        store.get,
        auth=auth,
    )
    expander.measured = lambda slug: times
    expander.mirror(source.repo).fetch(source.head, timeout=START_FETCH_TIMEOUT_S)
    request = GradeRequest(source.repo, source.head, source.base, Priority.PROMOTION, "ci-lab-audit", True)
    plan = expander.expand(request)
    tests = {(unit.kind, unit.key): unit for group in plan.gates.values() for unit in group if unit.kind == "test"}
    if not tests:
        raise ValueError("audit full test suite expansion is empty")
    expected = [
        Unit(slot.kind, slot.key, tuple(slot.members), manifest_digest=slot.manifest_digest)
        for slot in source.units.values()
        if slot.kind != "test"
    ]
    expected.extend(tests.values())
    deadline = time.monotonic() + options.timeout

    def wait() -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("audit execution did not complete before its timeout")
        time.sleep(min(2.0, remaining))

    run = "grade-v1-" + hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    lab = Lab(source, tuple(expected), Execution(Queue(client), store, objects, wait, run))
    return Runtime(audit.Ports(store, lab, LedgerClient(service=True), options.ledger), lab)


def run(options: Options, runtime: Runtime) -> int:
    conclusion = "success"
    ports = replace(runtime.ports, baseline=runtime.lab.snapshot())
    try:
        audit.promotion_audit(ports, options.head)
    except audit.CILabVerdictMismatch:
        conclusion = "failure"
    path = runtime.lab.publish(conclusion)
    print(
        json.dumps(
            {
                "run": runtime.lab.execution.run,
                "source_run": options.run,
                "head": options.head,
                "conclusion": conclusion,
                "report": path,
                "url": f"{options.url.rstrip('/')}/grades/{options.head}",
            }
        )
    )
    return 0 if conclusion == "success" else 1


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.ci_lab audit")
    parser.add_argument("--head", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--url")
    parser.add_argument("--timeout", type=float, default=3600.0)
    args = parser.parse_args(argv)
    url = str(environ.get("CI_LAB_URL") if args.url is None else args.url)
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        parser.error("--url or CI_LAB_URL must name the lab without credentials")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive")
    options = Options(args.head, args.run, args.repo, args.ledger, url, args.timeout)
    try:
        return run(options, build(options, environ))
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    except KeyError as error:
        print(f"audit configuration is missing {error.args[0]}", file=sys.stderr)
        return 2
