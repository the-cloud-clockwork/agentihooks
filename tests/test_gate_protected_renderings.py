"""The protected grader's accepted gate step renderings: golden content, summary parsing, summary copies and cold build time."""

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_reuse, gate_protected

pytestmark = pytest.mark.unit

Combination = tuple[bool, bool, bool, bool]

GOLDEN: dict[Combination, tuple[int, str]] = {
    (False, False, False, False): (18432, "98e80edca17f221669c9a1eabb570c5ff23b4b6ecf1aec9f0b76863133606f74"),
    (False, False, False, True): (6144, "c9fc923a545308b452c6c896727f63cac3218f8f497f12ba1e88bd4bbe76e724"),
    (False, False, True, False): (18432, "6ea3adcbb3ef0b0ced0c6e51a1e9365701283e4121a4ef77ed5cbad87069f711"),
    (False, False, True, True): (6144, "34368dacd579187af88a1daf10998efbfb45c4fc4183ed953b27924196d701dd"),
    (False, True, False, False): (9216, "5ef20818014a6aaa800ff8832d86c7352897dbed385c2d117586ffca3fe11306"),
    (False, True, False, True): (3072, "df7074460dfee1e84f53716f54a19e0a0ff7a5dafd21c390594724438e08fb67"),
    (False, True, True, False): (9216, "ecf3f635eead8abe1b50c10b90a6366f4680270c25a5c4c96dd267282d790974"),
    (False, True, True, True): (3072, "1375becff3c32740b757b4fe2a77acd704c0232000343e46defb8246b81eb588"),
    (True, False, False, False): (18432, "6daa6066ba232b8d6ef3b5d6337cfbd69eae3cc34b1e67ebe58077fa40481636"),
    (True, False, False, True): (6144, "4cf560f4e27934ff640ad371c5d6da1827c31c730dd63608e84bc9a1b590b5d5"),
    (True, False, True, False): (18432, "bea5a91679e1def431e257ad90b243a842ff75313b3642a23612675760a5191b"),
    (True, False, True, True): (6144, "c3812fa42788a4acc1df7bb976d9f2b6c30a599510d2cc8fcc231c3c54f35d3c"),
    (True, True, False, False): (9216, "7da28140f0769b5033e8ad1a005e0fbbe1f9a5d9cb710e19e214bedd04d0240d"),
    (True, True, False, True): (3072, "b7ffcd0906d09272e200aee1c9ebc18c6bc0e45f819213339b017c1c7832b8b0"),
    (True, True, True, False): (9216, "8f99ab7e464b6b5b4a48173b77e232c019babb5b9d7882c5db3fae12c1eb3fcc"),
    (True, True, True, True): (3072, "dc4105024c4f1490badcf6c2fe3dd3522356f3fdf6d0baa3aeb1b05133311c20"),
}


def _digest(renderings: list[list[dict[str, Any]]]) -> str:
    digest = hashlib.sha256(b"[")
    for index, rendering in enumerate(renderings):
        digest.update(((", " if index else "") + json.dumps(rendering, sort_keys=True)).encode())
    digest.update(b"]")
    return digest.hexdigest()


@pytest.mark.timeout(120)
@pytest.mark.feature("protected-grader-renderings-cold-build")
@pytest.mark.parametrize("combination", GOLDEN, ids=["".join(str(int(flag)) for flag in key) for key in GOLDEN])
def test_every_combination_keeps_its_accepted_renderings(combination: Combination) -> None:
    renderings = gate_protected._accepted_steps_renderings
    renderings.cache_clear()
    try:
        built = renderings(*combination)
        assert (len(built), _digest(built)) == GOLDEN[combination]
    finally:
        renderings.cache_clear()


@pytest.mark.timeout(120)
@pytest.mark.feature("protected-grader-renderings-cold-build")
def test_a_cold_build_parses_the_summary_steps_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    summary = Path(ci_reuse.__file__).with_name("ci_gate_summary_steps.yml").read_text()
    parses: list[str] = []
    parse = yaml.safe_load

    def counting(stream: str) -> Any:
        parses.append(stream)
        return parse(stream)

    monkeypatch.setattr(yaml, "safe_load", counting)
    renderings = gate_protected._accepted_steps_renderings
    renderings.cache_clear()
    ci_reuse._summary_steps.cache_clear()
    try:
        renderings(False, True, False, False)
        renderings(True, True, False, False)
    finally:
        renderings.cache_clear()
    assert parses.count(summary) == 1


@pytest.mark.timeout(120)
@pytest.mark.feature("protected-grader-renderings-cold-build")
def test_accepted_renderings_reuse_summary_without_changing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = ci_reuse.summary_steps()

    def mutable_summary() -> list[dict[str, Any]]:
        raise AssertionError("Accepted renderings must reuse the cached summary without copying it")

    monkeypatch.setattr(ci_reuse, "summary_steps", mutable_summary)
    renderings = gate_protected._accepted_steps_renderings
    renderings.cache_clear()
    try:
        renderings(True, False, True, False)
        renderings(True, False, True, True)
        assert ci_reuse._summary_steps() == expected
    finally:
        renderings.cache_clear()


@pytest.mark.feature("protected-grader-renderings-cold-build")
def test_each_summary_steps_call_returns_an_independent_copy() -> None:
    expected = yaml.safe_load(Path(ci_reuse.__file__).with_name("ci_gate_summary_steps.yml").read_text())
    first = ci_reuse.summary_steps()
    second = ci_reuse.summary_steps()
    assert first == second == expected
    assert first is not second
    next(step["with"] for step in first if isinstance(step.get("with"), dict))["path"] = "changed"
    first[0]["name"] = "changed"
    first.append({"run": "changed"})
    assert second == expected
    assert ci_reuse.summary_steps() == expected


@pytest.mark.wall_clock
@pytest.mark.timeout(120)
@pytest.mark.feature("protected-grader-renderings-cold-build")
def test_a_cold_build_without_postgres_finishes_under_fifteen_seconds() -> None:
    renderings = gate_protected._accepted_steps_renderings
    renderings.cache_clear()
    ci_reuse._summary_steps.cache_clear()
    try:
        started = time.perf_counter()
        renderings(True, False, True, False)
        elapsed = time.perf_counter() - started
    finally:
        renderings.cache_clear()
    assert elapsed < 15
