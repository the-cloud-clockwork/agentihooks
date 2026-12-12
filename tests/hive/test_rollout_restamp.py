import copy
import importlib
import re
import sys
from typing import Any
from urllib.parse import unquote

import pytest

rollout = importlib.import_module("scripts.hive.rollout")

HASH = "pod-template-hash"
RELEASE = "agentihooks.io/release"
REVISION = "deployment.kubernetes.io/revision"
IMAGE = "ghcr.io/the-cloud-clockwork/agentihooks-hive-worker@sha256:" + "a" * 64
OTHER = "ghcr.io/the-cloud-clockwork/agentihooks-hive-worker@sha256:" + "b" * 64
SELECTOR = "app.kubernetes.io/component=worker-hive,app.kubernetes.io/instance=hive"


def template(stamp: str | None, mode: str = "one") -> dict[str, Any]:
    annotations = {"checksum/worktrees": "same"}
    if stamp is not None:
        annotations[RELEASE] = stamp
    return {
        "metadata": {
            "labels": {"app.kubernetes.io/component": "worker-hive", "app.kubernetes.io/instance": "hive"},
            "annotations": annotations,
        },
        "spec": {
            "containers": [{"name": "worker-hive", "image": "worker:release", "env": [{"name": "MODE", "value": mode}]}]
        },
    }


def same(first: dict[str, Any], second: dict[str, Any]) -> bool:
    left, right = copy.deepcopy(first), copy.deepcopy(second)
    left["metadata"]["labels"].pop(HASH, None)
    right["metadata"]["labels"].pop(HASH, None)
    return left == right


def pod(name: str, owner: str, image: str, ready: bool = True) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "ownerReferences": [{"uid": owner}]},
        "status": {
            "conditions": [{"type": "Ready", "status": str(ready)}],
            "containerStatuses": [{"name": "worker-hive", "imageID": image}],
        },
    }


