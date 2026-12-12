import pytest


# ruleid: feature-count-floor-fixture-isolation
def _synthetic_collection_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNRELATED_SETTING", "1")


# ok: feature-count-floor-fixture-isolation
def _synthetic_collection_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")


def _floor() -> object:
    import subprocess
    import sys

    # ruleid: feature-count-floor-fixture-cli-startup
    return subprocess.run([sys.executable, "-m", "tests.count_floor", "--base", "base"])


def _floor() -> int:
    from tests.count_floor import main

    # ok: feature-count-floor-fixture-cli-startup
    return main(["--base", "base"])


def _recorded_floor() -> object:
    import subprocess
    import sys

    # ruleid: feature-count-floor-fixture-cli-startup
    return subprocess.run([sys.executable, "-m", "tests.count_floor", "--record", "record.json"])


def _recorded_floor() -> int:
    from tests.count_floor import main

    # ok: feature-count-floor-fixture-cli-startup
    return main(["--record", "record.json"])
