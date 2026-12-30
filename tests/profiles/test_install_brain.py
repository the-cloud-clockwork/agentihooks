from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.profiles import brain_server

pytestmark = pytest.mark.feature("install-profiles-once")


def _entry(url: str = "https://shared.example/mcp", key: str = "first") -> dict[str, dict[str, object]]:
    return {
        "agentihooks": {"type": "http", "url": url, "headers": {brain_server.HOME: "/home/role", "X-Test-Key": key}},
        "agentibrain": {"type": "http", "url": "https://brain.example/mcp"},
    }


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> Iterator[Mock]:
    asked = Mock(return_value=["brain_feed"])
    monkeypatch.setattr(brain_server, "_answer", asked)
    yield asked


@pytest.mark.feature("install-profiles-once")
def test_equivalent_homes_share_discovery_within_one_install(tmp_path: Path, answer: Mock) -> None:
    with brain_server.install_answers():
        first = brain_server.proxied(_entry(), {}, tmp_path)
        second = brain_server.proxied(_entry(), {}, tmp_path)

    assert first == second == ["brain_feed"]
    assert answer.call_count == 1


@pytest.mark.feature("install-profiles-once")
def test_later_install_asks_again(tmp_path: Path, answer: Mock) -> None:
    for _ in range(2):
        with brain_server.install_answers():
            assert brain_server.proxied(_entry(), {}, tmp_path) == ["brain_feed"]

    assert answer.call_count == 2


@pytest.mark.feature("install-profiles-once")
def test_distinct_entries_keep_their_own_answer(tmp_path: Path, answer: Mock) -> None:
    with brain_server.install_answers():
        brain_server.proxied(_entry(), {}, tmp_path)
        brain_server.proxied(_entry(key="second"), {}, tmp_path)
        brain_server.proxied(_entry(url="https://other.example/mcp"), {}, tmp_path)

    assert answer.call_count == 3


@pytest.mark.feature("install-profiles-once")
def test_temporary_failure_is_retried_without_reusing_an_old_install_answer(tmp_path: Path, answer: Mock) -> None:
    answer.side_effect = [TimeoutError(), ["brain_feed"]]
    with brain_server.install_answers():
        assert brain_server.proxied(_entry(), {}, tmp_path) == ["brain_feed"]
        assert brain_server.proxied(_entry(), {}, tmp_path) == ["brain_feed"]

    assert answer.call_count == 2
