"""Writes one JSON line per test that needed a retry to the file named by CI_FLAKES.

pytest-rerunfailures wraps every attempt in its own logstart and logfinish, so a test is final
at the first logfinish whose attempt logged no rerun report. A worker crash ends its attempt
without a logfinish, and a scope scheduler requeues the crashed test after every crash until its
crash count exceeds its reruns, so a crashed test is written once at session end with every
attempt it took.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from xdist.dsession import get_default_max_worker_restart
from xdist.scheduler import LoadGroupScheduling, LoadScopeScheduling

WORKER_FILES = pytest.StashKey[dict[str, list[str]]]()


class RefillingLoadGroupScheduling(LoadGroupScheduling):
    # A worker runs a test only once it holds the next one or is shut down, and a replacement
    # worker after a crash gets a single work unit, so keep every worker at two queued tests.
    # Workers read pytest-rerunfailures' crash count from a controller thread, so a crashed test
    # stays held until FlakeLedger.pytest_handlecrashitem runs after that count is recorded.
    # A sharded run's workers collect only their owned files, so a worker gets only units it collected.
    holding = False

    def _owned(self):
        return bool(getattr(self.config, "stash", {}).get(WORKER_FILES, None))

    def _collected(self, node):
        cache = self.__dict__.setdefault("_collected_sets", {})
        if node not in cache:
            cache[node] = frozenset(self.registered_collections[node])
        return cache[node]

    def add_node_collection(self, node, collection):
        if not self._owned():
            return super().add_node_collection(node, collection)
        self.registered_collections[node] = list(collection)

    def schedule(self) -> None:
        from tests.shards import slowest_first

        if self.collection is not None or not self._owned():
            return super().schedule()
        durations = json.loads((self.config.rootpath / ".test_durations").read_text())
        union = dict.fromkeys(nodeid for collection in self.registered_collections.values() for nodeid in collection)
        self.collection = slowest_first(list(union), durations, 0.1)
        units = {}
        for nodeid in self.collection:
            units.setdefault(self._split_scope(nodeid), {})[nodeid] = False
        order = sorted(units, key=lambda scope: -len(units[scope])) if self.config.option.loadscopereorder else units
        self.workqueue.update((scope, units[scope]) for scope in order)
        self.config.pluginmanager.getplugin("dsession")._session.testscollected = len(self.collection)
        for node in self.nodes:
            self._reschedule(node)

    def remove_node(self, node):
        self.holding = True
        try:
            return super().remove_node(node)
        finally:
            self.holding = False

    def release(self):
        for node in self.nodes:
            self._reschedule(node)

    def _assign_work_unit(self, node):
        collected = self._collected(node)
        scope = next((scope for scope, unit in self.workqueue.items() if collected.issuperset(unit)), None)
        if scope is None:
            node.shutdown()
            return
        self.workqueue.move_to_end(scope, last=False)
        super()._assign_work_unit(node)

    def _reschedule(self, node):
        # A replacement worker still collecting gets its work from schedule() once it has collected.
        if self.holding or node not in self.registered_collections:
            return
        super()._reschedule(node)
        while self.workqueue and not node.shutting_down and self._pending_of(self.assigned_work[node]) < 2:
            self._assign_work_unit(node)


def pytest_xdist_make_scheduler(config, log):
    # xdist's own load group scheduler requeues every unit a crashed worker completed and hands its
    # replacement an empty one, so a run whose last test crashes its worker never ends.
    if config.getvalue("dist") == "loadgroup":
        return RefillingLoadGroupScheduling(config, log)
    return None


def _error(report):
    crash = getattr(report.longrepr, "reprcrash", None)
    if crash:
        text = crash.message
    elif isinstance(report.longrepr, str):
        text = report.longrepr
    else:
        text = report.longreprtext
    return (text.strip().splitlines() or [""])[0][:300]


class FlakeLedger:
    def __init__(self, path: Path):
        self.path = path
        self.attempts = {}
        self.errors = {}
        self.tracebacks = {}
        self.reports = []
        self.retrying = set()
        self.failed = set()
        self.crashes = {}
        self.timeouts: dict[str, int] = {}
        self.crashing = set()
        self.crash_failed = {}
        self.workers_down = 0

    def pytest_testnodedown(self, node, error):
        self.workers_down += bool(error)

    @pytest.hookimpl(trylast=True)
    def pytest_handlecrashitem(self, crashitem: str, report: Any, sched: Any) -> None:
        # A scope scheduler puts the crashed test back in its queue but refuses
        # pytest-rerunfailures' mark_test_pending, so the report stays failed.
        # Past xdist's restart limit the shard stops, so the crash must stay failed.
        self.crashes[crashitem] = self.crashes.get(crashitem, 0) + 1
        self.crashing.add(crashitem)
        if str(getattr(report, "longrepr", "")).startswith("Timeout: "):
            self.timeouts[crashitem] = self.timeouts.get(crashitem, 0) + 1
        restarts = get_default_max_worker_restart(sched.config)
        retry = self.crashes[crashitem] == 1 and sched.config.failures_db.get_test_reruns(crashitem)
        stopping = restarts is not None and self.workers_down > restarts
        if report.failed and retry and not stopping and isinstance(sched, LoadScopeScheduling):
            report.outcome = "rerun"
        if isinstance(sched, RefillingLoadGroupScheduling):
            sched.release()

    def pytest_runtest_logreport(self, report):
        if report.outcome == "rerun":
            self.retrying.add(report.nodeid)
        elif report.failed:
            self.failed.add(report.nodeid)
        else:
            return
        self.errors.setdefault(report.nodeid, []).append(_error(report))
        self.tracebacks.setdefault(report.nodeid, []).append(report.longreprtext)
        if report.nodeid in self.crashing:
            self.crashing.discard(report.nodeid)
            self.pytest_runtest_logfinish(report.nodeid)

    def pytest_runtest_logfinish(self, nodeid):
        self.attempts[nodeid] = self.attempts.get(nodeid, 0) + 1
        if nodeid in self.retrying:
            self.retrying.discard(nodeid)
            self.failed.discard(nodeid)
            return
        failed = nodeid in self.failed
        self.failed.discard(nodeid)
        if nodeid in self.crashes:
            self.crash_failed[nodeid] = failed or self.crash_failed.get(nodeid, False)
            return
        attempts = self.attempts.pop(nodeid)
        errors = self.errors.pop(nodeid, [])
        if attempts > 1 or failed:
            self._write(nodeid, attempts, failed, errors)

    def pytest_sessionfinish(self):
        for nodeid, crashes in self.crashes.items():
            failed = self.crash_failed.get(nodeid, True)
            timeouts = self.timeouts.get(nodeid, 0)
            ends = {"crashes": crashes - timeouts, "timeouts": timeouts}
            counts = {name: count for name, count in ends.items() if count}
            self._write(nodeid, self.attempts[nodeid], failed, self.errors[nodeid], **counts)

    def pytest_terminal_summary(self, terminalreporter):
        for report in self.reports:
            terminalreporter.write_sep("=", f"Retry failure reports: {report['test']}")
            for traceback in report["tracebacks"]:
                terminalreporter.write_line(traceback)

    def _write(self, nodeid, attempts, failed, errors, **extra):
        record = {
            "test": nodeid,
            "run": os.environ.get("GITHUB_RUN_ID"),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "attempts": attempts,
            "outcome": "failed" if failed else "flaky",
            "errors": errors,
            "tracebacks": self.tracebacks.pop(nodeid, []),
            **extra,
        }
        if not failed:
            self.reports.append(record)
        with self.path.open("a") as ledger:
            ledger.write(json.dumps(record) + "\n")


def pytest_configure(config):
    path = os.environ.get("CI_FLAKES")
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(FlakeLedger(Path(path)), "flake-ledger")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    path = os.environ.get("CI_CHANGED_TESTS")
    if not path:
        return
    changed = set(json.loads(Path(path).read_text()))
    for item in items:
        if item.nodeid.split("[", 1)[0].split("@", 1)[0] in changed:
            item.add_marker(pytest.mark.flaky(reruns=0), append=False)
