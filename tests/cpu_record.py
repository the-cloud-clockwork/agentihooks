"""Record each test's CPU seconds into the JSON file `--cpu-path` names, so queue shards can balance on CPU work.

Loaded with `-p tests.cpu_record`. A test's CPU seconds are its worker process's own plus those of the child processes
it waited for, from the start of its setup to the end of its teardown, summed over its reruns. The worker attaches them
to the teardown report, which xdist carries to the controller that writes the file.
"""

import json
import resource
import time
from collections.abc import Generator
from pathlib import Path

import pytest

PROPERTY = "cpu_seconds"
LIMIT = "time_limit_seconds"
START = pytest.StashKey[float]()


def cpu_seconds() -> float:
    """Return the CPU seconds this process and the children it waited for have used."""
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + children.ru_utime + children.ru_stime


def time_limit(item: pytest.Item) -> float | None:
    """Return the seconds pytest-timeout gives this test, by its own mark or by the option of the run."""
    limit = item.config.getoption("timeout", None)
    if mark := item.get_closest_marker("timeout"):
        limit = mark.kwargs.get("timeout", next(iter(mark.args), limit))
    return None if limit is None else float(limit)


class CpuRecord:
    """Measure each test in the process that runs it and total what the teardown reports carry."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.totals: dict[str, float] = {}
        self.durations: dict[str, float] = {}

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        item.stash[START] = cpu_seconds()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo[None]
    ) -> Generator[None, pytest.TestReport, pytest.TestReport]:
        report = yield
        if call.when == "teardown" and START in item.stash:
            report.user_properties.append((LIMIT, time_limit(item)))
            report.user_properties.append((PROPERTY, cpu_seconds() - item.stash[START]))
        return report

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        from scripts.ci_leg_evidence import append_completed

        self.durations[report.nodeid] = self.durations.get(report.nodeid, 0.0) + report.duration
        for name, value in report.user_properties:
            if name == PROPERTY and isinstance(value, (int, float)):
                self.totals[report.nodeid] = self.totals.get(report.nodeid, 0.0) + value
                seconds = self.durations.pop(report.nodeid)
                if self.path is not None:
                    limits = [value for name, value in report.user_properties if name == LIMIT]
                    limit = next((value for value in limits if isinstance(value, float)), None)
                    append_completed(self.path.with_suffix(".jsonl"), report.nodeid, seconds, value, limit)

    def pytest_sessionfinish(self) -> None:
        if self.path is not None:
            spent = {node: round(seconds, 6) for node, seconds in sorted(self.totals.items())}
            self.path.write_text(json.dumps(spent, indent=4) + "\n")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--cpu-path", metavar="PATH", help="write each test's CPU seconds to this JSON file")


def pytest_configure(config: pytest.Config) -> None:
    path = config.getoption("cpu_path")
    writer = None if hasattr(config, "workerinput") or not isinstance(path, str) else Path(path).absolute()
    config.pluginmanager.register(CpuRecord(writer), "cpu-record")
