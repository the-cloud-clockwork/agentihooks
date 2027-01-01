import base64
import hashlib
import json
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, cast
from urllib.parse import quote

import yaml

CORE = "the-cloud-clockwork/antoncore"


def command(root: Path, *args: str) -> str:
    return subprocess.run(args, cwd=root, capture_output=True, text=True, check=True, timeout=30).stdout.strip()


def read(root: Path, revision: str, path: str) -> bytes:
    response = json.loads(command(root, "gh", "api", f"repos/{CORE}/contents/{quote(path)}?ref={revision}"))
    if response.get("encoding") != "base64":
        raise ValueError(f"cannot read hive input {path}")
    return base64.b64decode(response["content"])


def values(root: Path, revision: str, source: dict[str, Any]) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    files: list[dict[str, str]] = []
    layers: list[dict[str, Any]] = []
    for name in source.get("helm", {}).get("valueFiles", []):
        path = PurePosixPath(str(name).removeprefix("$values/"))
        if path.is_absolute() or ".." in path.parts or "$" in str(path):
            raise ValueError(f"hive values are outside antoncore: {name}")
        data = read(root, revision, str(path))
        files.append({"path": str(path), "sha256": hashlib.sha256(data).hexdigest()})
        layers.append(cast(dict[str, Any], yaml.safe_load(data) or {}))
    return files, layers


def active(name: str, layers: list[dict[str, Any]]) -> bool:
    workers: dict[str, Any] = {}
    for layer in layers:
        workers.update(layer.get("workers", {}))
    if workers.get("replicas") == 0 and not workers.get("hives"):
        return False
    return "hive" in name or any(
        layer.get("hiveOnly") or layer.get("workers", {}).get("replicas", 0) or layer.get("workers", {}).get("hives")
        for layer in layers
    )


def current(root: Path, revision: str) -> dict[str, Any]:
    entries = json.loads(command(root, "gh", "api", f"repos/{CORE}/contents/k8s/argocd/apps?ref={revision}"))
    found: dict[str, Any] = {}
    for entry in entries:
        if entry.get("type") != "file" or not entry["path"].endswith(".yaml"):
            continue
        app = cast(dict[str, Any], yaml.safe_load(read(root, revision, entry["path"])) or {})
        for source in app.get("spec", {}).get("sources", []):
            if source.get("chart") != "agentihooks-swarm":
                continue
            files, layers = values(root, revision, source)
            name = str(app["metadata"]["name"])
            if active(name, layers):
                found[name] = {
                    "chart": f"oci://{source['repoURL']}/{source['chart']}",
                    "version": source["targetRevision"],
                    "values": files,
                }
    if not found:
        raise ValueError("antoncore names no pinned hive charts")
    return found
