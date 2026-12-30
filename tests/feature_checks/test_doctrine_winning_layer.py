from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from importlib import import_module
from pathlib import Path

import pytest

from hooks.doctrine import loader
from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import Doctrine

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("doctrine-winning-layer-fresh-check")
def test_registered_loader_check_passes_in_a_fresh_process() -> None:
    script = (
        "import sys; from scripts.feature_checks.register import Register; "
        "assert 'pytest' not in sys.modules; assert Register()['doctrine-winning-layer']()"
    )
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("doctrine-winning-layer-fresh-check")
@pytest.mark.parametrize("fault", ["winner", "layer", "rank"])
def test_loader_check_refuses_broken_winning_metadata(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    actual = loader.load

    def broken(layers: Sequence[Layer]) -> Doctrine:
        found = actual(layers)
        winner = found.sections["ci.3.1"]
        if fault == "winner":
            winner = replace(winner, digest="earlier")
        elif fault == "layer":
            winner = replace(winner, layer="package")
        else:
            winner = replace(winner, layer_rank=0)
        return replace(found, sections={"ci.3.1": winner})

    monkeypatch.setattr(loader, "load", broken)
    assert import_module("scripts.feature_checks.doctrine_winning_layer").read() is False
