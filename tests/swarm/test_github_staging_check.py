"""The fresh session check of the GitHub read cache answers no once two threads share a staging file or one is left."""

import os
from collections.abc import Callable
from pathlib import Path
from threading import Barrier, get_ident

import pytest

from scripts.feature_checks import github_reads_staging
from scripts.swarm import fresh_proof, github_reads

pytestmark = pytest.mark.unit

TURNS = Barrier(2, timeout=10)


def shared(path: Path, data: bytes, mode: int) -> None:
    staged = path.with_name(f"{path.name}.{os.getpid()}")
    staged.write_bytes(data)
    os.replace(staged, path)


def left_behind(path: Path, data: bytes, mode: int) -> None:
    staged = path.with_name(f"{path.name}.{get_ident()}")
    staged.write_bytes(data)
    staged.with_suffix(".left").write_bytes(data)
    os.replace(staged, path)


def torn(staged: Path, data: bytes) -> None:
    """Two threads open one file, the long body goes in first and the short one over its start."""
    short = len(data) < 1_000
    with staged.open("wb", buffering=0) as file:
        TURNS.wait()
        if short:
            TURNS.wait()
        file.write(data)
        if not short:
            TURNS.wait()
        TURNS.wait()


def shared_torn(path: Path, data: bytes, mode: int) -> None:
    staged = path.with_name(f"{path.name}.{os.getpid()}")
    torn(staged, data)
    os.replace(staged, path)


def left_torn(path: Path, data: bytes, mode: int) -> None:
    staged = path.with_name(f"{path.name}.{get_ident()}")
    staged.write_bytes(data)
    torn(staged.with_suffix(".left"), data)
    os.replace(staged, path)


@pytest.mark.feature("github-reads-staging-per-write")
@pytest.mark.parametrize("broken", [shared, left_behind, shared_torn, left_torn])
def test_the_registered_check_fails_once_a_staging_file_is_shared_or_left(
    monkeypatch: pytest.MonkeyPatch, broken: Callable[[Path, bytes, int], None]
) -> None:
    check = fresh_proof.CHECKS["github-reads-own-staging"]
    assert check is github_reads_staging.whole
    assert check() is True
    monkeypatch.setattr(github_reads, "atomic_write", broken)
    assert check() is False
