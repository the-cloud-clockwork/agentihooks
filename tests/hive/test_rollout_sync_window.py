"""scripts.hive.rollout acquire inside an Argo CD sync window: the lease is taken only while the window has room."""

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.hive.test_rollout import Cluster, rollout, wall_clock

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy" / "helm" / "agentihooks-swarm"
OPENED = datetime(2026, 12, 12, 6, 0, tzinfo=UTC).timestamp()
WINDOW_FLAGS = ["--sync-window-schedule", "0 */3 * * *", "--sync-window-seconds", "2400", "--rollout-seconds", "2100"]


def window(budget: int = 2100) -> Any:
    return rollout().SyncWindow("0 */3 * * *", 2400, "UTC", budget)


def cooling_lease(healthy: float) -> dict[str, Any]:
    return {
        "apiVersion": "coordination.k8s.io/v1",
        "kind": "Lease",
        "metadata": {
            "name": "shared",
            "namespace": "default",
            "resourceVersion": "1",
            "annotations": {rollout().HEALTHY_ANNOTATION: str(healthy)},
        },
        "spec": {"holderIdentity": ""},
    }


def writes(cluster: Cluster) -> list[tuple[str, str]]:
    return [(method, path) for method, path, _ in cluster.calls if method in ("PUT", "POST")]


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_a_ten_minute_window_takes_no_lease_while_the_last_hive_cools_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    cluster.lease = cooling_lease(OPENED - 600)
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a window too short for the rollout waited"))
    clock[0] = OPENED + 30
    with pytest.raises(module.WindowClosed, match="0 \\*/3 \\* \\* \\* UTC of 600s"):
        module.acquire(
            cluster,
            "default",
            "shared",
            "hive-one",
            hive=module.Hive(window=module.SyncWindow("0 */3 * * *", 600, "UTC", 2100)),
        )
    assert writes(cluster) == []
    assert cluster.lease["spec"]["holderIdentity"] == ""


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_a_window_that_closes_during_the_cool_off_takes_no_lease_once_its_room_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    cluster.lease = cooling_lease(OPENED - 600)
    clock = wall_clock(monkeypatch, module, lambda now: None)
    clock[0] = OPENED + 30
    with pytest.raises(module.WindowClosed) as closed:
        module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    assert writes(cluster)
    assert all(body["spec"]["holderIdentity"] == "" for method, _, body in cluster.calls if method == "PUT")
    assert module.WAITERS_ANNOTATION not in cluster.lease["metadata"]["annotations"]
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert OPENED + 300 < clock[0] <= OPENED + 305
    assert str(closed.value) == (
        "the hive sync window 0 */3 * * * UTC of 2400s has no room left for a 2100s rollout; no lease was taken"
    )


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_a_window_with_room_for_the_rollout_hands_the_lease_over_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a free lease inside the window waited"))
    clock[0] = OPENED + 300
    module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    assert cluster.lease["spec"]["holderIdentity"] == "hive-one"


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_room_one_second_short_of_the_rollout_takes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a closing window kept waiting"))
    clock[0] = OPENED + 301
    with pytest.raises(module.WindowClosed):
        module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    assert writes(cluster) == []
    assert cluster.lease is None


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_a_closed_window_takes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a closed window kept waiting"))
    clock[0] = OPENED + 3600
    with pytest.raises(module.WindowClosed):
        module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window(0)))
    assert cluster.lease is None


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_no_window_waits_out_the_cool_off_and_takes_the_lease_as_today(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    cluster.lease = cooling_lease(OPENED - 600)
    clock = wall_clock(monkeypatch, module, lambda now: None)
    clock[0] = OPENED + 30
    module.acquire(cluster, "default", "shared", "hive-one")
    assert cluster.lease["spec"]["holderIdentity"] == "hive-one"
    assert clock[0] >= OPENED + 1200
    assert module.has_room(None, clock[0])


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_a_halted_lease_still_halts_when_the_window_has_no_room(monkeypatch: pytest.MonkeyPatch) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: None)
    clock[0] = OPENED - 2 * module.LEASE_SECONDS
    module.acquire(cluster, "default", "shared", "hive-three", timeout=0)
    clock[0] = OPENED + 3600
    with pytest.raises(module.Halted):
        module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_a_retried_acquire_holding_the_lease_frees_it_once_the_window_has_no_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a held lease kept waiting"))
    clock[0] = OPENED + 300
    module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    assert len(writes(cluster)) == 1
    assert cluster.lease["spec"]["holderIdentity"] == "hive-one"
    clock[0] = OPENED + 301
    with pytest.raises(module.WindowClosed) as closed:
        module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert len(writes(cluster)) == 2
    assert str(closed.value) == (
        "the hive sync window 0 */3 * * * UTC of 2400s has no room left for a 2100s rollout; the held lease was freed"
    )
    module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window(0)))
    module.acquire(cluster, "default", "shared", "hive-one")
    assert cluster.lease["spec"]["holderIdentity"] == "hive-one"
    assert len(writes(cluster)) == 3


