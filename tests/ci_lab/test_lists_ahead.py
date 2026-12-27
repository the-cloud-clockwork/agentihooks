"""Tests for the lists of tests the lab reads and stores beside the pass that starts a grade."""

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.beside import LOGGER_NAME
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.objects import LocalObjects, manifest_folder, unit_path
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority, Unit
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
from tests.ci_lab.test_scheduler import (
    ACTOR,
    DELIVERY,
    HEAD_A,
    SUITE_MANIFEST,
    Consumer,
    FakeChecks,
    Port,
    Run,
    Suite,
    _suite,
    fake_redis,
    key,
    packed_file,
    plan,
    unfetched,
)
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler import staticless as _staticless

lab = _lab
staticless = _staticless
WAIT_S = 10.0
QUIET_MS = 30_000
Write = Callable[[LocalObjects, str, bytes], bool]


def _listed(number: int) -> Unit:
    return Unit(
        "test", key("test", number), (f"tests/test_{number}.py::test_it",), f'{{"tests": {{"{number}": {{}}}}}}'
    )


def _on_lists(monkeypatch: pytest.MonkeyPatch, before: Callable[[str], object]) -> None:
    """Run `before` ahead of every write of a unit's list."""
    write: Write = LocalObjects.write_once

    def written(objects: LocalObjects, path: str, data: bytes) -> bool:
        if path.endswith("manifest.json"):
            before(path)
        return write(objects, path, data)

    monkeypatch.setattr(LocalObjects, "write_once", written)


def _expander(run: Run, tmp_path: Path) -> scheduler.MirrorExpander:
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    stored = scheduler.StoredManifests(run.lab.objects, unfetched)
    return scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, stored, Port().verdicts)


def _waiting(lab: Callable[..., Run], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Run, Suite]:
    """A lab with the list of the suite's base stored, whose waiting heads are read ahead, and one push to dev."""
    from scripts.ci_lab.lists_ahead import Ahead

    suite = _suite(tmp_path, DELIVERY["lab"])
    run = lab({}, quiet_ms=QUIET_MS)
    folder = manifest_folder(str(suite.repo).removeprefix("/"))
    run.lab.objects.write_once(f"{folder}{suite.base}.json", packed_file(SUITE_MANIFEST, suite.base))
    expander = _expander(run, tmp_path)
    monkeypatch.setattr(run.lab.expander, "expand", expander.expand)
    run.engine.lists_ahead = Ahead(expander.list_reader)
    _push(run, suite, suite.head)
    return run, suite


def _push(run: Run, suite: Suite, head: str) -> None:
    event = HeadEvent("push", suite.remote, head, suite.base, ACTOR, "pushed")
    run.lab.inbox.pending.append(scheduler.Head(event, "dev"))


@pytest.mark.feature("lab-lists-beside-pass")
def test_a_start_stores_the_lists_of_its_units_beside_each_other(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    together = threading.Barrier(3)
    _on_lists(monkeypatch, lambda path: together.wait(WAIT_S))
    units = tuple(_listed(number) for number in range(3))
    run = lab({HEAD_A: plan({"unit": units})})
    run.push(HEAD_A)
    run.tick(1000)
    assert sorted(grant.unit.manifest for grant in run.lease(3)) == sorted(unit.manifest for unit in units)


@pytest.mark.wall_clock
@pytest.mark.feature("lab-lists-beside-pass")
def test_a_grade_is_live_only_once_the_last_list_of_its_units_is_stored(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    late, asked, release = _listed(1), threading.Event(), threading.Event()

    def before(path: str) -> None:
        if path == unit_path(late.kind, late.key, "manifest"):
            asked.set()
            release.wait(WAIT_S)

    _on_lists(monkeypatch, before)
    run = lab({HEAD_A: plan({"unit": (_listed(0), late)})})
    run.push(HEAD_A)
    ticking = threading.Thread(target=run.tick, args=(1000,), daemon=True)
    ticking.start()
    assert asked.wait(WAIT_S)
    ticking.join(0.2)
    assert ticking.is_alive()
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert run.engine.queue.pending() == []
    release.set()
    ticking.join(WAIT_S)
    assert sorted(grant.unit.manifest for grant in run.lease(2)) == sorted([_listed(0).manifest, late.manifest])


@pytest.mark.feature("lab-lists-beside-pass")
def test_a_list_the_store_refuses_leaves_no_grade_and_the_next_start_stores_it(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: str) -> None:
        raise OSError("the store refused the write")

    run = lab({HEAD_A: plan({"unit": (_listed(0), _listed(1))})})
    run.push(HEAD_A)
    with monkeypatch.context() as refused:
        _on_lists(refused, refuse)
        with pytest.raises(OSError, match="^the store refused the write$"):
            run.tick(1000)
    assert run.grades() == []
    assert run.engine.queue.pending() == []
    run.push(HEAD_A)
    run.tick(2000)
    assert {grant.unit.manifest for grant in run.lease(2)} == {_listed(0).manifest, _listed(1).manifest}


@pytest.mark.feature("lab-lists-beside-pass")
def test_a_start_stores_no_list_of_a_unit_that_has_a_verdict(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"unit": (_listed(0), _listed(1))})})
    run.cache(_listed(0))
    run.push(HEAD_A)
    run.tick(1000)
    stored = [unit_path(unit.kind, unit.key, "manifest") for unit in (_listed(0), _listed(1))]
    assert [run.lab.objects.exists(path) for path in stored] == [False, True]


