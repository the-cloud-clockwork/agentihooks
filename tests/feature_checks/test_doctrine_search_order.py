import subprocess
import sys
from collections.abc import Collection
from pathlib import Path

import pytest

import hooks.doctrine.search as doctrine_search
from hooks.doctrine.schema import Doctrine

ROOT = Path(__file__).resolve().parents[2]


def _check() -> bool:
    from scripts.feature_checks.doctrine_search_order import read

    return read()


@pytest.mark.feature("doctrine-search-order-fresh-check")
def test_registered_check_passes_in_a_fresh_process() -> None:
    script = (
        "import sys; from scripts.feature_checks.register import Register; "
        "assert 'pytest' not in sys.modules; assert Register()['doctrine-search-order']()"
    )
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("doctrine-search-order-fresh-check")
@pytest.mark.parametrize("fault", ["first", "empty", "repeat"])
def test_check_refuses_broken_search(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    original = doctrine_search.search
    calls = 0

    def broken(doctrine: Doctrine, query: str, roles: Collection[str], limit: int) -> list[tuple[str, str]]:
        nonlocal calls
        found = original(doctrine, query, roles, limit)
        if not query and fault == "empty":
            return [("unexpected", "Unexpected")]
        if query:
            calls += 1
            if fault == "first" or fault == "repeat" and calls > 1:
                return found[::-1]
        return found

    monkeypatch.setattr(doctrine_search, "search", broken)
    assert _check() is False
