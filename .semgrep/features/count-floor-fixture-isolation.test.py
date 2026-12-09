import pytest


# ruleid: feature-count-floor-fixture-isolation
def _synthetic_collection_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNRELATED_SETTING", "1")


# ok: feature-count-floor-fixture-isolation
def _synthetic_collection_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