@pytest.mark.wall_clock
@pytest.mark.feature("lab-lists-beside-pass")
@pytest.mark.usefixtures("staticless")
def test_a_start_waits_for_the_list_a_thread_still_reads_and_reads_it_no_second_time(
    lab: Callable[..., Run], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, suite = _waiting(lab, tmp_path, monkeypatch)
    unpack, reading, release = scheduler.UNPACK, threading.Event(), threading.Event()
    readers: list[threading.Thread] = []

    def unpacked(packed: dict[str, Any]) -> dict[str, Any]:
        readers.append(threading.current_thread())
        reading.set()
        release.wait(WAIT_S)
        return unpack(packed)

    monkeypatch.setattr(scheduler, "UNPACK", unpacked)
    assert run.tick(1000) == [f"received {suite.head} on dev"]
    assert reading.wait(WAIT_S)
    actions: list[str] = []
    starting = threading.Thread(target=lambda: actions.extend(run.tick(31_000)), daemon=True)
    starting.start()
    starting.join(0.5)
    assert starting.is_alive()
    assert run.grades() == []
    release.set()
    starting.join(3 * WAIT_S)
    assert actions[0].startswith("grading ")
    assert len(readers) == 1
    assert readers[0] is not starting
    alone = _expander(run, _folder(tmp_path / "alone"))
    expected = alone.expand(suite.request(Priority.PROMOTION)).gates
    placed = {f"{unit.kind}:{unit.key}" for units in expected.values() for unit in units}
    assert set(run.grade(suite.head).units) == placed


@pytest.mark.feature("lab-lists-beside-pass")
@pytest.mark.usefixtures("staticless")
def test_a_push_to_dev_that_waits_behind_another_has_its_list_read(
    lab: Callable[..., Run], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, suite = _waiting(lab, tmp_path, monkeypatch)
    run.tick(1000)
    assert run.tick(31_000)[0].startswith("grading ")
    asked: list[str] = []
    monkeypatch.setattr(run.engine, "lists_ahead", lambda requests: asked.extend(each.head for each in requests))
    _push(run, suite, "b" * 40)
    run.tick(32_000)
    asked.clear()
    run.tick(90_000)
    assert asked == ["b" * 40]


@pytest.mark.feature("lab-lists-beside-pass")
def test_only_the_first_waiting_head_that_needs_test_units_and_names_a_base_is_read_ahead(tmp_path: Path) -> None:
    from scripts.ci_lab.lists_ahead import Ahead

    suite = _suite(tmp_path, DELIVERY["lab"])
    release, asked = threading.Event(), list[str]()

    def reader(request: Any) -> Callable[[], object]:
        asked.append(request.head)
        return lambda: release.wait(WAIT_S)

    ahead = Ahead(reader)
    pull = suite.request(Priority.PULL_REQUEST, "1" * 40)
    baseless = replace(suite.request(Priority.PROMOTION, "2" * 40), base="")
    first, second = suite.request(Priority.PROMOTION, "3" * 40), suite.request(Priority.PROMOTION, "4" * 40)
    ahead([pull, baseless])
    assert asked == []
    ahead([pull, baseless, first, second])
    ahead([second])
    assert asked == ["3" * 40]
    release.set()
    ahead.beside.pool.shutdown()
    Ahead()([first])


@pytest.mark.feature("lab-lists-beside-pass")
def test_a_read_that_cannot_be_prepared_is_logged_and_not_tried_again_for_its_base(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from scripts.ci_lab.lists_ahead import Ahead

    suite = _suite(tmp_path, DELIVERY["lab"])
    asked: list[str] = []

    def reader(request: Any) -> Callable[[], object]:
        asked.append(request.base)
        raise OSError("no room for the mirror")

    ahead = Ahead(reader)
    request = suite.request(Priority.PROMOTION)
    for _ in range(2):
        ahead([request])
    assert asked == [suite.base]
    logged = [line.getMessage() for line in caplog.records if line.name == LOGGER_NAME]
    assert logged == [f"cannot read the manifest of {suite.head} ahead: OSError"]
    ahead([replace(request, base=suite.seed)])
    assert asked == [suite.base, suite.seed]


def _folder(path: Path) -> Path:
    path.mkdir()
    return path


@pytest.mark.feature("lab-lists-beside-pass")
def test_build_reads_the_lists_of_waiting_heads_through_its_expander(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    monkeypatch.setattr(scheduler, "Checks", FakeChecks)
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
        scheduler.IMAGE: "image",
    }
    built = scheduler.build(environ, fake_redis(), LocalObjects(tmp_path / "objects"), Consumer([]))
    expander = built.ports.expander
    assert isinstance(expander, scheduler.MirrorExpander)
    assert built.lists_ahead.reader == expander.list_reader


@pytest.mark.feature("lab-lists-beside-pass")
@pytest.mark.parametrize("one_by_one", [False, True])
def test_the_registered_check_fails_once_lists_are_stored_one_after_the_other(
    monkeypatch: pytest.MonkeyPatch, one_by_one: bool
) -> None:
    from scripts.ci_lab import manifest_cache
    from scripts.feature_checks import lab_lists_beside
    from scripts.swarm import fresh_proof

    monkeypatch.setattr(lab_lists_beside, "WAIT_S", 1.0)
    if one_by_one:
        monkeypatch.setattr(manifest_cache, "STORERS", 1)
    assert fresh_proof.CHECKS["lab-lists-beside"] is lab_lists_beside.lists_stored_together
    assert fresh_proof._observe("lab-lists-beside") is not one_by_one
