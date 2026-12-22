from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import __main__ as cli
from scripts.ci_lab import contract, interaction, scheduler, store, verdict_expiry
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.store import EXPIRING, EXPIRY_S, INDEX, Store, Verdict
from tests.ci_lab.test_interaction import CACHED, LIMIT, MANIFEST, MODULES, covering, edit, group
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, fake_redis, key, plan, ref, unit
from tests.ci_lab.test_scheduler import lab as lab

URL = "redis://lab/0"
KEPT = ("mutant", "stats")
UNTOUCHED = (
    f"{store.PREFIX}lane:repo|feature|1",
    f"{store.PREFIX}shadow:lint:{HEAD_A}",
    f"{store.PREFIX}grade:run",
    f"{store.PREFIX}queue:job:{HEAD_A}:test:one",
)


def _name(kind: str, number: int) -> str:
    return f"{INDEX}{kind}:{key(kind, number)}"


def _verdict(kind: str, number: int = 1, passed: bool = True) -> Verdict:
    return Verdict(kind, key(kind, number), passed, False, 1.0)


def _fresh(ttl: int) -> bool:
    return EXPIRY_S - 60 < ttl <= EXPIRY_S


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> Any:
    client = fake_redis()
    clients = {(URL, True): client}
    monkeypatch.setattr("redis.Redis.from_url", lambda url, decode_responses: clients[url, decode_responses])
    return client


def _run(*argv: str) -> int:
    return cli.main(["verdict-expiry", *argv], {contract.REDIS_URL: URL})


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


def _seed(client: Any) -> None:
    for kind in (*EXPIRING, *KEPT):
        for number in range(3):
            client.set(_name(kind, number), "{}")
    client.expire(_name("test", 0), 100)
    for name in UNTOUCHED:
        client.set(name, "kept")


@pytest.mark.feature("lab-verdict-expiry")
def test_with_no_flag_it_counts_and_writes_nothing(redis: Any, capsys: pytest.CaptureFixture[str]) -> None:
    _seed(redis)
    assert _run() == 0
    assert capsys.readouterr().out == (
        "static: 3 verdicts, 3 with no expiry, 0 expiring or gone; --apply would give 3 an expiry of 604800 s\n"
        "test: 3 verdicts, 2 with no expiry, 1 expiring or gone; --apply would give 2 an expiry of 604800 s\n"
    )
    assert [name for name in redis.keys("*") if redis.ttl(name) != -1] == [_name("test", 0)]


@pytest.mark.feature("lab-verdict-expiry")
def test_apply_expires_only_unexpiring_entries_of_the_two_kinds_and_a_rerun_renews_nothing(
    redis: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verdict_expiry, "PAGE", 2)
    _seed(redis)
    names = set(redis.keys("*"))
    assert _run("--apply") == 0
    assert capsys.readouterr().out == (
        "static: 3 verdicts, 3 with no expiry, 0 expiring or gone; gave 3 an expiry of 604800 s\n"
        "test: 3 verdicts, 2 with no expiry, 1 expiring or gone; gave 2 an expiry of 604800 s\n"
    )
    assert set(redis.keys("*")) == names
    assert all(_fresh(redis.ttl(_name("static", number))) for number in range(3))
    assert _fresh(redis.ttl(_name("test", 1))) and _fresh(redis.ttl(_name("test", 2)))
    assert 0 < redis.ttl(_name("test", 0)) <= 100
    kept = [*UNTOUCHED, *(_name(kind, number) for kind in KEPT for number in range(3))]
    assert {redis.ttl(name) for name in kept} == {-1}
    redis.expire(_name("static", 0), 50)
    assert _run("--apply") == 0
    assert "gave 0 an expiry" in capsys.readouterr().out
    assert 0 < redis.ttl(_name("static", 0)) <= 50


@pytest.mark.feature("lab-verdict-expiry")
def test_apply_leaves_an_entry_that_took_an_expiry_or_left_after_the_count(redis: Any) -> None:
    redis.set(_name("test", 1), "{}", ex=100)
    assert verdict_expiry.apply(redis, [_name("test", 1), _name("test", 2)]) == 0
    assert 0 < redis.ttl(_name("test", 1)) <= 100


@pytest.mark.feature("lab-verdict-expiry")
def test_clear_takes_the_expiry_off_every_entry_of_the_two_kinds(
    redis: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verdict_expiry, "PAGE", 2)
    _seed(redis)
    redis.expire(_name("stats", 0), 100)
    _run("--apply")
    capsys.readouterr()
    assert _run("--clear") == 0
    assert capsys.readouterr().out == (
        "static: 3 verdicts, 0 with no expiry, 3 expiring or gone; took the expiry off 3\n"
        "test: 3 verdicts, 0 with no expiry, 3 expiring or gone; took the expiry off 3\n"
    )
    assert {redis.ttl(_name(kind, number)) for kind in EXPIRING for number in range(3)} == {-1}
    assert redis.ttl(_name("stats", 0)) > 0


@pytest.mark.feature("lab-verdict-expiry")
def test_it_refuses_both_flags_and_an_unnamed_redis(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _run("--apply", "--clear")
    with pytest.raises(SystemExit):
        cli.main(["verdict-expiry"], {})
    refusal = capsys.readouterr().err
    assert refusal.startswith("usage: python -m scripts.ci_lab verdict-expiry [-h]")
    assert f"--redis or {contract.REDIS_URL} names the lab Redis" in refusal


@pytest.mark.feature("lab-verdict-expiry")
@pytest.mark.parametrize("flag", ["--apply", "--clear"])
def test_it_scans_in_pages_and_never_opens_a_transaction(
    redis: Any, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    scans: list[int | None] = []
    transactions: list[bool | None] = []
    scan, pipeline = redis.scan_iter, redis.pipeline

    def scanned(match: str, count: int | None = None) -> Any:
        scans.append(count)
        return scan(match=match, count=count)

    def piped(transaction: bool | None = True) -> Any:
        transactions.append(transaction)
        return pipeline(transaction=transaction)

    _seed(redis)
    monkeypatch.setattr(redis, "scan_iter", scanned)
    monkeypatch.setattr(redis, "pipeline", piped)
    assert _run(flag) == 0
    assert scans == [verdict_expiry.PAGE] * len(EXPIRING)
    assert transactions == [False] * 2 * len(EXPIRING)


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