class Hive:
    """One hive namespace whose Deployment controller reconciles after every write, as eagerly as the real one can."""

    def __init__(self, stamp: str | None = "2.17.1459", image: str = IMAGE, ready: bool = True) -> None:
        self.deployment: dict[str, Any] = {
            "metadata": {"name": "worker", "uid": "d1", "generation": 4, "annotations": {REVISION: "7"}},
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": dict(template(None)["metadata"]["labels"])},
                "template": template(stamp),
            },
            "status": {"observedGeneration": 4, "updatedReplicas": 1, "readyReplicas": 1, "availableReplicas": 1},
        }
        current = template(stamp)
        current["metadata"]["labels"][HASH] = "h7"
        self.replica_sets: dict[str, dict[str, Any]] = {
            "worker-h7": {
                "metadata": {
                    "name": "worker-h7",
                    "uid": "r7",
                    "annotations": {REVISION: "7"},
                    "ownerReferences": [{"uid": "d1"}],
                },
                "spec": {"replicas": 1, "template": current},
            }
        }
        self.pods: dict[str, dict[str, Any]] = {"worker-h7-a": pod("worker-h7-a", "r7", image, ready)}
        self.hook: dict[str, Any] = {
            "metadata": {"name": "hook"},
            "status": {"containerStatuses": [{"name": "rollout", "imageID": IMAGE}]},
        }
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.created: list[str] = []
        self.observes = True
        self.refuse: str = ""
        self.budget: int | None = None
        self.lost: str = ""
        self.fault: Exception = OSError("timed out after the write was applied")
        self.conflicts = 0

    def reconcile(self) -> None:
        spec = self.deployment["spec"]
        if spec.get("paused"):
            if self.observes:
                self.deployment["status"]["observedGeneration"] = self.deployment["metadata"]["generation"]
            return
        matches = [item for item in self.replica_sets.values() if same(item["spec"]["template"], spec["template"])]
        if not matches:
            name = f"worker-n{len(self.created)}"
            fresh = copy.deepcopy(spec["template"])
            fresh["metadata"]["labels"][HASH] = name
            for item in self.replica_sets.values():
                item["spec"]["replicas"] = 0
            self.replica_sets[name] = {
                "metadata": {
                    "name": name,
                    "uid": name,
                    "annotations": {REVISION: "8"},
                    "ownerReferences": [{"uid": "d1"}],
                },
                "spec": {"replicas": 1, "template": fresh},
            }
            self.pods = {f"{name}-a": pod(f"{name}-a", name, IMAGE)}
            self.created.append(name)
        self.deployment["status"]["observedGeneration"] = self.deployment["metadata"]["generation"]

    def apply(self, wanted: dict[str, Any]) -> None:
        """Apply the synced pod template the way ArgoCD does once the PreSync hook returns."""
        if wanted != self.deployment["spec"]["template"]:
            self.deployment["spec"]["template"] = copy.deepcopy(wanted)
            self.deployment["metadata"]["generation"] += 1
        self.reconcile()

    def request(self, method: str, path: str, body: Any = None) -> Any:
        assert method in ("GET", "PUT")
        route, _, query = path.partition("?")
        if query:
            assert method == "GET"
            assert unquote(query) == f"labelSelector={SELECTOR}"
        if method == "PUT":
            self.admit(route, body)
        answer = self.answer(method, route, body)
        if method == "PUT" and self.lost and self.lost in route:
            self.lost = ""
            raise self.fault
        return answer

    def answer(self, method: str, route: str, body: Any) -> Any:
        if route.startswith("/apis/apps/v1/namespaces/hive/deployments/"):
            return self.deployment_route(method, route, body)
        if route.startswith("/apis/apps/v1/namespaces/hive/replicasets"):
            return self.replica_set_route(method, route, body)
        if route == "/api/v1/namespaces/hive/pods":
            return {"items": copy.deepcopy(list(self.pods.values()))}
        assert route == "/api/v1/namespaces/hive/pods/hook"
        return copy.deepcopy(self.hook)

    def admit(self, route: str, body: Any) -> None:
        if self.refuse and self.refuse in route:
            raise RuntimeError("Kubernetes refused rollout request: 500")
        if self.budget is not None and len(self.writes) >= self.budget:
            raise RuntimeError("Kubernetes refused rollout request: 503")
        if self.conflicts:
            self.conflicts -= 1
            raise rollout.Conflict()
        self.writes.append((route, copy.deepcopy(body)))

    def deployment_route(self, method: str, route: str, body: Any) -> Any:
        if route != "/apis/apps/v1/namespaces/hive/deployments/worker":
            assert method == "GET"
            return None
        if method == "PUT":
            if body["spec"] != self.deployment["spec"]:
                self.deployment["metadata"]["generation"] += 1
            self.deployment["spec"] = copy.deepcopy(body["spec"])
            self.deployment["metadata"]["annotations"] = copy.deepcopy(body["metadata"].get("annotations") or {})
            self.reconcile()
        return copy.deepcopy(self.deployment)

    def replica_set_route(self, method: str, route: str, body: Any) -> Any:
        if route == "/apis/apps/v1/namespaces/hive/replicasets":
            return {"items": copy.deepcopy(list(self.replica_sets.values()))}
        written = re.fullmatch(r"/apis/apps/v1/namespaces/hive/replicasets/([^/]+)", route)
        assert written is not None
        if method == "PUT":
            self.replica_sets[written[1]] = copy.deepcopy(body)
            self.reconcile()
        return copy.deepcopy(self.replica_sets[written[1]])


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_an_annotation_only_sync_keeps_a_worker_already_on_the_release() -> None:
    hive = Hive()
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is True
    hive.apply(template("2.17.1460"))
    assert hive.created == []
    assert list(hive.pods) == ["worker-h7-a"]
    assert hive.deployment["spec"]["paused"] is False
    assert [(route.rsplit("/", 2)[-2], body["spec"].get("paused")) for route, body in hive.writes] == [
        ("deployments", True),
        ("replicasets", None),
        ("deployments", False),
    ]
    assert hive.replica_sets["worker-h7"]["spec"]["template"]["metadata"]["annotations"][RELEASE] == "2.17.1460"
    assert hive.replica_sets["worker-h7"]["spec"]["template"]["metadata"]["labels"][HASH] == "h7"


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_a_real_template_change_still_rolls_a_worker_on_the_release() -> None:
    hive = Hive()
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is True
    hive.apply(template("2.17.1460", mode="two"))
    assert hive.created == ["worker-n0"]
    assert list(hive.pods) == ["worker-n0-a"]