@pytest.mark.feature("hive-rollout-acquire-window-room")
@pytest.mark.parametrize(
    ("marker", "holder", "outcome"),
    [
        (None, "", "the held lease was freed"),
        *(
            (
                marker,
                "hive-one",
                f"the lease default/shared is still held by hive-one with agentihooks.io/release-failed={marker}",
            )
            for marker in ("start-probe", "checking", "1")
        ),
    ],
)
def test_a_closed_window_tells_whether_the_held_lease_was_freed_or_stays_release_failed(
    monkeypatch: pytest.MonkeyPatch, marker: str | None, holder: str, outcome: str
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a held lease kept waiting"))
    clock[0] = OPENED + 300
    module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    if marker:
        cluster.lease["metadata"].setdefault("annotations", {})[module.RELEASE_FAILED_ANNOTATION] = marker
    clock[0] = OPENED + 301
    with pytest.raises(module.WindowClosed) as closed:
        module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    assert cluster.lease["spec"]["holderIdentity"] == holder
    assert str(closed.value) == (
        f"the hive sync window 0 */3 * * * UTC of 2400s has no room left for a 2100s rollout; {outcome}"
    )


@pytest.mark.feature("hive-rollout-acquire-window-room")
@pytest.mark.parametrize("refusal", [RuntimeError("refused"), TimeoutError("timed out")])
def test_a_closed_window_whose_lease_cannot_be_read_back_claims_no_outcome(
    monkeypatch: pytest.MonkeyPatch, refusal: Exception
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a held lease kept waiting"))
    clock[0] = OPENED + 300
    module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    answer = cluster.request
    refusals = [refusal]

    def request(method: str, path: str, body: Any = None) -> Any:
        if method == "GET" and refusals and cluster.lease["spec"]["holderIdentity"] == "":
            raise refusals.pop()
        return answer(method, path, body)

    monkeypatch.setattr(cluster, "request", request)
    clock[0] = OPENED + 301
    with pytest.raises(module.WindowClosed) as closed:
        module.acquire(cluster, "default", "shared", "hive-one", hive=module.Hive(window=window()))
    assert refusals == []
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert str(closed.value).endswith(
        "; the lease default/shared could not be read back, so whether it was freed is unknown"
    )


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_the_window_room_counts_from_the_schedule_in_its_own_time_zone() -> None:
    module = rollout()
    eastern = module.SyncWindow("0 6 * * *", 2400, "America/New_York", 1800)
    now = datetime(2026, 12, 12, 11, 10, tzinfo=UTC).timestamp()
    assert module.window_room(eastern, now) == 1800
    assert module.has_room(eastern, now)
    assert not module.has_room(eastern, now + 1)
    assert module.window_room(window(), OPENED) == 2400
    assert module.window_room(window(), OPENED - 1) == 2400 - 3 * 3600 + 1


@pytest.mark.feature("hive-rollout-acquire-window-room")
@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], None),
        (
            ["--sync-window-schedule", "0 */3 * * *", "--sync-window-seconds", "1", "--rollout-seconds", "1"],
            ("0 */3 * * *", 1, "UTC", 1),
        ),
        (
            [
                "--sync-window-schedule",
                "0 6 * * *",
                "--sync-window-seconds",
                "2400",
                "--sync-window-time-zone",
                "Europe/Madrid",
                "--rollout-seconds",
                "2100",
            ],
            ("0 6 * * *", 2400, "Europe/Madrid", 2100),
        ),
    ],
)
def test_the_acquire_hook_flags_build_its_sync_window(
    monkeypatch: pytest.MonkeyPatch, flags: list[str], expected: tuple[str, int, str, int] | None
) -> None:
    module = rollout()
    calls: list[Any] = []
    monkeypatch.setattr(module, "Kubernetes", lambda: object())
    monkeypatch.setattr(module, "acquire", lambda *args, **kwargs: calls.append(kwargs["hive"].window))
    monkeypatch.setattr(sys, "argv", ["rollout", "acquire", *flags])
    module.main()
    assert calls == [None if expected is None else module.SyncWindow(*expected)]


