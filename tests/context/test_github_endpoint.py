"""The judge of a GitHub address with a part nobody can read, asked with the address text alone."""

import time
from pathlib import Path
from unittest.mock import patch

import pytest

from hooks.context import github_endpoint
from scripts.feature_checks import github_rule_forms
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

API = "api.github.com"


@pytest.mark.parametrize(
    "path",
    [
        "repos/o/r/rulesets/$ID",
        "repos/o/r/rulesets/${ID:-12}",
        "repos/o/r/rulesets/{12,13}",
        "repos/o/r/rulesets/{1..9}",
        "repos/o/r/rulesets/`cat",
        "repos/o/r/$X/12",
        "repos/o/r/rule$X/12",
        "repos/o/r/rule$X",
        "repos/o/r/$X",
        "repos/o/r/$X/$ID",
        "repos/$R/rulesets/$ID",
        "repos/$OWNER/r/rulesets/$ID",
        "repos/$OWNER/r/$X/12",
        "repos/$OWNER/$R/$X/12",
        "repos/$R/$X/12",
        "repos/o/r/branches/$B",
        "repos/o/r/branches/main/$X",
        "repos/o/r/branches/main/protec$X",
        "repos/o/r/$X/main/protection",
        "repos/$R/branches/$B/protection/enforce_admins",
        "orgs/o/rulesets/$ID",
        "orgs/$O/$X/12",
        "enterprises/e/$X/12",
        "repositories/7/$X/12",
        "re$X/o/r/rulesets/$ID",
        "repos/$R",
        "repos/$OWNER/$R",
        "$EP",
        "/$A$B",
        "$BASE/rulesets/$ID",
        "$BASE/protection",
        "$BASE/12",
        "$BASE/$X/12",
        "$B/o/r/$X/12",
        "graph$X",
        "$X/repos/o/r/rulesets/1",
        "$X/repos/o/r",
        "repos/o/r/$X/protection",
        "repos/o/r/$X/rulesets/1",
    ],
)
@pytest.mark.feature("github-rule-hidden-forms")
def test_a_change_at_an_address_that_may_name_a_rule_is_seen(path: str) -> None:
    assert github_endpoint.hides_change(f"https://{API}/{path}", {"DELETE"})
    assert not github_endpoint.hides_change(f"https://{API}/{path}", set())


@pytest.mark.parametrize(
    "path",
    [
        "repos/o/r/rulesets/12",
        "repos/o/r/issues/7",
        "repos/o/r/rulesets",
        "repos/$R/rulesets",
        "repos/$OWNER/r/rulesets",
        "repos/$OWNER/$R/rulesets",
        "$BASE/rulesets",
        "repos/$R/issues",
        "repos/$R/issues/$N",
        "repos/$R/issues/$N/comments",
        "repos/$R/issues/comments/$ID",
        "repos/$R/issues/$N/labels/$L",
        "repos/$R/pulls/$N/merge",
        "repos/$R/pulls/$N/reviews/$ID/dismissals",
        "repos/$R/git/refs/heads/$B",
        "repos/$R/branches/$B/rename",
        "repos/$R/contents/$P",
        "repos/$OWNER/$R/actions/runs/$ID/rerun",
        "repos/{owner}/{repo}/issues/$N/labels",
        "repos/o/r/issues?labels=$L",
        "$BASE/issues/$N",
        "$BASE/issues/$N/comments",
        "$BASE/issues/comments/$ID",
        "$BASE/git/refs/heads/$B",
        "orgs/$O/teams/$T/memberships/$U",
        "user/keys/$K",
        "notifications/threads/$T",
        "",
    ],
)
@pytest.mark.feature("github-rule-hidden-forms")
def test_a_change_at_an_address_whose_resource_is_plain_or_readable_is_no_hidden_one(path: str) -> None:
    assert not github_endpoint.hides_change(f"https://{API}/{path}", {"POST"})


@pytest.mark.feature("github-rule-hidden-forms")
def test_an_edit_of_the_settings_of_a_repository_held_in_a_variable_is_no_hidden_change() -> None:
    assert not github_endpoint.hides_change(f"{API}/repos/$R", {"PATCH"})
    assert github_endpoint.hides_change(f"{API}/repos/$R", {"PATCH", "DELETE"})
    assert github_endpoint.hides_change(f"{API}/$EP", {"PATCH"})


@pytest.mark.parametrize(
    ("address", "hidden"),
    [
        (f"https://{API}$EP", True),
        (f"--url=https://{API}:443/repos/o/r/$X/12", True),
        ("$API/repos/o/r/$X/12", True),
        ("https://$HOST/repos/o/r/rulesets/$ID", True),
        ("$API/rulesets/$ID", True),
        ("$HOST/$X/12", False),
        ("$HOST/items/$ID", False),
        ("$URL", False),
        ("https://example.com/repos/o/r/$X/12", False),
        ("Authorization: Bearer $T", False),
    ],
)
@pytest.mark.feature("github-rule-hidden-forms")
def test_an_address_counts_for_the_github_host_or_a_github_path_behind_a_host_in_a_variable(
    address: str, hidden: bool
) -> None:
    assert github_endpoint.hides_change(address, {"DELETE"}) is hidden


@pytest.mark.feature("github-rule-hidden-forms")
def test_a_substitution_is_folded_from_the_inside_out_and_the_command_stays_first() -> None:
    command = 'gh api "$(echo "$(cat word)")" -X $((1+2))'
    folded = github_endpoint.views(command)
    assert folded[0] == command
    assert folded[-1] == f'gh api "{github_endpoint.UNREAD}" -X {github_endpoint.UNREAD}'
    assert github_endpoint.views("ls -l") == ["ls -l"]


@pytest.mark.wall_clock
@pytest.mark.feature("github-rule-hidden-forms")
def test_a_deep_nest_of_substitutions_is_folded_ten_times_at_most() -> None:
    start = time.perf_counter()
    assert len(github_endpoint.views("$(" * 5000 + ")" * 5000)) == 11
    assert time.perf_counter() - start < 1


@pytest.mark.wall_clock
@pytest.mark.feature("github-rule-hidden-forms")
def test_a_token_filled_with_a_deep_nest_of_substitutions_is_judged_at_once() -> None:
    start = time.perf_counter()
    assert not github_endpoint.hides_token("AH_TOKEN", "$(" * 24 + "/")
    assert github_endpoint.hides_token("AH_TOKEN", "$(" * 24)
    assert time.perf_counter() - start < 1


@pytest.mark.feature("github-rule-hidden-forms")
def test_the_fresh_session_check_fails_once_a_hidden_form_passes_or_a_read_is_refused() -> None:
    check = github_rule_forms.refused
    assert fresh_proof.CHECKS["github-rule-hidden-forms"] is check
    assert check()
    for answer in (True, False):
        for judge in ("hides_change", "hides_in_settings"):
            with patch.object(github_endpoint, judge, return_value=answer):
                assert not check()


@pytest.mark.feature("github-rule-hidden-forms")
def test_a_curl_call_without_a_settings_file_opens_none_and_one_with_it_does() -> None:
    folder = Path("/ah-no-folder")
    with patch.object(github_endpoint, "_settings", return_value=[]) as opened:
        assert not github_endpoint.hides_in_settings([f"https://{API}/repos/o/r"], folder, set(), False)
        opened.assert_not_called()
        assert not github_endpoint.hides_in_settings(["-K", "f", f"https://{API}/repos/o/r"], folder, set(), False)
        opened.assert_called_once_with("f", folder)