def unknown_workers() -> list[tuple[str, Hive, str]]:
    stale = Hive(image=OTHER)
    unread = Hive(image="")
    starting = Hive(ready=False)
    doubled = Hive()
    doubled.pods["worker-h7-b"] = pod("worker-h7-b", "r7", IMAGE)
    stranger = Hive()
    stranger.pods["worker-h7-a"]["metadata"]["ownerReferences"] = [{"uid": "r6"}]
    leaving = Hive()
    leaving.pods["worker-h7-a"]["metadata"]["deletionTimestamp"] = "2026-12-11T21:40:37Z"
    unrevised = Hive()
    unrevised.replica_sets["worker-h7"]["metadata"]["annotations"][REVISION] = "6"
    adopted = Hive()
    adopted.replica_sets["worker-h7"]["metadata"]["ownerReferences"] = [{"uid": "d0"}]
    unserving = Hive()
    unserving.deployment["status"]["readyReplicas"] = 0
    paused = Hive()
    paused.deployment["spec"]["paused"] = True
    return [
        ("another release", stale, IMAGE),
        ("no image read", unread, IMAGE),
        ("not ready", starting, IMAGE),
        ("two pods", doubled, IMAGE),
        ("pod of another replica set", stranger, IMAGE),
        ("terminating pod", leaving, IMAGE),
        ("replica set of another revision", unrevised, IMAGE),
        ("replica set of another deployment", adopted, IMAGE),
        ("deployment not serving", unserving, IMAGE),
        ("deployment paused by hand", paused, IMAGE),
        ("hook image unknown", Hive(), ""),
    ]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
@pytest.mark.parametrize(("case", "hive", "image"), unknown_workers(), ids=[case for case, _, _ in unknown_workers()])
def test_a_worker_of_unknown_release_gets_no_write_and_rolls(case: str, hive: Hive, image: str) -> None:
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", image) is False
    assert hive.writes == []
    hive.deployment["spec"]["paused"] = False
    hive.apply(template("2.17.1460"))
    assert hive.created == ["worker-n0"]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
@pytest.mark.parametrize("stamp", ["2.17.1460", None])
def test_a_worker_already_stamped_or_never_stamped_gets_no_write(stamp: str | None) -> None:
    hive = Hive(stamp=stamp)
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is False
    assert hive.writes == []


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_a_missing_worker_deployment_gets_no_write() -> None:
    hive = Hive()
    assert rollout.restamp(hive, "hive", "absent", "2.17.1460", IMAGE) is False
    assert hive.writes == []


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
@pytest.mark.parametrize("fault", ["refused replica set", "pause never observed"])
def test_a_failure_after_the_pause_unpauses_and_rolls_as_today(fault: str) -> None:
    hive = Hive()
    if fault == "refused replica set":
        hive.refuse = "/replicasets/"
    else:
        hive.observes = False
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE, settle=0) is False
    assert hive.deployment["spec"]["paused"] is False
    assert rollout.RESTAMP_PAUSED_ANNOTATION not in hive.deployment["metadata"]["annotations"]
    assert hive.deployment["spec"]["template"]["metadata"]["annotations"][RELEASE] == "2.17.1460"
    assert hive.created == ["worker-n0"]
    hive.apply(template("2.17.1460"))
    assert hive.created == ["worker-n0"]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_a_refused_pause_leaves_the_worker_untouched() -> None:
    hive = Hive()
    hive.refuse = "/deployments/"
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is False
    assert hive.writes == []
    assert "paused" not in hive.deployment["spec"]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
@pytest.mark.parametrize(("conflicts", "kept"), [(2, True), (3, False)])
def test_a_raced_write_is_retried_twice_then_left_to_roll(conflicts: int, kept: bool) -> None:
    hive = Hive()
    hive.conflicts = conflicts
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is kept
    assert hive.deployment["spec"].get("paused") in (None, False)
    assert len(hive.writes) == (3 if kept else 0)


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_acquire_restamps_every_worker_only_with_a_release(monkeypatch: pytest.MonkeyPatch) -> None:
    hive = Hive()
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(rollout, "Kubernetes", lambda: hive)
    monkeypatch.setattr(rollout, "acquire", lambda *args, **kwargs: calls.append(("acquire",)))
    monkeypatch.setattr(rollout, "restamp", lambda *args: calls.append(("restamp", *args)) or True)
    monkeypatch.setenv("POD_NAME", "hook")
    base = ["rollout", "acquire", "--hive-namespace", "hive", "--deployment", "worker,second"]
    monkeypatch.setattr(sys, "argv", base)
    rollout.main()
    assert calls == [("acquire",)]
    calls.clear()
    monkeypatch.setattr(sys, "argv", [*base, "--release", "2.17.1460"])
    rollout.main()
    assert calls == [
        ("acquire",),
        ("restamp", hive, "hive", "worker", "2.17.1460", IMAGE),
        ("restamp", hive, "hive", "second", "2.17.1460", IMAGE),
    ]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
