import os
from collections.abc import Iterator

import pytest

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("TEST_PATHS") != "tests/ci/test_proof_missing_case.py",
        reason="Explicit incomplete proof drill only",
    ),
    pytest.mark.xdist_group("missing-case-proof"),
]


class MissingCase:
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None) -> bool | None:
        if item.name == "test_missing":
            return True
        return None


@pytest.fixture(scope="module", autouse=True)
def omit_one_case(request: pytest.FixtureRequest) -> Iterator[None]:
    plugin = MissingCase()
    request.config.pluginmanager.register(plugin)
    yield
    request.config.pluginmanager.unregister(plugin)


def test_executed() -> None:
    assert True


def test_missing() -> None:
    pytest.fail("The proof drill must omit this collected case")
