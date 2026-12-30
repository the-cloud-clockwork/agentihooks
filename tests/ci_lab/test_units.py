import subprocess
import sys
import tracemalloc
from dataclasses import FrozenInstanceError, replace

import pytest

from scripts.ci_lab import units

WITHOUT_LZ4 = """
import importlib
import sys

sys.modules["lz4"] = None
importlib.import_module(sys.argv[1])
"""


@pytest.mark.feature("lab-commands-load-without-lz4")
@pytest.mark.parametrize(
    "module",
    [
        "scripts.ci_lab.__main__",
        "scripts.ci_lab.checks",
        "scripts.ci_lab.metrics",
        "scripts.ci_lab.shadow",
        "scripts.ci_lab_verdict",
    ],
)
def test_a_command_whose_environment_has_no_lz4_still_loads(module: str) -> None:
    command = [sys.executable, "-c", WITHOUT_LZ4, module]
    found = subprocess.run(command, capture_output=True, text=True, check=False)
    assert found.returncode == 0, found.stderr


def test_unit_and_grade_are_frozen() -> None:
    unit = units.Unit(kind="test", key="key", members=("tests/a.py::test_a",))
    grade = units.Grade(
        repo="owner/repo", head="head", base="base", units=(unit,), priority=units.Priority.PULL_REQUEST
    )
    assert (unit.kind, unit.key, unit.members) == ("test", "key", ("tests/a.py::test_a",))
    assert (grade.repo, grade.head, grade.base, grade.units, grade.priority) == (
        "owner/repo",
        "head",
        "base",
        (unit,),
        units.Priority.PULL_REQUEST,
    )
    with pytest.raises(FrozenInstanceError):
        setattr(unit, "key", "changed")
    with pytest.raises(FrozenInstanceError):
        setattr(grade, "head", "changed")
    assert hash(unit)
    assert hash(grade)


@pytest.mark.parametrize(
    ("event", "priority"),
    [
        ({"event_name": "pull_request", "hotfix": True}, "HOTFIX"),
        ({"event_name": "pull_request"}, "PULL_REQUEST"),
        ({"event_name": "merge_group"}, "QUEUE"),
        ({"event_name": "push"}, "PROMOTION"),
        ({"event_name": "backfill"}, "BACKFILL"),
    ],
)
def test_event_priority(event: dict[str, object], priority: str) -> None:
    assert units.priority_of(event) is units.Priority[priority]


def test_priority_order_is_total() -> None:
    ordered = list(units.Priority)
    assert [int(item) for item in ordered] == list(range(5))
    assert [item.name for item in ordered] == ["HOTFIX", "PULL_REQUEST", "QUEUE", "PROMOTION", "BACKFILL"]
    for left_index, left in enumerate(ordered):
        for right_index, right in enumerate(ordered):
            assert (left < right) == (left_index < right_index)
            assert (left == right) == (left_index == right_index)


def test_unknown_event_is_rejected() -> None:
    with pytest.raises(ValueError) as error:
        units.priority_of({"event_name": "unknown"})
    assert str(error.value) == "Unknown lab event: unknown"


@pytest.mark.feature("lab-batch-text-retention")
def test_large_batch_texts_fit_a_retained_memory_budget_without_losing_any_text() -> None:
    text = "outside/path.py " * 65536
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        found = [units.Unit("test", str(index), (str(index),), f"{index}:{text}", str(index)) for index in range(24)]
        retained = tracemalloc.get_traced_memory()[0] - before
        assert retained < 3 * 1024**2
        assert [(unit.key, unit.members, unit.manifest_digest) for unit in found] == [
            (str(index), (str(index),), str(index)) for index in range(24)
        ]
        for index, unit in enumerate(found):
            assert unit.manifest == f"{index}:{text}"
    finally:
        tracemalloc.stop()


@pytest.mark.feature("lab-batch-text-retention")
@pytest.mark.parametrize("text", ["", "small", "  é\\n雪\\t" * 20000])
def test_batch_text_identity_and_replacement_preserve_the_exact_utf8_bytes(text: str) -> None:
    original = units.Unit("test", "key", ("member",), text, "digest")
    copied = replace(original, manifest_digest="new")
    assert copied.manifest.encode() == original.manifest.encode() == text.encode()
    assert copied.manifest_digest == "new"
    assert original == copied
    assert hash(original) == hash(copied)
    assert replace(original, manifest="").manifest == ""
    assert replace(original, manifest="other").manifest == "other"
    assert original.manifest == text
    with pytest.raises(FrozenInstanceError):
        setattr(original, "manifest", "changed")
