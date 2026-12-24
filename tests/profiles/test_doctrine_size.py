"""Package doctrine only shrinks: each manifesto and rule stays at or below its stored size."""

import json
from pathlib import Path

import pytest

from scripts import doctrine_size

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("doctrine-size-ratchet")
def test_every_package_doctrine_file_stays_within_its_baseline() -> None:
    baseline = json.loads((ROOT / "tests" / "DOCTRINE_SIZE_BASELINE.json").read_text())
    sizes = doctrine_size.measure()
    grown = {name: (chars, baseline.get(name)) for name, chars in sizes.items() if chars > baseline.get(name, 0)}
    assert not grown, f"doctrine grew past its baseline (shrink the text, never the baseline): {grown}"
    assert set(baseline) <= set(sizes), "the baseline names a file that no longer exists"


@pytest.mark.feature("doctrine-size-ratchet")
def test_a_grown_file_is_named(tmp_path: Path) -> None:
    for folder in doctrine_size.FOLDERS:
        (tmp_path / folder).mkdir()
    (tmp_path / "rules" / "one.md").write_text("# One\n\nrule\n")
    sizes = doctrine_size.measure(tmp_path)
    assert sizes == {"rules/one.md": len("# One\n\nrule\n")}
