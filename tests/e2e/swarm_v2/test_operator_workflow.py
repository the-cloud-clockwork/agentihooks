import hashlib
import json
from pathlib import Path

import pytest

from tests import sv2_ux05_cases
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

EVIDENCE = Path(__file__).parents[3] / "evidence" / "SV2-UX-05"
browser = chromium_browser


@pytest.mark.parametrize("case", ["a", "b", "c"])
@pytest.mark.browser
def test_package_cases_match_their_committed_evidence(browser, case):
    first = sv2_ux05_cases.run_case(case, browser)
    assert first["state"] == "passed", json.dumps(first, indent=2, sort_keys=True)
    path = EVIDENCE / f"{case}-result.json"
    committed = json.loads(path.read_text()) if path.exists() else None
    assert committed == first, json.dumps(first, indent=2, sort_keys=True)


def test_the_manifest_and_package_result_name_the_case_inputs_and_records():
    manifest = json.loads((EVIDENCE / "manifest.json").read_text())
    result = json.loads((EVIDENCE / "result.json").read_text())
    for name in sv2_ux05_cases.INPUTS:
        digest = hashlib.sha256((sv2_ux05_cases.FIXTURES / name).read_bytes()).hexdigest()
        assert manifest["inputs"][f"tests/fixtures/swarm_v2/{name}"] == digest
    assert manifest["cases"] == ["T-SV2-UX-05-A", "T-SV2-UX-05-B", "T-SV2-UX-05-C"]
    assert result["package"] == "SV2-UX-05"
    assert result["tested_commit"] == manifest["tested_commit"]
    assert result["package_complete"] is False
    assert set(result["states"]) == {"observed", "accepted", "committed", "externally_verified"}
    for case in "abc":
        assert (EVIDENCE.parents[1] / result["cases"][case]).exists()
