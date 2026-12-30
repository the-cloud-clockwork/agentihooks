import json
import re
from pathlib import Path

import pytest


@pytest.mark.feature("lab-reference-alert-names")
def test_the_lab_reference_lists_every_deployed_alert() -> None:
    reference = Path(__file__).resolve().parents[2] / "docs" / "reference"
    expected = json.loads((reference / "ci-lab-alerts.json").read_text())
    page = (reference / "ci-lab.md").read_text()
    alerts = page.split("### The alerts\n", 1)[1].split("\n### ", 1)[0]
    table_names = re.findall(r"^\| `(CILab[^`]+)` \|", alerts, re.MULTILINE)
    expression_names = re.findall(r"^- alert: (\w+)$", alerts, re.MULTILINE)

    assert expected
    assert len(expected) == len(set(expected))
    assert f"{len(expected)} Prometheus alerts" in page
    assert table_names == expected, "Alert table differs from ci-lab-alerts.json"
    assert expression_names == expected, "Alert expressions differ from ci-lab-alerts.json"
