"""The Semgrep registry packs the node cache warmer keeps for the lab's scan without network."""

import hashlib
import io
import os
import time
from collections.abc import Callable
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.ci_lab import rule_packs
from scripts.feature_checks import lab_rule_packs
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
NOW = 1_000_000.0


def pack(name: str, version: int = 1) -> bytes:
    return f"rules:\n- id: {name}.{version}\n".encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dated(folder: Path, seconds: float) -> None:
    for path in folder.iterdir():
        os.utime(path, (seconds, seconds))


def held(folder: Path, name: str) -> bytes:
    return (folder / f"{(folder / name).read_text().strip()}.yml").read_bytes()


@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_each_pack_is_kept_under_its_sum_and_found_by_its_name(tmp_path: Path) -> None:
    folder = tmp_path / "semgrep"
    assert rule_packs.refresh(folder, pack, NOW) == []
    for name in ("ci", "secrets", "python"):
        assert (folder / name).read_text() == f"{digest(pack(name))}\n"
        assert held(folder, name) == pack(name)
    assert len(list(folder.iterdir())) == 6


@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_a_pack_is_fetched_again_only_an_hour_after_its_last_fetch(tmp_path: Path) -> None:
    asked: list[str] = []

    def fetch(name: str) -> bytes:
        asked.append(name)
        return pack(name, len(asked))

    rule_packs.refresh(tmp_path, fetch, NOW)
    dated(tmp_path, NOW)
    rule_packs.refresh(tmp_path, fetch, NOW + 3599)
    assert asked == ["ci", "secrets", "python"]
    rule_packs.refresh(tmp_path, fetch, NOW + 3600)
    assert asked == ["ci", "secrets", "python"] * 2
    assert held(tmp_path, "ci") == pack("ci", 4)


def _raises(error: Exception) -> Callable[[str], bytes]:
    def fetch(name: str) -> bytes:
        raise error

    return fetch


@pytest.mark.parametrize(
    ("fetch", "said"),
    [
        (_raises(OSError("no route")), "no route"),
        (_raises(IncompleteRead(b"")), "IncompleteRead"),
        (lambda name: b"rules: []\n", "holds no rules"),
        (lambda name: b"<html>busy</html>", "holds no rules"),
        (lambda name: b"rules: [", "no YAML"),
    ],
    ids=["unreachable", "cut", "empty", "page", "broken"],
)
@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_a_pack_that_cannot_be_renewed_stays_as_it_was_and_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fetch: Callable[[str], bytes], said: str
) -> None:
    rule_packs.refresh(tmp_path, pack, NOW)
    dated(tmp_path, NOW)
    assert rule_packs.refresh(tmp_path, fetch, NOW + 3600) == ["ci", "secrets", "python"]
    assert {name: held(tmp_path, name) for name in rule_packs.PACKS} == {name: pack(name) for name in rule_packs.PACKS}
    assert said in capsys.readouterr().err


@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_a_replaced_pack_stays_a_day_for_the_scans_that_still_read_it(tmp_path: Path) -> None:
    rule_packs.refresh(tmp_path, pack, NOW)
    dated(tmp_path, NOW)
    old = tmp_path / f"{digest(pack('ci'))}.yml"

    rule_packs.refresh(tmp_path, lambda name: pack(name, 2), time.time())
    assert held(tmp_path, "ci") == pack("ci", 2)
    assert old.is_file(), "the first renewal after an outage of more than a day dropped the pack it replaced"

    dated(tmp_path, NOW)
    rule_packs.refresh(tmp_path, lambda name: pack(name, 2), NOW + 86400)
    assert old.is_file()
    dated(tmp_path, NOW)
    rule_packs.refresh(tmp_path, lambda name: pack(name, 2), NOW + 86401)
    assert not old.exists()
    assert held(tmp_path, "ci") == pack("ci", 2)


@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_the_warmer_fetches_from_the_registry_into_the_folder_beside_the_mirror(tmp_path: Path) -> None:
    asked: list[str] = []

    def answer(url: str, timeout: float) -> io.BytesIO:
        asked.append(url)
        return io.BytesIO(pack(url))

    with patch.object(rule_packs.urllib.request, "urlopen", answer):
        assert rule_packs.main([str(tmp_path)]) == 0
    assert asked == [f"https://semgrep.dev/c/p/{name}" for name in ("ci", "secrets", "python")]
    assert held(rule_packs.beside(tmp_path / "agentihooks.git"), "ci") == pack(asked[0])


@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_the_warmer_fails_its_pass_when_a_pack_has_no_answer(tmp_path: Path) -> None:
    with patch.object(rule_packs.urllib.request, "urlopen", side_effect=OSError("no route")):
        assert rule_packs.main([str(tmp_path)]) == 1


@pytest.mark.parametrize(("renewed", "passes"), [(3600.0, True), (7200.0, False)], ids=["hour", "later"])
@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_the_registered_check_fails_once_a_pack_is_renewed_later_than_an_hour(
    monkeypatch: pytest.MonkeyPatch, renewed: float, passes: bool
) -> None:
    monkeypatch.setattr(rule_packs, "RENEW_S", renewed)
    assert fresh_proof.CHECKS["lab-rule-packs-kept"] is lab_rule_packs.kept
    assert lab_rule_packs.kept() is passes
