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


@pytest.mark.feature("doctrine-size-ratchet")
def test_the_sizes_are_shown_largest_first_and_stored_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline, sizes = tmp_path / "baseline.json", {"manifestos/one.md": 5, "rules/two.md": 1200}
    monkeypatch.setattr(doctrine_size, "BASELINE", baseline)
    monkeypatch.setattr(doctrine_size, "measure", lambda: sizes)
    shown = "   1,200  rules/two.md\n       5  manifestos/one.md\n   1,205  total\n"
    assert doctrine_size.main([]) == 0
    assert capsys.readouterr().out == shown
    assert not baseline.exists()
    assert doctrine_size.main(["--write"]) == 0
    assert capsys.readouterr().out == f"{shown}wrote {baseline}\n"
    assert baseline.read_text() == '{\n  "manifestos/one.md": 5,\n  "rules/two.md": 1200\n}\n'
    monkeypatch.setenv("NO_COLOR", "1")
    with pytest.raises(SystemExit):
        doctrine_size.main(["--help"])
    assert capsys.readouterr().out.startswith("usage: doctrine_size [-h] [--write]\n")
