"""Stand-ins for ArgoCD and External Secrets of the hive cycle proof, run beside the kind cluster: the applications of
the stand-in GitOps repository become the cluster's state, and every ExternalSecret becomes its Secret."""

import base64
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

CHART = "deploy/helm/agentihooks-swarm"
WORKSTATION = ("-n", "workstation", "workstation")
POLL_S = 2
LIFE_S = 1800
FILES = """import json
from pathlib import Path
repo = Path.home() / "gitops/repo"
print(json.dumps({str(one.relative_to(repo)): one.read_text() for one in repo.rglob("k8s/**/*") if one.is_file()}))
"""


def note(text: str) -> None:
    """Print one stamped line."""
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {text}", flush=True)


def call(argv: list[str], given: bytes | None = None) -> bytes:
    """Run a command and return what it printed, raising with what it said when it fails."""
    done = subprocess.run(argv, input=given, capture_output=True)
    if done.returncode:
        raise RuntimeError(f"{' '.join(argv[:4])}: {done.stderr.decode().strip()[-600:]}")
    return done.stdout


def record(path: str) -> dict[str, Any]:
    """One OpenBao record."""
    bao = ["kubectl", "-n", "agentihooks-swarm", "exec", "deployment/openbao", "--", "bao"]
    found = json.loads(call([*bao, "kv", "get", "-mount=secret", "-format=json", path]))
    return dict(found["data"]["data"])


def secret(external: dict[str, Any]) -> dict[str, Any]:
    """The Secret an ExternalSecret asks for."""
    spec, held = external["spec"], dict[str, Any]()
    for source in spec.get("dataFrom", []):
        held.update(record(source["extract"]["key"]))
    for entry in spec.get("data", []):
        held[entry["secretKey"]] = record(entry["remoteRef"]["key"])[entry["remoteRef"]["property"]]
    plain = {name: value if isinstance(value, str) else json.dumps(value) for name, value in held.items()}
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": spec["target"]["name"], "namespace": external["metadata"]["namespace"]},
        "data": {name: base64.b64encode(value.encode()).decode() for name, value in plain.items()},
    }


class Cluster:
    """What the stand-ins applied so far."""

    def __init__(self) -> None:
        self.secrets: dict[tuple[str, str], str] = {}
        self.applied: dict[str, str] = {}
        self.leaving: set[str] = set()

    def sync_secrets(self) -> None:
        """Write every Secret whose record changed."""
        listed = json.loads(call(["kubectl", "get", "externalsecrets", "-A", "-o", "json"]))["items"]
        for external in listed:
            key = (external["metadata"]["namespace"], external["metadata"]["name"])
            wanted = json.dumps(secret(external), sort_keys=True)
            if self.secrets.get(key) != wanted:
                call(["kubectl", "apply", "-f", "-"], wanted.encode())
                self.secrets[key] = wanted
                note(f"external secrets stand in: wrote the Secret {key[0]}/{key[1]}")

    def sync_applications(self, tree: Path) -> None:
        """Apply every application of the repository and delete the namespace of each that left it."""
        found = {path.stem: path for path in tree.glob("k8s/argocd/apps/*.yaml")}
        for name, path in found.items():
            values = tree / "k8s/values-overlays" / name / "values.yaml"
            manifests = sorted((tree / "k8s/manifests" / name).glob("*.yaml"), key=lambda one: one.stem != "namespace")
            wanted = "\n---\n".join(one.read_text() for one in [path, values, *manifests])
            if self.applied.get(name) == wanted:
                continue
            helm = yaml.safe_load(path.read_text())["spec"]["sources"][0]["helm"]
            for manifest in manifests:
                call(["kubectl", "apply", "-f", str(manifest)])
            rendered = call(["helm", "template", helm["releaseName"], CHART, "-n", name, "-f", str(values)])
            call(["kubectl", "apply", "-n", name, "-f", "-"], rendered)
            self.applied[name] = wanted
            note(f"argocd stand in: applied the application {name}")
        for name in set(self.applied) - set(found):
            call(["kubectl", "delete", "namespace", name, "--wait=false"])
            del self.applied[name]
            self.leaving.add(name)
            note(f"argocd stand in: the application {name} left the repository, deleting its namespace")
        for name in sorted(self.leaving):
            if not call(["kubectl", "get", "namespace", name, "--ignore-not-found", "-o", "name"]):
                self.leaving.discard(name)
                note(f"argocd stand in: the namespace {name} is gone")


def repository(folder: Path) -> bool:
    """Copy the stand-in repository out of the workstation, false while it has none."""
    held = json.loads(call(["kubectl", "exec", *WORKSTATION, "--", "python3", "-c", FILES]))
    for name, text in held.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return bool(held)


def main() -> int:
    """Sync until the proof ends this process, at most as long as its job may run."""
    cluster, told, ends = Cluster(), "", time.monotonic() + LIFE_S
    while time.monotonic() < ends:
        try:
            with tempfile.TemporaryDirectory() as folder:
                if repository(Path(folder)):
                    cluster.sync_applications(Path(folder))
            cluster.sync_secrets()
        except (RuntimeError, KeyError, ValueError, OSError) as error:
            if told != (told := f"{type(error).__name__}: {error}"):
                note(f"stand in waits: {told}")
        time.sleep(POLL_S)
    return 1


if __name__ == "__main__":
    sys.exit(main())
