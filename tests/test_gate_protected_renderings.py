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
    (False, False, False, True): (12288, "57d9c67c446919e381fce586a558a2c10d4db83e086e5f8e263d9af8b2c119f1"),
    (False, False, True, False): (18432, "6ea3adcbb3ef0b0ced0c6e51a1e9365701283e4121a4ef77ed5cbad87069f711"),
    (False, False, True, True): (12288, "742495a93b9df36ac25f62a5e4669b6f55ce9e46aff075ef531e1bc526bbf605"),
    (False, True, False, False): (9216, "5ef20818014a6aaa800ff8832d86c7352897dbed385c2d117586ffca3fe11306"),
    (False, True, False, True): (6144, "66fee13c0962d104e6ec1f35c93d3bf6576521ecd0c57f170c503c9053f4b865"),
    (False, True, True, False): (9216, "ecf3f635eead8abe1b50c10b90a6366f4680270c25a5c4c96dd267282d790974"),
    (False, True, True, True): (6144, "c49f979cf72af84aabead8faf1fd151ecc672c4bfd25421af1de1ccc2affb217"),
    (True, False, False, False): (18432, "6daa6066ba232b8d6ef3b5d6337cfbd69eae3cc34b1e67ebe58077fa40481636"),
    (True, False, False, True): (12288, "d90a3d37caeef2fc599791d33cd5023e6d7079c151b062e16b896304187921b3"),
    (True, False, True, False): (18432, "bea5a91679e1def431e257ad90b243a842ff75313b3642a23612675760a5191b"),
    (True, False, True, True): (12288, "b0c248ca7337d4234f0151eaa2fd955a92e71faba54b359aa36e4d49f64f063c"),
    (True, True, False, False): (9216, "7da28140f0769b5033e8ad1a005e0fbbe1f9a5d9cb710e19e214bedd04d0240d"),
    (True, True, False, True): (6144, "9f8925096da0ceb5e3d5645d2bd76d6174caf2f52da5b9b33fe19a60b1d358da"),
    (True, True, True, False): (9216, "8f99ab7e464b6b5b4a48173b77e232c019babb5b9d7882c5db3fae12c1eb3fcc"),
    (True, True, True, True): (6144, "9c108f18b2402bbe70e30602c325a48235ded24b35a8917582312abb0f383728"),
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
