from contextvars import copy_context
from threading import Thread

import pytest

from scripts.swarm import tenure

pytestmark = pytest.mark.unit


class Run:
    """One step run holding one host lock, with what it freed and stored."""

    def __init__(self) -> None:
        self.tenure = tenure.Tenure()
        self.freed: list[str] = []
        self.free = lambda: self.freed.append("lock")


@pytest.fixture
def run() -> Run:
    found = Run()
    found.tenure.take(found.free)
    return found


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_run_given_up_frees_its_lock_once_and_may_not_write(run: Run) -> None:
    run.tenure.give_up()
    run.tenure.give_up()
    assert run.freed == ["lock"]
    with tenure.into(run.tenure), pytest.raises(tenure.GivenUp, match=tenure.REFUSED), tenure.write():
        pytest.fail("the write went through")


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_the_lock_is_freed_when_the_last_write_on_its_way_ends(run: Run) -> None:
    with tenure.into(run.tenure), tenure.write():
        with tenure.write():
            run.tenure.give_up()
        assert run.freed == []
        with tenure.write():
            pass
        assert run.freed == []
    assert run.freed == ["lock"]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_thread_of_a_write_on_its_way_may_write_until_that_write_ends(run: Run) -> None:
    wrote: list[str] = []

    def work() -> None:
        try:
            with tenure.write():
                wrote.append("stored")
        except tenure.GivenUp:
            wrote.append("refused")

    def ask() -> None:
        thread = Thread(target=inside.run, args=(work,))
        thread.start()
        thread.join()

    with tenure.into(run.tenure), tenure.write():
        inside = copy_context()
        run.tenure.give_up()
        ask()
    ask()
    assert wrote == ["stored", "refused"]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_what_a_refused_run_took_is_given_back(run: Run) -> None:
    given_back: list[str] = []
    run.tenure.give_up()
    with tenure.into(run.tenure):
        with tenure.write(gives_back=True):
            given_back.append("before a refusal")
        with pytest.raises(tenure.GivenUp):
            try:
                with tenure.write():
                    pytest.fail("the write went through")
            finally:
                with tenure.write():
                    given_back.append("after a refusal")
        with pytest.raises(tenure.GivenUp), tenure.write():
            pytest.fail("the write went through")
    assert given_back == ["before a refusal", "after a refusal"]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_lock_taken_after_the_run_was_given_up_is_freed_at_once() -> None:
    late = Run()
    late.tenure.give_up()
    with tenure.into(late.tenure), tenure.write():
        pass
    with pytest.raises(tenure.GivenUp):
        late.tenure.take(late.free)
    assert late.freed == ["lock"]
    with tenure.into(late.tenure), pytest.raises(tenure.GivenUp), tenure.write():
        pytest.fail("the write went through")


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_lock_the_run_left_is_freed_once_and_the_run_still_writes(run: Run) -> None:
    run.tenure.left(run.free)
    assert run.freed == ["lock"]
    run.tenure.give_up()
    with tenure.into(run.tenure), tenure.write():
        pass
    assert run.freed == ["lock"]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_given_up_run_that_leaves_its_lock_keeps_it_until_its_write_ends(run: Run) -> None:
    with tenure.into(run.tenure), tenure.write():
        run.tenure.give_up()
        run.tenure.left(run.free)
        assert run.freed == []
    assert run.freed == ["lock"]
    run.tenure.left(run.free)
    assert run.freed == ["lock"]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_the_lease_keeper_of_a_given_up_run_still_renews(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    from typing import Any, cast

    from scripts.swarm import lease

    renewed: list[str] = []

    def beat(store: Any, slug: str, held: Any, stop: Any) -> None:
        with tenure.write():
            renewed.append(slug)

    monkeypatch.setattr(lease, "beat", beat)
    run.tenure.give_up()
    with tenure.into(run.tenure), lease.kept(cast(Any, None), "sw", cast(Any, None)):
        assert tenure.CURRENT.get() is run.tenure
    assert renewed == ["sw"]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_write_outside_a_step_goes_through_and_the_step_around_a_block_is_back_after_it(run: Run) -> None:
    with tenure.write():
        pass
    with pytest.raises(ValueError), tenure.into(run.tenure):
        assert tenure.CURRENT.get() is run.tenure
        raise ValueError
    assert tenure.CURRENT.get() is None
