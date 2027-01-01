"""The record a lab test batch keeps of its own run: whether a worker finished collecting, and the collected tests that
never ended.

The test executor copies this pytest plugin into the site folder of a batch, since the graded tree may not hold it, so
it imports only the standard library and pytest.
"""

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from types import ModuleType

import pytest

__all__ = ["OPTION", "Record", "pytest_addoption", "pytest_configure"]

import hashlib

SHARD_OPTION = "--ci-lab-test-shard"
SHARD_TAG = "@ci-lab-shard-"

OPTION = "--batch-record"


class Record:
    """Written by the run's controller as its session finishes, so a run that ends earlier leaves none."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.reported = False
        self.collected: dict[str, None] = {}
        self.ended: set[str] = set()

    def plugin(self) -> ModuleType:
        """Return the pytest plugin that keeps this record, a module since pytest hashes the plugins it registers."""
        plugin = ModuleType("lab_batch_record")
        vars(plugin).update(
            pytest_xdist_node_collection_finished=self.collect,
            pytest_runtest_logfinish=self.end,
            pytest_sessionfinish=self.write,
        )
        return plugin

    @pytest.hookimpl(optionalhook=True)
    def collect(self, ids: Iterable[str]) -> None:
        self.reported = True
        self.collected.update(dict.fromkeys(ids))

    def end(self, nodeid: str) -> None:
        self.ended.add(nodeid)

    def write(self) -> None:
        unfinished = [test for test in self.collected if test not in self.ended]
        self.path.write_text(json.dumps({"collected": self.reported, "unfinished": unfinished}))


def shard_options(members: Sequence[str]) -> list[str]:
    found: list[str] = []
    for member in members:
        path, tagged, suffix = member.rpartition(SHARD_TAG)
        if tagged and "::" not in member:
            index, count = suffix.split("-")
            found.append(f"{SHARD_OPTION}={path}:{index}:{count}")
    return found


@pytest.hookimpl(trylast=True)
def _partition(config: pytest.Config, items: list[pytest.Item]) -> None:
    rules: dict[str, tuple[int, int]] = {}
    for option in config.getoption(SHARD_OPTION) or ():
        path, index, count = option.rsplit(":", 2)
        rules[path] = int(index), int(count)
    if not rules:
        return
    kept: list[pytest.Item] = []
    left: list[pytest.Item] = []
    for item in items:
        rule = rules.get(item.nodeid.partition("::")[0])
        selected = (
            rule is None
            or int.from_bytes(hashlib.sha256(item.nodeid.encode(errors="surrogateescape")).digest()[:8], "big")
            % rule[1]
            == rule[0]
        )
        (kept if selected else left).append(item)
    items[:] = kept
    if left:
        config.hook.pytest_deselected(items=left)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(OPTION, help="file the controller writes the record of a lab test batch to")
    parser.addoption(SHARD_OPTION, action="append", default=[], help="current test file, partition index and count")


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption(SHARD_OPTION):
        plugin = ModuleType("lab_case_partitions")
        vars(plugin).update(pytest_collection_modifyitems=_partition)
        config.pluginmanager.register(plugin, "lab-case-partitions")
    path = config.getoption(OPTION)
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Record(Path(path)).plugin(), "lab-batch-record")
