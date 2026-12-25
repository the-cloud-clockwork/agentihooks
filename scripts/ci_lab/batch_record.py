"""The record a lab test batch keeps of its own run: whether a worker finished collecting, and the collected tests that
never ended.

The test executor copies this pytest plugin into the site folder of a batch, since the graded tree may not hold it, so
it imports only the standard library and pytest.
"""

import json
from collections.abc import Iterable
from pathlib import Path

import pytest

__all__ = ["OPTION", "Record", "pytest_addoption", "pytest_configure"]

OPTION = "--batch-record"


class Record:
    """Written by the run's controller as its session finishes, so a run that ends earlier leaves none."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.collections = 0
        self.collected: dict[str, None] = {}
        self.ended: set[str] = set()

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, ids: Iterable[str]) -> None:
        self.collections += 1
        self.collected.update(dict.fromkeys(ids))

    def pytest_runtest_logfinish(self, nodeid: str) -> None:
        self.ended.add(nodeid)

    def pytest_sessionfinish(self) -> None:
        unfinished = [test for test in self.collected if test not in self.ended]
        self.path.write_text(json.dumps({"collected": self.collections > 0, "unfinished": unfinished}))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(OPTION, help="file the controller writes the record of a lab test batch to")


def pytest_configure(config: pytest.Config) -> None:
    path = config.getoption(OPTION)
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Record(Path(path)), "lab-batch-record")
