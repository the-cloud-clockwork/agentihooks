from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.hive import auth, create_github, create_render, remove


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.feature("hive-remove-leaves-no-file")
@pytest.mark.parametrize("release", ["hive-jr63", "gpu-1", "swarm-hive-003"])
@pytest.mark.parametrize("renamed", [False, True])
def test_removal_deletes_every_hive_file_and_keeps_neighbour_bytes(tmp_path: Path, release: str, renamed: bool) -> None:
    tmp_path = tmp_path / "checkout"
    tmp_path.mkdir()
    own = {
        f"k8s/argocd/apps/{release}.yaml": b"application\n",
        f"k8s/values-overlays/{release}/values.yaml": b"values\n",
        f"k8s/values-overlays/{release}/chart-version.txt": b"3.4.5\n",
        f"k8s/values-overlays/{release}/nested/extra.bin": bytes(range(256)),
        f"k8s/manifests/{release}/hive.yaml": b"hive\n",
        f"k8s/manifests/{release}/nested/extra.yaml": b"extra\n",
    }
    kept = {
        str(path).replace(release, neighbour): payload + b"neighbour"
        for neighbour in (f"{release}0", f"{release}-old", "hive-jr64")
        for path, payload in own.items()
    }
    kept["k8s/values-overlays/unrelated.yaml"] = b"untouched\x00\xff"
    for relative, payload in {**own, **kept}.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    template = "\n".join(
        create_render.FILE_MARK + path.replace(release, "${name}")
        for path in own
        if path.endswith(("/values.yaml", "/hive.yaml", f"/{release}.yaml"))
    )
    deleted: dict[str, str | None] = {}

    def apply_change(
        run: create_github.Run, repo: str, base: str, branch: str, files: dict[str, str | None], message: str
    ) -> str:
        deleted.update(files)
        for relative, content in files.items():
            assert content is None
            path = tmp_path / relative
            path.unlink()
            parent = path.parent
            while parent != tmp_path and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
        return "https://example.invalid/removal"

    plan = remove.Plan("member", "hive-zzzz" if renamed else release, "unused", made_as=release if renamed else "")
    with (
        patch.object(create_github, "read", return_value=template),
        patch.object(create_github, "gh", return_value="\n".join(_snapshot(tmp_path))),
        patch.object(create_github, "open_pr", side_effect=apply_change),
        patch.object(create_github, "merge", return_value=True),
    ):
        remove.unmanifest(plan, Mock())

    assert set(deleted) == set(own)
    assert not (tmp_path / f"k8s/values-overlays/{release}").exists()
    assert not (tmp_path / f"k8s/manifests/{release}").exists()
    assert _snapshot(tmp_path) == kept


@pytest.mark.feature("hive-remove-leaves-no-file")
@pytest.mark.parametrize("name", ["", "../hive-jr63", "hive-jr63/", "hive-jr63/extra", ".", "*", "hive-jr63\n"])
def test_removal_refuses_empty_or_malformed_names_before_reading_the_checkout(name: str) -> None:
    transport = Mock(side_effect=AssertionError("invalid names must never reach GitHub"))
    with patch.object(create_github, "gh", transport), pytest.raises(auth.HiveError, match="name"):
        remove.unmanifest(remove.Plan("member", name, "unused"), Mock())
    transport.assert_not_called()


@pytest.mark.feature("hive-remove-leaves-no-file")
def test_fresh_check_passes_and_rejects_lost_cleanup_or_name_validation() -> None:
    from scripts.feature_checks import hive_remove_leaves_no_file

    assert hive_remove_leaves_no_file.holds()
    with patch.object(remove, "unmanifest", return_value=[]):
        assert not hive_remove_leaves_no_file.holds()
    original = remove.unmanifest

    def without_validation(plan: remove.Plan, run: create_github.Run) -> list[str]:
        return original(plan, run) if plan.release else []

    with patch.object(remove, "unmanifest", side_effect=without_validation):
        assert not hive_remove_leaves_no_file.holds()