@pytest.mark.parametrize("pod_name", ["", "missing"])
def test_a_hook_that_cannot_read_its_own_image_keeps_no_worker(monkeypatch: pytest.MonkeyPatch, pod_name: str) -> None:
    hive = Hive()
    images: list[str] = []
    monkeypatch.setattr(rollout, "restamp", lambda api, namespace, name, release, image: images.append(image))
    if pod_name:
        monkeypatch.setenv("POD_NAME", pod_name)
    else:
        monkeypatch.delenv("POD_NAME", raising=False)
    original = hive.request

    def unread(method: str, path: str, body: Any = None) -> Any:
        if path.endswith("/pods/missing"):
            raise RuntimeError("Kubernetes refused rollout request: 403")
        return original(method, path, body)

    hive.request = unread
    rollout.keep(hive, "hive", "worker", "2.17.1460")
    assert images == [""]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_a_kept_worker_carries_no_restamp_pause_marker() -> None:
    hive = Hive()
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is True
    paused = hive.writes[0][1]["metadata"]["annotations"]
    assert paused[rollout.RESTAMP_PAUSED_ANNOTATION] == "2.17.1460"
    assert rollout.RESTAMP_PAUSED_ANNOTATION not in hive.deployment["metadata"]["annotations"]
    assert hive.deployment["metadata"]["annotations"][REVISION] == "7"


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_an_unwritable_unpause_fails_the_sync_and_syncfail_unpauses_the_marked_worker() -> None:
    hive = Hive()
    hive.budget = 2
    with pytest.raises(RuntimeError, match="^Kubernetes refused rollout request: 503$"):
        rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE)
    assert hive.deployment["spec"]["paused"] is True
    hive.budget = None
    rollout.unpause_restamped(hive, "hive", "worker,")
    assert hive.deployment["spec"]["paused"] is False
    assert rollout.RESTAMP_PAUSED_ANNOTATION not in hive.deployment["metadata"]["annotations"]
    assert hive.created == []


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_syncfail_leaves_a_worker_paused_by_anyone_else_paused() -> None:
    hive = Hive()
    hive.deployment["spec"]["paused"] = True
    rollout.unpause_restamped(hive, "hive", "worker,absent")
    assert hive.writes == []
    assert hive.deployment["spec"]["paused"] is True


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_the_syncfail_hook_unpauses_restamped_workers_even_when_abandon_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    api = object()

    def unpause(*args: Any) -> None:
        calls.append(("unpause", *args))
        raise RuntimeError("Kubernetes refused rollout request: 500")

    monkeypatch.setattr(rollout, "Kubernetes", lambda: api)
    monkeypatch.setattr(rollout, "abandon", lambda *args: calls.append(("abandon", *args)))
    monkeypatch.setattr(rollout, "unpause_restamped", unpause)
    monkeypatch.setattr(
        sys, "argv", ["rollout", "abandon", "--owner", "hive/app", "--hive-namespace", "hive", "--deployment", "a,b"]
    )
    with pytest.raises(RuntimeError, match="^Kubernetes refused rollout request: 500$"):
        rollout.main()
    assert calls == [
        ("unpause", api, "hive", "a,b"),
        ("abandon", api, "default", "agentihooks-hive-rollout", "hive/app"),
    ]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_an_empty_deployment_list_restamps_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    hive = Hive()
    names: list[str] = []
    monkeypatch.setattr(rollout, "restamp", lambda api, namespace, name, release, image: names.append(name))
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(hive, "hive", ",worker,", "2.17.1460")
    assert names == ["worker"]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
