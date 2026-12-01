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
    (False, False, False, False): (12288, "344463286c96355d011a4f9a93927056c486055be091ec9a5c1f331bf6a26a7b"),
    (False, False, False, True): (4096, "172f8bb2693cad3d6ba6d7edd22c26be1a72d6b142551c1a5650731ff5e0898e"),
    (False, False, True, False): (12288, "c9a8666bd2786d626651de061c3a42f90be21c207c7bd7bd8c10f944ac1283b4"),
    (False, False, True, True): (4096, "a80dca8b825ed48bee3add7cb097df9323176f25d6fd0b6fecc63a5c9bd10042"),
    (False, True, False, False): (6144, "3059611ab0e50887455192864cb16631567b2f541e0c230d1534f42e5c5852bb"),
    (False, True, False, True): (2048, "d86d5ea961908c1520e835d0b4cd50dd9c962337c6351b3f368c998f6742917e"),
    (False, True, True, False): (6144, "4ef50a669ea819fcb5312070dd0d2f939838467d0b76c6db38eed9bc795ee263"),
    (False, True, True, True): (2048, "564abe9169dfb06243733bd841b0e5342f6f4c93f0cc22b66ce2490a5e819b39"),
    (True, False, False, False): (12288, "fcc10434756c2f055264b4a07f71274eb9ca2280a03ff998f2dc6bbf75205c1d"),
    (True, False, False, True): (4096, "9820496476bdef1021ca0e57dc230131565d80c515f4e79c4e605cae5b1b57ba"),
    (True, False, True, False): (12288, "6fd8065b3894187a9fb08069c1aeb4859f30b4e7b73fa82d5ce2a78c2bf8873d"),
    (True, False, True, True): (4096, "57ddfec0015c60da42d43c6de645f51a888b3850f5ea11b31f95944195456794"),
    (True, True, False, False): (6144, "1d1e5f43fb4281689763c81ecc7e05fe58139cd602836509d18158bb4c550864"),
    (True, True, False, True): (2048, "b36fe8d2aab019ec2c96fed71baf7753c940102b059b80ae8de10965e687bc88"),
    (True, True, True, False): (6144, "ef31ef4a8891567d4ed76d45472d42c65c3f5ae265b75deb9f6176fe164ca3d8"),
    (True, True, True, True): (2048, "25540d105641e3ed6edcf3849197ee6bd2c85724489278650ad2a52ae68b2a31"),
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
