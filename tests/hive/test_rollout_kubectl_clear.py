import json
import subprocess
import sys
from typing import Any

import pytest

from scripts.hive import rollout


@pytest.mark.feature("hive-rollout-clear-off-cluster")
@pytest.mark.parametrize("cluster", [False, True])
def test_clear_uses_the_available_cluster_transport(monkeypatch: pytest.MonkeyPatch, cluster: bool) -> None:
    from scripts.swarm_v2.kubernetes.client import KubeHttp

    lease = {
        "metadata": {"name": "shared", "resourceVersion": "7", "annotations": {rollout.RELEASE_FAILED_ANNOTATION: "1"}},
        "spec": {"holderIdentity": "hive/first"},
    }
    calls: list[tuple[str, str, Any]] = []

    def send(method: str, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
        calls.append((method, path, json.loads(json.dumps(body))))
        return 200, json.loads(json.dumps(lease if body is None else body))

    class Http:
        def send(self, method: str, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
            return send(method, path, body)

    def connect(environ: Any) -> Http:
        assert cluster
        return Http()

    def kubectl(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert not cluster
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["timeout"] == 15
        assert kwargs["check"] is False
        verb = "replace" if calls else "get"
        assert argv == [
            "kubectl",
            verb,
            "--raw",
            "/apis/coordination.k8s.io/v1/namespaces/rolls/leases/shared",
            "--request-timeout=10s",
            *(["-f", "-"] if calls else []),
        ]
        payload = kwargs.get("input")
        _, answer = send("PUT" if calls else "GET", argv[3], json.loads(payload) if payload else None)
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

    if cluster:
        monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "cluster")
    else:
        monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setattr(KubeHttp, "in_cluster", connect)
    monkeypatch.setattr(subprocess, "run", kubectl)
    monkeypatch.setattr(
        sys, "argv", ["rollout", "clear", "--namespace", "rolls", "--name", "shared", "--owner", "hive/first"]
    )
    rollout.main()
    assert [call[:2] for call in calls] == [
        ("GET", "/apis/coordination.k8s.io/v1/namespaces/rolls/leases/shared"),
        ("PUT", "/apis/coordination.k8s.io/v1/namespaces/rolls/leases/shared"),
    ]
    assert calls[1][2] == {
        "metadata": {"name": "shared", "resourceVersion": "7", "annotations": {}},
        "spec": {"holderIdentity": ""},
    }


@pytest.mark.feature("hive-rollout-clear-off-cluster")
@pytest.mark.parametrize("status", ["NotFound", "Conflict", "Forbidden", "unreachable"])
def test_off_cluster_clear_preserves_api_failures(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    calls = []

    def refused(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", f"Error from server ({status}): refused")

    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setattr(subprocess, "run", refused)
    monkeypatch.setattr(sys, "argv", ["rollout", "clear", "--owner", "first"])
    if status == "NotFound":
        rollout.main()
    else:
        with pytest.raises(rollout.Conflict if status == "Conflict" else RuntimeError) as failure:
            rollout.main()
        if status != "Conflict":
            assert str(failure.value) == "kubectl refused rollout request"
    assert len(calls) == (3 if status == "Conflict" else 1)


@pytest.mark.feature("hive-rollout-clear-off-cluster")
@pytest.mark.parametrize("status", ["NotFound", "Conflict", "Forbidden", "unreachable"])
def test_off_cluster_clear_never_hides_a_failed_write(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    calls: list[list[str]] = []
    lease = {
        "metadata": {"resourceVersion": "9", "annotations": {rollout.RELEASE_FAILED_ANNOTATION: "1"}},
        "spec": {"holderIdentity": "first"},
    }

    def request(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[1] == "get":
            return subprocess.CompletedProcess(argv, 0, json.dumps(lease), "")
        assert json.loads(kwargs["input"])["metadata"]["resourceVersion"] == "9"
        return subprocess.CompletedProcess(argv, 1, "", f"Error from server ({status}): refused")

    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setattr(subprocess, "run", request)
    monkeypatch.setattr(sys, "argv", ["rollout", "clear", "--owner", "first"])
    with pytest.raises(rollout.Conflict if status == "Conflict" else RuntimeError):
        rollout.main()
    assert [call[1] for call in calls] == ["get", "replace"] * (3 if status == "Conflict" else 1)


@pytest.mark.feature("hive-rollout-clear-off-cluster")
@pytest.mark.parametrize("owner,marked", [("second", True), ("first", False), ("", True)])
def test_off_cluster_clear_keeps_the_owner_and_stuck_guards(
    monkeypatch: pytest.MonkeyPatch, owner: str, marked: bool
) -> None:
    calls: list[list[str]] = []
    lease = {
        "metadata": {"annotations": {rollout.RELEASE_FAILED_ANNOTATION: "1"} if marked else {}},
        "spec": {"holderIdentity": owner},
    }

    def request(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(lease), "")

    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setattr(subprocess, "run", request)
    monkeypatch.setattr(sys, "argv", ["rollout", "clear", "--owner", "first"])
    with pytest.raises(RuntimeError, match="refusing to clear"):
        rollout.main()
    assert [call[1] for call in calls] == ["get"]


@pytest.mark.feature("hive-rollout-clear-off-cluster")
def test_kubectl_transport_returns_a_decoded_success(monkeypatch: pytest.MonkeyPatch) -> None:
    lease = {"metadata": {"resourceVersion": "7"}, "spec": {"holderIdentity": "first"}}
    calls: list[list[str]] = []

    def request(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        assert kwargs["input"] is None
        return subprocess.CompletedProcess(argv, 0, json.dumps(lease), "")

    monkeypatch.setattr(subprocess, "run", request)
    assert rollout.kubectl_send("GET", "/lease") == (200, lease)
    assert calls == [["kubectl", "get", "--raw", "/lease", "--request-timeout=10s"]]