@pytest.mark.parametrize("fault", [OSError("timed out"), RuntimeError("Kubernetes refused rollout request: 504")])
def test_a_pause_lost_after_it_was_applied_is_undone_before_the_sync(fault: Exception) -> None:
    hive = Hive()
    hive.lost = "/deployments/"
    hive.fault = fault
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is False
    assert hive.deployment["spec"]["paused"] is False
    assert rollout.RESTAMP_PAUSED_ANNOTATION not in hive.deployment["metadata"]["annotations"]
    assert len(hive.writes) == 2


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
@pytest.mark.parametrize("malformed", [False, True])
def test_syncfail_unpauses_every_marked_worker_before_raising_the_first_failure(malformed: bool) -> None:
    hive = Hive()
    hive.deployment["spec"]["paused"] = True
    hive.deployment["metadata"]["annotations"][rollout.RESTAMP_PAUSED_ANNOTATION] = "2.17.1459"
    original = hive.request

    def broken(method: str, path: str, body: Any = None) -> Any:
        if path.endswith("/deployments/first"):
            if malformed:
                return {"metadata": {"annotations": {rollout.RESTAMP_PAUSED_ANNOTATION: "2.17.1459"}}}
            raise OSError("connection reset")
        return original(method, path, body)

    hive.request = broken
    with pytest.raises(KeyError if malformed else OSError):
        rollout.unpause_restamped(hive, "hive", "first,worker")
    assert hive.deployment["spec"]["paused"] is False
    assert hive.created == []


