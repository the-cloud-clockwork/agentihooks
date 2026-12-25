from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.ci_lab import interaction, scheduler
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.store import EXPIRING, EXPIRY_S, INDEX, Store, Verdict
from tests.ci_lab.test_interaction import CACHED, LIMIT, MANIFEST, MODULES, covering, edit, group
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, fake_redis, key, plan, ref, unit
from tests.ci_lab.test_scheduler import lab as lab

KEPT = ("mutant", "stats")


def _name(kind: str, number: int) -> str:
    return f"{INDEX}{kind}:{key(kind, number)}"


def _verdict(kind: str, number: int = 1, passed: bool = True) -> Verdict:
    return Verdict(kind, key(kind, number), passed, False, 1.0)


def _fresh(ttl: int) -> bool:
    return EXPIRY_S - 60 < ttl <= EXPIRY_S


@pytest.mark.feature("lab-verdict-expiry")
def test_the_expiry_is_seven_days_for_test_and_static_verdicts_only() -> None:
    assert (EXPIRING, EXPIRY_S) == (("static", "test"), 604800)


@pytest.mark.parametrize("kind", EXPIRING)
@pytest.mark.feature("lab-verdict-expiry")
def test_a_stored_verdict_expires_seven_days_from_its_write_and_no_read_or_second_put_renews_it(
    kind: str, tmp_path: Path
) -> None:
    client = fake_redis()
    verdicts = Store(client, LocalObjects(tmp_path))
    verdict = _verdict(kind)
    verdicts.put(verdict, {}, b"")
    assert _fresh(client.ttl(_name(kind, 1)))
    client.expire(_name(kind, 1), 100)
    assert verdicts.get(kind, verdict.key) == verdict
    assert verdicts.put(verdict, {}, b"") is False
    assert verdicts.reindex() == 0
    assert 0 < client.ttl(_name(kind, 1)) <= 100


@pytest.mark.parametrize("kind", EXPIRING)
@pytest.mark.feature("lab-verdict-expiry")
def test_a_rebuilt_index_entry_expires_too(kind: str, tmp_path: Path) -> None:
    client = fake_redis()
    verdicts = Store(client, LocalObjects(tmp_path))
    verdicts.put(_verdict(kind), {}, b"")
    client.flushall()
    assert verdicts.reindex() == 1
    assert _fresh(client.ttl(_name(kind, 1)))


@pytest.mark.parametrize("kind", KEPT)
@pytest.mark.feature("lab-verdict-expiry")
def test_a_verdict_of_any_other_kind_never_expires(kind: str, tmp_path: Path) -> None:
    client = fake_redis()
    verdicts = Store(client, LocalObjects(tmp_path))
    verdicts.put(_verdict(kind), {}, b"")
    assert client.ttl(_name(kind, 1)) == -1
    client.flushall()
    assert verdicts.reindex() == 1
    assert client.ttl(_name(kind, 1)) == -1


@pytest.mark.parametrize("kind", EXPIRING)
@pytest.mark.parametrize("stored,rerun,conclusion", [(True, "failed", "failure"), (False, "passed", "success")])
@pytest.mark.feature("lab-verdict-expiry")
def test_an_expired_verdict_runs_its_unit_and_the_run_alone_decides_the_grade(
    lab: Callable[..., Run], kind: str, stored: bool, rerun: str, conclusion: str
) -> None:
    item = unit(1, kind)
    run = lab({HEAD_A: plan({"lint": (item,)}), HEAD_B: plan({"lint": (item,)})})
    run.cache(item, passed=stored)
    run.lab.client.expire(f"{INDEX}{kind}:{item.key}", 0)
    run.push(HEAD_A)
    run.tick(1000)
    slot = run.grade(HEAD_A).units[ref(item)]
    assert (slot.outcome, slot.job) == ("", scheduler.job_id(HEAD_A, item))
    assert run.grade(HEAD_A).conclusion == ""
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    [grant] = run.lease()
    run.finish(grant, rerun, {"seconds": 1.0})
    run.tick(1100)
    assert run.grade(HEAD_A).units[ref(item)].outcome == rerun
    assert run.grade(HEAD_A).conclusion == conclusion


@pytest.mark.feature("lab-verdict-expiry")
def test_a_merge_group_without_verdicts_runs_the_whole_suite_and_never_fewer_units() -> None:
    head = group([[edit(MODULES[0])]])
    chosen = interaction.decide(head, MANIFEST, CACHED, LIMIT)
    assert chosen == {covering(MODULES[0])}
    for missing in CACHED:
        assert interaction.decide(head, MANIFEST, CACHED - {missing}, LIMIT) == chosen
    assert interaction.decide(head, MANIFEST, frozenset(), LIMIT) == interaction.FULL
