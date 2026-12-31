from __future__ import annotations

import importlib
import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from functools import partial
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
    original = os.scandir

    def descriptors(path: Path) -> AbstractContextManager[Iterator[os.DirEntry[str]]]:
        if path == hidden:
            raise PermissionError("descriptor holder is not observable")
        return original(path)

    monkeypatch.setattr(os, "scandir", descriptors)
    monkeypatch.setattr(api, "peer_inodes", lambda: {101: 102, 102: 101})
    assert api.internal_sockets(101, {"101", "102"}, tmp_path) is None


@pytest.mark.feature("owned-resource-provenance")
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


PAIR = {"101", "102"}
OTHER_USER = "0 0 0 0"
SAME_USER = "1000 1000 1000 1000"
KERNEL_THREAD = 0x00200000


def report(folder: Path, uids: str, start: int, state: str = "S", threads: int = 1, flags: int = 0) -> None:
    folder.mkdir(exist_ok=True)
    fields = [state, "1", "0", "0", "0", "0", str(flags), *["0"] * 10, str(threads), "0", str(start), "0"]
    (folder / "stat").write_text(f"{folder.name} (a (named) helper) {' '.join(fields)}\n")
    (folder / "status").write_text(f"Name:\ta (named) helper\nUid:\t{uids}\n")


def paired_server(proc: Path, monkeypatch: pytest.MonkeyPatch, second: int = os.O_RDWR | os.O_CLOEXEC) -> None:
    server = proc / "101"
    for folder in ("fd", "fdinfo"):
        (server / folder).mkdir(parents=True)
    for fd, (inode, flags) in enumerate(((101, os.O_RDWR | os.O_CLOEXEC), (102, second))):
        (server / "fd" / str(fd)).symlink_to(f"socket:[{inode}]")
        (server / "fdinfo" / str(fd)).write_text(f"pos:\t0\nflags:\t0{flags:o}\nmnt_id:\t12\n")
    report(server, SAME_USER, 500)
    monkeypatch.setattr(observer(), "peer_inodes", lambda: {101: 102, 102: 101})


def refuse(
    monkeypatch: pytest.MonkeyPatch, hidden: Path, error: OSError, before: Callable[[], object] = lambda: None
) -> None:
    original = os.scandir

    def descriptors(path: Path) -> AbstractContextManager[Iterator[os.DirEntry[str]]]:
        if path == hidden / "fd":
            before()
            raise error
        return original(path)

    monkeypatch.setattr(os, "scandir", descriptors)


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize(
    ("holder", "second", "expected"),
    [
        pytest.param({"uids": OTHER_USER, "start": 499}, os.O_CLOEXEC, PAIR, id="another user older than the server"),
        pytest.param({"uids": OTHER_USER, "start": 500}, os.O_CLOEXEC, None, id="another user as old as the server"),
        pytest.param({"uids": OTHER_USER, "start": 501}, os.O_CLOEXEC, None, id="another user the server may start"),
        pytest.param({"uids": OTHER_USER, "start": 499}, 0, None, id="a pair the server may have inherited"),
        pytest.param({"uids": SAME_USER, "start": 499}, os.O_CLOEXEC, PAIR, id="the same user older than the server"),
        pytest.param({"uids": "1000 0 0 0", "start": 499}, os.O_CLOEXEC, PAIR, id="the same user behind another"),
        pytest.param({"uids": SAME_USER, "start": 500}, os.O_CLOEXEC, None, id="the same user as old as the server"),
        pytest.param({"uids": SAME_USER, "start": 501}, os.O_CLOEXEC, None, id="the same user the server may start"),
        pytest.param({"uids": SAME_USER, "start": 499}, 0, None, id="the same user beside an inherited pair"),
        pytest.param({"uids": SAME_USER, "start": 501, "state": "Z"}, os.O_CLOEXEC, PAIR, id="a zombie"),
        pytest.param(
            {"uids": SAME_USER, "start": 501, "state": "Z", "threads": 2},
            os.O_CLOEXEC,
            None,
            id="an ended leader with live threads",
        ),
        pytest.param(
            {"uids": OTHER_USER, "start": 501, "flags": KERNEL_THREAD}, os.O_CLOEXEC, PAIR, id="a kernel thread"
        ),
    ],
)
def test_only_an_unreadable_process_that_cannot_hold_the_pair_leaves_it_private(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    holder: dict[str, Any],
    second: int,
    expected: set[str] | None,
) -> None:
    paired_server(tmp_path, monkeypatch, second)
    report(tmp_path / "202", **holder)
    refuse(monkeypatch, tmp_path / "202", PermissionError("descriptor holder is not observable"))
    assert observer().internal_sockets(101, PAIR, tmp_path) == expected


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("error", [FileNotFoundError, ProcessLookupError, PermissionError])
@pytest.mark.parametrize("vanished", [True, False])
def test_a_process_that_vanished_while_it_was_read_holds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[OSError], vanished: bool
) -> None:
    paired_server(tmp_path, monkeypatch)
    hidden = tmp_path / "202"
    report(hidden, SAME_USER, 501)
    before = partial(hidden.rename, tmp_path / "ended") if vanished else lambda: None
    refuse(monkeypatch, hidden, error("gone"), before)
    assert observer().internal_sockets(101, PAIR, tmp_path) == (PAIR if vanished else None)


@pytest.mark.feature("owned-resource-provenance")
def test_a_child_left_behind_by_a_vanished_process_is_still_seen_as_a_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paired_server(tmp_path, monkeypatch)
    hidden = tmp_path / "202"
    report(hidden, SAME_USER, 501)

    def hand_over() -> None:
        hidden.rename(tmp_path / "ended")
        (tmp_path / "303" / "fd").mkdir(parents=True)
        (tmp_path / "303" / "fd" / "0").symlink_to("socket:[101]")

    refuse(monkeypatch, hidden, FileNotFoundError("gone"), hand_over)
    assert observer().internal_sockets(101, PAIR, tmp_path) == set()


@pytest.mark.feature("owned-resource-provenance")
def test_a_readable_holder_keeps_the_pair_shared_beside_an_unreadable_process_of_another_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paired_server(tmp_path, monkeypatch)
    report(tmp_path / "202", OTHER_USER, 499)
    (tmp_path / "303" / "fd").mkdir(parents=True)
    (tmp_path / "303" / "fd" / "0").symlink_to("socket:[101]")
    refuse(monkeypatch, tmp_path / "202", PermissionError("descriptor holder is not observable"))
    assert observer().internal_sockets(101, PAIR, tmp_path) == set()
