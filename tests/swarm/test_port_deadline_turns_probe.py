from collections.abc import Callable, Iterator
from threading import Event, Thread

import pytest

from tests.swarm import test_cli as cli_tests
from tests.swarm import test_enhance_sweep as sweep_tests
from tests.swarm import test_fleet_red as fleet_tests
from tests.swarm import test_panic as panic_tests
from tests.swarm import test_pass_fence as fence_tests
from tests.swarm import test_stack as stack_tests

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("port-deadline-turns")]


def _pull(monkeypatch: pytest.MonkeyPatch) -> None:
    cli_tests.test_the_pull_request_head_branch_and_repository_are_read_through_the_port()


def _release(monkeypatch: pytest.MonkeyPatch) -> None:
    sweep_tests.test_the_release_skips_each_released_mark_and_scopes_out_its_open_plan_task_by_its_author()


def _fleet(monkeypatch: pytest.MonkeyPatch) -> None:
    fleet_tests.test_read_lists_open_pull_requests_through_the_repository_port()


def _run_read_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    panic_tests.test_a_run_read_returns_its_head_branch_through_its_repository_port(
        monkeypatch, {"head_branch": "fix-branch"}, "fix-branch"
    )


def _run_read_none(monkeypatch: pytest.MonkeyPatch) -> None:
    panic_tests.test_a_run_read_returns_its_head_branch_through_its_repository_port(
        monkeypatch, {"head_branch": None}, ""
    )


TESTS: tuple[Callable[[pytest.MonkeyPatch], None], ...] = (
    _pull,
    _release,
    _fleet,
    panic_tests.test_cancel_runs_spares_the_merge_queue_the_fix_and_finished_runs,
    _run_read_branch,
    _run_read_none,
    fence_tests.test_the_first_pass_site_fences_the_runtime_every_later_step_reads,
    stack_tests.test_change_reads_through_the_port_inside_its_deadline,
)


def _spin(stop: Event) -> None:
    while not stop.is_set():
        sum(range(1000))


@pytest.fixture(scope="module", autouse=True)
def _busy() -> Iterator[None]:
    stop = Event()
    threads = [Thread(target=_spin, args=(stop,), daemon=True) for _ in range(3)]
    for thread in threads:
        thread.start()
    yield
    stop.set()
    for thread in threads:
        thread.join(30.0)
        assert not thread.is_alive()


@pytest.mark.usefixtures("frozen_deadlines")
@pytest.mark.parametrize("turn", range(10 * len(TESTS)))
def test_turn(turn: int, monkeypatch: pytest.MonkeyPatch) -> None:
    TESTS[turn % len(TESTS)](monkeypatch)
