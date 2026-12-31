"""Live check that the throwaway hub of the image cycle bounds the memory of every container, mounts no account token in
its servers and gives its workstation an account of its own."""

from typing import Any

MANIFEST = "deploy/worker/cycle/hub.yaml"


def bounded() -> bool:
    """Whether the shipped manifest holds all three."""
    import yaml

    from scripts.feature_checks import shipped_file

    docs: list[dict[str, Any]] = [doc for doc in yaml.safe_load_all(shipped_file.text(MANIFEST)) if doc]

    def kind(name: str) -> list[dict[str, Any]]:
        return [doc for doc in docs if doc["kind"] == name]

    servers = [doc["spec"]["template"]["spec"] for doc in kind("Deployment")]
    stations = [doc["spec"] for doc in kind("Pod")]
    accounts = {doc["metadata"]["name"] for doc in kind("ServiceAccount")}
    bound = {subject["name"] for doc in kind("ClusterRoleBinding") for subject in doc["subjects"]}
    containers = [one for pod in (*servers, *stations) for one in pod["containers"]]
    return (
        bool(servers and stations and accounts)
        and all("memory" in one.get("resources", {}).get("limits", {}) for one in containers)
        and all(pod.get("automountServiceAccountToken") is False for pod in servers)
        and {pod.get("serviceAccountName") for pod in stations} == accounts == bound
    )