class Reads:
    """Answer each GET with the next prepared object."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)

    def request(self, method: str, path: str, body: Any = None) -> Any:
        assert method == "GET"
        return self.answers.pop(0)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(rollout.time, "sleep", slept.append)
    return slept


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_paths_and_selectors_escape_every_name() -> None:
    assert rollout.apps_path("hive one", "deployments") == "/apis/apps/v1/namespaces/hive%20one/deployments"
    assert (
        rollout.apps_path("hive/one", "deployments", "a/b") == "/apis/apps/v1/namespaces/hive%2Fone/deployments/a%2Fb"
    )
    assert rollout.core_path("hive/one", "pods") == "/api/v1/namespaces/hive%2Fone/pods"
    assert rollout.core_path("hive/one", "pods", "a/b") == "/api/v1/namespaces/hive%2Fone/pods/a%2Fb"
    deployment = {"spec": {"selector": {"matchLabels": {"b/x": "1", "a": "2"}}}}
    assert rollout.selected(deployment) == "?labelSelector=a%3D2%2Cb%2Fx%3D1"


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_image_id_reads_only_the_named_container() -> None:
    assert rollout.image_id({}, "rollout") == ""
    assert rollout.image_id({"status": {"containerStatuses": [{"name": "other", "imageID": IMAGE}]}}, "rollout") == ""
    assert rollout.image_id({"status": {"containerStatuses": [{"name": "rollout"}]}}, "rollout") == ""
    assert (
        rollout.image_id({"status": {"containerStatuses": [{"name": "rollout", "imageID": IMAGE}]}}, "rollout") == IMAGE
    )


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_the_stamp_writers_create_the_annotations_they_need() -> None:
    deployment: dict[str, Any] = {"spec": {}, "metadata": {}}
    rollout.pause_for_restamp("2.17.1460")(deployment)
    assert deployment == {
        "spec": {"paused": True},
        "metadata": {"annotations": {rollout.RESTAMP_PAUSED_ANNOTATION: "2.17.1460"}},
    }
    item: dict[str, Any] = {"spec": {"template": {"metadata": {}}}}
    rollout.release_stamped("2.17.1460")(item)
    assert item == {"spec": {"template": {"metadata": {"annotations": {RELEASE: "2.17.1460"}}}}}
    unmarked: dict[str, Any] = {"spec": {"paused": True}, "metadata": {}}
    rollout.resumed_from_restamp("")(unmarked)
    assert unmarked == {"spec": {"paused": False}, "metadata": {}}


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_settled_reads_once_a_second_until_the_pause_is_observed(sleeps: list[float]) -> None:
    observed = {"metadata": {"generation": 5}, "status": {"observedGeneration": 5}}
    rollout.settled(Reads(observed), "/path", 1)
    assert sleeps == []
    rollout.settled(Reads(None, {"metadata": {"generation": 1}, "status": {}}, observed), "/path", 3)
    assert sleeps == [1, 1]
    with pytest.raises(TimeoutError, match="^the worker deployment never observed its pause$"):
        rollout.settled(Reads({"metadata": {"generation": 1}, "status": {}}), "/path", 1)
    assert sleeps == [1, 1, 1]


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_an_update_of_a_gone_object_names_it() -> None:
    path = "/apis/apps/v1/namespaces/hive/deployments/absent"
    with pytest.raises(RuntimeError, match=f"^{path} is gone$"):
        rollout.update(Hive(), path, rollout.pause_for_restamp("2.17.1460"))


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_a_read_failure_before_the_pause_gets_no_write() -> None:
    hive = Hive()
    original = hive.request

    def unreadable(method: str, path: str, body: Any = None) -> Any:
        if path.startswith("/api/v1/namespaces/hive/pods?"):
            raise RuntimeError("Kubernetes refused rollout request: 403")
        return original(method, path, body)

    hive.request = unreadable
    assert rollout.restamp(hive, "hive", "worker", "2.17.1460", IMAGE) is False
    assert hive.writes == []


@pytest.mark.feature("hive-release-restamp-keeps-current-worker")
def test_keep_names_each_kept_worker(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(rollout, "restamp", lambda api, namespace, name, release, image: name == "worker")
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(Hive(), "hive", "worker,second", "2.17.1460")
    assert capsys.readouterr().out == "hive worker worker already runs release 2.17.1460; kept without a restart\n"


def digest_posted_on_read(hive: Hive, posted_on: int | None) -> list[str]:
    """Make the hook pod post its rollout image digest only from read posted_on on, never when posted_on is None,
    the way the kubelet posts it some time after the container starts; return the reads of the hook pod."""
    reads: list[str] = []
    status = hive.hook["status"]["containerStatuses"][0]
    original = hive.request

    def late(method: str, path: str, body: Any = None) -> Any:
        if path.endswith("/pods/hook"):
            reads.append(path)
            status["imageID"] = IMAGE if posted_on is not None and len(reads) >= posted_on else ""
        return original(method, path, body)

    hive.request = late
    return reads


@pytest.mark.feature("hive-rollout-hook-waits-for-own-image")
def test_a_hook_whose_digest_is_posted_after_it_starts_keeps_its_worker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], sleeps: list[float]
) -> None:
    hive = Hive()
    reads = digest_posted_on_read(hive, 3)
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(hive, "hive", "worker", "2.17.1460")
    assert capsys.readouterr().out == "hive worker worker already runs release 2.17.1460; kept without a restart\n"
    assert (len(reads), sleeps) == (3, [1, 1])
    hive.apply(template("2.17.1460"))
    assert hive.created == []


@pytest.mark.feature("hive-rollout-hook-waits-for-own-image")
def test_a_hook_whose_digest_never_appears_reads_thirty_times_and_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], sleeps: list[float]
) -> None:
    hive = Hive()
    reads = digest_posted_on_read(hive, None)
    monkeypatch.setenv("POD_NAME", "hook")
    rollout.keep(hive, "hive", "worker", "2.17.1460")
    assert capsys.readouterr().out == "the rollout hook never read its own image digest; no hive worker kept\n"
    assert (len(reads), sleeps) == (30, [1] * 29)
    assert hive.writes == []


@pytest.mark.feature("hive-rollout-hook-waits-for-own-image")
@pytest.mark.parametrize("pod_name", ["", "missing"])
def test_an_unnamed_or_unreadable_hook_pod_is_read_at_most_once_without_waiting(
    monkeypatch: pytest.MonkeyPatch, sleeps: list[float], pod_name: str
) -> None:
    hive = Hive()
    reads: list[str] = []
    original = hive.request

    def refused(method: str, path: str, body: Any = None) -> Any:
        if path.endswith("/pods/missing"):
            reads.append(path)
            raise RuntimeError("Kubernetes refused rollout request: 403")
        return original(method, path, body)

    hive.request = refused
    monkeypatch.setenv("POD_NAME", pod_name)
    assert rollout.own_image(hive, "hive") == ""
    assert (len(reads), sleeps) == (int(bool(pod_name)), [])
