from __future__ import annotations

import importlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest


def observer() -> Any:
    return importlib.import_module("hooks.lifecycle.owned_unix")


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize(
    ("peers", "other", "expected"),
    [
        ({101: 102, 102: 101}, None, {"101", "102"}),
        ({101: 201, 201: 101}, None, set()),
        ({101: 102, 102: 101}, "101", set()),
        ({101: 102}, None, set()),
        ({}, None, set()),
        (None, None, None),
    ],
)
def test_only_reciprocal_private_unix_pairs_can_be_removed_from_unknown_sockets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    peers: dict[int, int] | None,
    other: str | None,
    expected: set[str] | None,
) -> None:
    api = observer()
    target = tmp_path / "101" / "fd"
    target.mkdir(parents=True)
    for fd, inode in enumerate((101, 102, 301)):
        (target / str(fd)).symlink_to(f"socket:[{inode}]")
    holder = tmp_path / "202" / "fd"
    holder.mkdir(parents=True)
    if other:
        (holder / "0").symlink_to(f"socket:[{other}]")
    monkeypatch.setattr(api, "peer_inodes", lambda: peers)
    assert api.internal_sockets(101, {"101", "102", "301"}, tmp_path) == expected


@pytest.mark.feature("owned-resource-provenance")
def test_unreadable_descriptor_holder_prevents_proving_a_private_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = observer()
    target = tmp_path / "101" / "fd"
    target.mkdir(parents=True)
    (target / "0").symlink_to("socket:[101]")
    (target / "1").symlink_to("socket:[102]")
    hidden = tmp_path / "202" / "fd"
    hidden.mkdir(parents=True)
    original = Path.iterdir

    def descriptors(path: Path) -> Iterator[Path]:
        if path == hidden:
            raise PermissionError("descriptor holder is not observable")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", descriptors)
    monkeypatch.setattr(api, "peer_inodes", lambda: {101: 102, 102: 101})
    assert api.internal_sockets(101, {"101", "102"}, tmp_path) is None


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs Linux process descriptors")
def test_scanning_the_observers_own_descriptors_keeps_a_complete_private_pair_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = observer()
    target_pid = 1 if os.getpid() != 1 else 2
    target = tmp_path / str(target_pid) / "fd"
    target.mkdir(parents=True)
    inodes = {str(2**32 + 1), str(2**32 + 2)}
    for fd, inode in enumerate(sorted(inodes)):
        (target / str(fd)).symlink_to(f"socket:[{inode}]")
    own = tmp_path / str(os.getpid())
    own.mkdir()
    (own / "fd").symlink_to(Path("/proc") / str(os.getpid()) / "fd", target_is_directory=True)
    monkeypatch.setattr(api, "peer_inodes", lambda: {2**32 + 1: 2**32 + 2, 2**32 + 2: 2**32 + 1})
    assert api.internal_sockets(target_pid, inodes, tmp_path) == inodes
