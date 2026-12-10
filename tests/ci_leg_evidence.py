import pytest


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    from scripts import ci_leg_evidence

    config.pluginmanager.register(ci_leg_evidence, "ci-leg-evidence")
