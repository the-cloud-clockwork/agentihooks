"""The fresh session check that the bundle's codex dependency refuses an older codex and one that hides a newer copy."""

import json
from pathlib import Path

import pytest

from scripts import deps_preflight
from scripts.feature_checks import bundle_codex_version
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "bundle-codex-version-checked"
INSTALL = "import sys\nversion='0.162.0'\n"
JUDGE = """
import os, subprocess, sys
def reported(folder):
    out = subprocess.run([folder + "/codex", "--version"], capture_output=True, text=True, timeout=2).stdout
    return tuple(map(int, out.split()[1].split(".")))
first, *hidden = map(reported, os.environ["PATH"].split(":"))
"""
PINNED = "first < (0, 162, 0)"
HIDES = "any(first < copy for copy in hidden)"
JUDGED = f"{JUDGE}sys.exit({PINNED} or {HIDES})"


def with_codex_check(monkeypatch: pytest.MonkeyPatch, root: Path, check: str = JUDGED, install: str = INSTALL) -> None:
    """Add the codex dependency with these two scripts to the bundle's list and declare that list."""
    manifest = root / "deps.json"
    declared = json.loads(manifest.read_text())["deps"] if manifest.is_file() else []
    scripts = {"check": ["python3", "-c", check], "install": ["python3", "-c", install]}
    row = {"id": bundle_codex_version.DEPENDENCY, "kind": "pip", **scripts}
    manifest.write_text(json.dumps({"deps": [*declared, row]}))
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: manifest)


@pytest.mark.feature("bundle-codex-version-checked")
@pytest.mark.parametrize(
    ("check", "install", "expected"),
    [
        (JUDGED, INSTALL, True),
        ("import sys; sys.exit(0)", INSTALL, False),
        ("import sys; sys.exit(1)", INSTALL, False),
        (f"{JUDGE}sys.exit({PINNED})", INSTALL, False),
        (f"{JUDGE}sys.exit({HIDES})", INSTALL, False),
        (f"{JUDGE}assert not ({PINNED} or {HIDES})", INSTALL, False),
        (JUDGED, "import sys\n", False),
    ],
    ids=["judged", "passes all", "refuses all", "no hidden copy", "no pin", "crashes", "install without a pin"],
)
def test_the_check_passes_only_when_an_older_and_a_hiding_codex_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: str, install: str, expected: bool
) -> None:
    with_codex_check(monkeypatch, tmp_path, check, install)
    assert fresh_proof.CHECKS[CHECK]() is expected


@pytest.mark.feature("bundle-codex-version-checked")
def test_the_check_fails_without_the_dependency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_codex_check(monkeypatch, tmp_path)
    assert fresh_proof.CHECKS[CHECK]() is True
    (tmp_path / "deps.json").write_text(json.dumps({"deps": []}))
    assert fresh_proof.CHECKS[CHECK]() is False
