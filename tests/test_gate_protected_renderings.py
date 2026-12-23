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
    (False, False, False, False): (24576, "2bf7baa4a822568e096c4b2762ff0e26a71a6791f54965e8f02aa0eed8c99be7"),
    (False, False, False, True): (16384, "5236d7a503ef48d5774a8af440fd425f787026b72a5b54b71871b2fc9d29cc2d"),
    (False, False, True, False): (24576, "94dac64c1f0dbbfca762594af0a20ecc55268bcee7dc7c0ddb91bd48316b22a8"),
    (False, False, True, True): (16384, "5f92c2859af04009de41dac2da53b765e2a06ae717efcc2a94290dc6946d27a7"),
    (False, True, False, False): (12288, "cebf2434986ab4840dfc4f2bd404a93b60ff74f8e0416cfb3b7539843f3e2f5c"),
    (False, True, False, True): (8192, "75be3c549de547c57e8f9a453a1df76144bea27568883438d49da192bcedc4a9"),
    (False, True, True, False): (12288, "8188bfa003080574030b5a68f78b6b55f39709e301e8054f9d5d5911cb48e056"),
    (False, True, True, True): (8192, "8389f4fe563484cba07373011e599335576e9e3e3a2436ab83c3595a3584d568"),
    (True, False, False, False): (24576, "a96d8c803da84e5d7b7f150aeef7afcccfc14683ef904f3596c2c078cb17b84c"),
    (True, False, False, True): (16384, "4cb82a7fb0a29dc737492c38bf09c48c1ac467cbecc7e94a42cc96813703db9f"),
    (True, False, True, False): (24576, "874850e30612edc1be1b605bc0044a1e435fe7bfcec95da7bc87118f06367d9f"),
    (True, False, True, True): (16384, "51a5a00e8c45549c889c5389990ff9425d3e2c1f7559e70051ffa6e19f66a296"),
    (True, True, False, False): (12288, "740b290c439ee8dd5953bc5f118f1454c35ac403ad40d70d7d1c91a0c2f6f365"),
    (True, True, False, True): (8192, "19bc85c495c38b71723a00520292f06b536d8d5fe80457c0e58f2ed5ada6396c"),
    (True, True, True, False): (12288, "caae95c8a3809ae5aabf96b531b7aebb3ca01afb9e3bbee228883dd3db516c3c"),
    (True, True, True, True): (8192, "c6d66527160fbb854b6d694e9e33b8437b107834dfc66e5e647fef1ed0a2a8a1"),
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
