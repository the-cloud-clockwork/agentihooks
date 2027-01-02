from collections.abc import Mapping
from unittest.mock import Mock, patch

from scripts.hive import auth, create_github, remove


def holds() -> bool:
    own = {
        "k8s/argocd/apps/hive-jr63.yaml": b"application",
        "k8s/values-overlays/hive-jr63/values.yaml": b"values",
        "k8s/values-overlays/hive-jr63/chart-version.txt": b"3.4.5",
        "k8s/values-overlays/hive-jr63/nested/extra": b"extra settings",
        "k8s/manifests/hive-jr63/hive.yaml": b"manifest",
        "k8s/manifests/hive-jr63/nested/extra": b"extra manifest",
    }
    kept = {path.replace("hive-jr63", "hive-jr630"): content + b"neighbour" for path, content in own.items()}
    kept.update({path.replace("hive-jr63", "hive-jr64"): content for path, content in own.items()})
    checkout = {**own, **kept}
    deleted: set[str] = set()

    def apply_change(
        run: create_github.Run, repo: str, base: str, branch: str, files: Mapping[str, str | None], message: str
    ) -> str:
        for path, content in files.items():
            if content is not None:
                raise ValueError("removal wrote a file")
            deleted.add(path)
            del checkout[path]
        return "https://example.invalid/removal"

    run = Mock(side_effect=RuntimeError("the isolated check must never run a command"))
    template = "#@ file: k8s/argocd/apps/${name}.yaml\n#@ file: k8s/values-overlays/${name}/values.yaml"
    with (
        patch.object(create_github, "read", return_value=template),
        patch.object(create_github, "gh", return_value="\n".join(checkout)),
        patch.object(create_github, "open_pr", side_effect=apply_change),
        patch.object(create_github, "merge", return_value=True),
    ):
        remove.unmanifest(remove.Plan("probe", "hive-jr63", "unused"), run)
    if deleted != set(own) or checkout != kept:
        return False
    for name in ("", "../hive-jr63", "hive-jr63/", "hive-jr63\n"):
        try:
            remove.unmanifest(remove.Plan("probe", name, "unused"), run)
        except auth.HiveError:
            continue
        return False
    return not run.called and remove.STEPS[0][0] == "drain"