@pytest.mark.feature("hive-rollout-acquire-window-room")
@pytest.mark.parametrize(
    "flags",
    [
        ["--sync-window-schedule", "0 */3 * * *"],
        ["--sync-window-schedule", "0 */3 * * *", "--rollout-seconds", "2100"],
        ["--sync-window-schedule", "0 */3 * * *", "--sync-window-seconds", "2400"],
        [*WINDOW_FLAGS, "--sync-window-time-zone", "Mars/Olympus"],
        ["--sync-window-schedule", "0 0 */3 * * *", *WINDOW_FLAGS[2:]],
        ["--sync-window-schedule", "61 */3 * * *", *WINDOW_FLAGS[2:]],
    ],
)
def test_a_window_schedule_without_its_length_or_rollout_is_refused_before_kubernetes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    module = rollout()
    monkeypatch.setattr(module, "Kubernetes", lambda: pytest.fail("an incomplete window contacted Kubernetes"))
    monkeypatch.setattr(sys, "argv", ["rollout", "acquire", *flags])
    with pytest.raises(SystemExit) as refused:
        module.main()
    assert refused.value.code == 2
    assert (
        "--sync-window-schedule needs a five field cron schedule, a known --sync-window-time-zone and a positive "
        "--sync-window-seconds and --rollout-seconds"
    ) in capsys.readouterr().err


@pytest.mark.feature("hive-rollout-acquire-window-room")
def test_the_acquire_hook_exits_with_its_own_code_only_for_a_closed_window(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = rollout()
    cluster = Cluster()
    clock = wall_clock(monkeypatch, module, lambda now: pytest.fail("a closed window kept waiting"))
    clock[0] = OPENED + 3600
    monkeypatch.setattr(module, "Kubernetes", lambda: cluster)
    monkeypatch.setattr(module, "keep", lambda *args: pytest.fail("a closed window touched the worker"))
    monkeypatch.setattr(sys, "argv", ["rollout", "acquire", *WINDOW_FLAGS, "--release", "2.0.0"])
    with pytest.raises(SystemExit) as closed:
        module.main()
    assert closed.value.code == module.WINDOW_CLOSED_EXIT == 75
    assert "WindowClosed: the hive sync window 0 */3 * * * UTC of 2400s has no room left" in capsys.readouterr().out
    assert cluster.lease is None
    for failure in (RuntimeError("refused"), TimeoutError("held"), module.Halted("halted"), module.Conflict()):

        def fail(*args: Any, error: Exception = failure, **kwargs: Any) -> None:
            raise error

        monkeypatch.setattr(module, "acquire", fail)
        with pytest.raises(type(failure)):
            module.main()


@pytest.mark.feature("hive-rollout-window-budget-refusal")
def test_the_pull_request_chart_job_renders_the_window_refusal_and_flags() -> None:
    template = (CHART / "templates" / "hive-rollout.yaml").read_text()
    values = (CHART / "values.yaml").read_text()
    smoke = (CHART / "ci" / "kind-smoke.sh").read_text()
    rendered = (ROOT / "tests" / "chart_hive_rollout.py").read_text()
    pull_request_charts = (ROOT / ".github" / "workflows" / "semgrep.yml").read_text()

    assert "{{- $budget := add $drain $progress $startProbe 300 }}" in template
    assert '{{- $progress := int (include "swarm.workerProgressDeadlineSeconds" .) }}' in template
    worker = (CHART / "templates" / "worker-hive.yaml").read_text()
    assert 'progressDeadlineSeconds: {{ include "swarm.workerProgressDeadlineSeconds" $root }}' in worker
    assert "is shorter than the %d second rollout" in template
    assert "{{- if lt $windowSeconds (add $budget (int $coolOff)) }}" in template
    assert "{{- if or (not $duration) (not (regexMatch" in template
    assert "- --sync-window-schedule" in template
    assert "- --rollout-seconds" in template
    assert '    syncWindow:\n      schedule: ""\n' in values
    assert "python3 tests/chart_hive_rollout.py" in smoke
    assert "        run: python tests/chart_hive_rollout.py\n" in pull_request_charts
    assert "    test_a_sync_window_shorter_than_the_rollout_without_overrun_is_refused()\n" in rendered
    assert "    test_the_acquire_hook_carries_a_fitting_sync_window_and_overrun_carries_none()\n" in rendered
