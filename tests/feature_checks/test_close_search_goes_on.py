from unittest.mock import patch

import pytest

from scripts.feature_checks.close_search_goes_on import NEWEST, Search
from scripts.feature_checks.tests_only_close import RAN, TEST
from scripts.swarm import fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "close-search-goes-on"


@pytest.mark.feature("close-search-goes-on")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("close-search-goes-on")
@pytest.mark.parametrize("answer", ["", "stays open, run the same command again"])
def test_the_check_fails_when_every_try_gives_the_same_answer(answer: str) -> None:
    with patch.object(tests_only_proof, "require", return_value=answer):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("close-search-goes-on")
def test_a_slow_archive_and_the_newest_run_with_the_tests_close_on_the_second_try() -> None:
    search = Search()
    assert "run the same command again" in search.close()
    before = len(search.asked)
    assert search.close() == ""
    again = search.asked[before:]
    assert {path for path in again if "/artifacts?" in path} == {
        f"repos/o/r/actions/runs/{NEWEST}/artifacts?per_page=100&page=1"
    }
    first = [path for path in search.asked[:before] if path.endswith("/zip")]
    assert first and not set(first[:-1]) & set(again)


@pytest.mark.feature("close-search-goes-on")
def test_the_store_holds_no_archive() -> None:
    search = Search()
    search.close()
    search.close()
    assert max(map(len, search.store.rows.values())) < 1000


@pytest.mark.feature("close-search-goes-on")
def test_an_unreadable_report_is_read_again() -> None:
    search = Search(broken=True)
    for _ in range(3):
        assert search.close()
    search.broken = False
    search.close()
    assert search.close() == ""


@pytest.mark.feature("close-search-goes-on")
def test_reports_listed_late_are_found_by_a_later_try() -> None:
    search = Search(unlisted=True)
    assert search.close()
    search.unlisted = False
    search.close()
    assert search.close() == ""


@pytest.mark.feature("close-search-goes-on")
def test_slow_archives_do_not_hide_that_no_run_executed_the_changed_test() -> None:
    search = Search(log="")
    search.close()
    refusal = search.close()
    assert f"executed {TEST} before" in refusal
    assert "run the same command again" not in refusal
    assert not [path for path in search.asked if "/tarball/" in path]


@pytest.mark.feature("close-search-goes-on")
@pytest.mark.parametrize(("files", "alone"), [(8, True), (9, False)])
def test_a_landing_of_many_test_files_reads_one_archive_instead(files: int, alone: bool) -> None:
    search = Search(landed=(TEST, *(f"tests/test_more_{number}.py" for number in range(files - 1))))
    search.close()
    search.close()
    assert any("/contents/tests/" in path for path in search.asked) is alone


@pytest.mark.feature("close-search-goes-on")
@pytest.mark.parametrize("cause", ["not-executed", "expired-since"])
def test_a_kept_report_proves_no_execution(cause: str) -> None:
    search = Search(log="" if cause == "not-executed" else RAN)
    search.close()
    search.expired = cause == "expired-since"
    assert f"run {NEWEST}: it did not execute {TEST}" in search.close()
