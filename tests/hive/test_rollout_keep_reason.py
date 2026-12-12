from typing import Any, cast

import pytest

from scripts.hive import rollout
from tests.hive.test_rollout_restamp import RELEASE, Hive, unknown_workers


@pytest.mark.feature("hive-rollout-keep-skip-reason")
@pytest.mark.parametrize(
    "case,hive,image", unknown_workers(), ids=lambda value: value if isinstance(value, str) else None
)
def test_keep_explains_each_rejected_worker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str, hive: Hive, image: str
) -> None:
    reasons = {
        "deployment not serving": "deployment is not serving",
        "deployment paused by hand": "deployment is paused",
        "replica set of another revision": "current ReplicaSet is unknown",
        "replica set of another deployment": "current ReplicaSet is unknown",
        "hook image unknown": "hook release image is unknown",
    }
    monkeypatch.setattr(rollout, "own_image", lambda api, namespace: image)
    rollout.keep(cast(rollout.Kubernetes, hive), "hive", "worker", "2.17.1460")
    reason = reasons.get(case, "worker pods do not all prove the release image")
    assert capsys.readouterr().out == f"hive worker worker not kept: {reason}\n"
    assert hive.writes == []


@pytest.mark.feature("hive-rollout-keep-skip-reason")
@pytest.mark.parametrize("stamp", [None, "2.17.1460"])
def test_keep_explains_a_missing_or_current_stamp(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stamp: str | None
) -> None:
    hive = Hive(stamp=stamp)
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(cast(rollout.Kubernetes, hive), "hive", "worker", "2.17.1460")
    assert capsys.readouterr().out == "hive worker worker not kept: release stamp is missing or already current\n"
    assert hive.writes == []


@pytest.mark.feature("hive-rollout-keep-skip-reason")
def test_keep_explains_a_missing_worker_and_only_the_first_condition(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hive = Hive(stamp=None, ready=False)
    hive.deployment["spec"]["paused"] = True
    hive.deployment["status"]["readyReplicas"] = 0
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(cast(rollout.Kubernetes, hive), "hive", "missing,worker", "2.17.1460")
    assert capsys.readouterr().out.splitlines() == [
        "hive worker missing not kept: deployment is missing",
        "hive worker worker not kept: deployment is paused",
    ]
    assert hive.writes == []


@pytest.mark.feature("hive-rollout-keep-skip-reason")
@pytest.mark.parametrize("fault", [RuntimeError(), rollout.Conflict(), OSError(), KeyError()])
def test_keep_explains_a_failed_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: Exception
) -> None:
    hive = Hive()
    request = hive.request

    def unreadable(method: str, path: str, body: Any = None) -> Any:
        if "/replicasets?" in path:
            raise fault
        return request(method, path, body)

    monkeypatch.setenv("POD_NAME", "hook")
    monkeypatch.setattr(hive, "request", unreadable)
    rollout.keep(cast(rollout.Kubernetes, hive), "hive", "worker", "2.17.1460")
    assert capsys.readouterr().out == "hive worker worker not kept: worker state could not be read\n"
    assert hive.writes == []


@pytest.mark.feature("hive-rollout-keep-skip-reason")
@pytest.mark.parametrize("conflict", [False, True])
def test_keep_explains_a_failed_pause(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], conflict: bool
) -> None:
    hive = Hive()
    if conflict:
        hive.conflicts = 3
    else:
        hive.refuse = "/deployments/"
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(cast(rollout.Kubernetes, hive), "hive", "worker", "2.17.1460")
    reason = "deployment pause conflicted" if conflict else "deployment could not be paused"
    assert capsys.readouterr().out == f"hive worker worker not kept: {reason}\n"
    assert hive.writes == []


@pytest.mark.feature("hive-rollout-keep-skip-reason")
@pytest.mark.parametrize("fault", ["replica set write", "pause not observed"])
def test_keep_explains_a_failed_restamp_and_still_unpauses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    hive = Hive()
    if fault == "replica set write":
        hive.refuse = "/replicasets/"
    else:
        hive.observes = False
        monkeypatch.setattr(rollout.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(cast(rollout.Kubernetes, hive), "hive", "worker", "2.17.1460")
    assert capsys.readouterr().out == "hive worker worker not kept: paused worker could not be restamped\n"
    assert hive.deployment["spec"]["paused"] is False
    assert hive.deployment["spec"]["template"]["metadata"]["annotations"][RELEASE] == "2.17.1460"
    assert hive.created == ["worker-n0"]


@pytest.mark.feature("hive-rollout-keep-skip-reason")
def test_keep_reports_kept_and_skipped_workers_together(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(cast(rollout.Kubernetes, Hive()), "hive", "worker,second", "2.17.1460")
    assert capsys.readouterr().out.splitlines() == [
        "hive worker worker already runs release 2.17.1460; kept without a restart",
        "hive worker second not kept: deployment is missing",
    ]
