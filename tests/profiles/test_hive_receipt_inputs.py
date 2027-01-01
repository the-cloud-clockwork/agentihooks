import base64
import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_prepush import hive_profiles


def identity() -> dict[str, Any]:
    return {
        "hive-one": {
            "chart": "oci://registry/chart",
            "version": "pinned",
            "values": [{"path": "k8s/hive.yaml", "sha256": "image-values"}],
        }
    }


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize(
    "change",
    ["unrelated-revision", "chart", "version", "image-values", "new-hive", "tree", "missing-image", "missing-inputs"],
)
def test_receipt_identity_tracks_only_the_checked_hive_inputs(change: str) -> None:
    current = identity()
    receipt = {
        "tree": "candidate",
        "antoncore": "old-revision",
        "inputs": copy.deepcopy(current),
        "hives": {"hive-one": ["worker@sha256:pinned"]},
    }
    tree = "candidate"
    if change in {"chart", "version"}:
        current["hive-one"][change] = "changed"
    elif change == "image-values":
        current["hive-one"]["values"][0]["sha256"] = "new-image"
    elif change == "new-hive":
        current["hive-two"] = copy.deepcopy(current["hive-one"])
    elif change == "tree":
        tree = "another-tree"
    elif change == "missing-image":
        receipt["hives"] = {"hive-one": []}
    elif change == "missing-inputs":
        receipt.pop("inputs")
    assert hive_profiles.matches(receipt, tree, current) is (change == "unrelated-revision")


@pytest.mark.feature("hive-profile-compatibility")
def test_current_inputs_are_read_at_one_revision_and_include_image_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_prepush import hive_pins

    value = b"hiveOnly: true\nworkers:\n  replicas: 1\n  image: {digest: 'sha256:worker'}\n"
    app = {
        "metadata": {"name": "hive-one"},
        "spec": {
            "sources": [
                {
                    "chart": "agentihooks-swarm",
                    "repoURL": "registry",
                    "targetRevision": "pinned",
                    "helm": {"valueFiles": ["$values/k8s/hive.yaml"]},
                }
            ]
        },
    }
    files = {"k8s/argocd/apps/hive.yaml": yaml.safe_dump(app).encode(), "k8s/hive.yaml": value}

    def command(_root: Path, *args: str) -> str:
        endpoint = args[2]
        assert endpoint.endswith("?ref=current-revision")
        path = endpoint.split("/contents/", 1)[1].split("?", 1)[0]
        if path == "k8s/argocd/apps":
            return json.dumps([{"path": "k8s/argocd/apps/hive.yaml", "type": "file"}])
        return json.dumps({"encoding": "base64", "content": base64.b64encode(files[path]).decode()})

    monkeypatch.setattr(hive_pins, "command", command)
    assert hive_pins.current(tmp_path, "current-revision") == {
        "hive-one": {
            "chart": "oci://registry/agentihooks-swarm",
            "version": "pinned",
            "values": [{"path": "k8s/hive.yaml", "sha256": hashlib.sha256(value).hexdigest()}],
        }
    }


@pytest.mark.feature("hive-profile-compatibility")
def test_unreadable_current_inputs_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_prepush import hive_pins

    monkeypatch.setattr(hive_pins, "command", lambda *_args: "[]")
    with pytest.raises(ValueError, match="no pinned hive"):
        hive_pins.current(tmp_path, "revision")
