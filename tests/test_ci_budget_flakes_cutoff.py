import subprocess
from types import SimpleNamespace

import pytest

from scripts.ci_budget import defects, flakes
from tests.test_ci_budget_flakes import NOW_MS, TEST, _budget, _gh


@pytest.mark.feature("flake-budget-direct-landing-repair")
@pytest.mark.parametrize(
    ("last_retry", "merged", "landed", "remaining", "preceding_old"),
    [
        ("2026-10-22T00:00:00Z", "2026-10-23T12:00:00Z", "", 0, False),
        ("2026-10-24T00:00:00Z", "2026-10-23T12:00:00Z", "", 1, False),
        ("2026-10-24T00:00:00Z", "2026-10-23T12:00:00Z", "", 1, True),
        ("2026-10-23T12:00:00Z", "2026-10-23T12:00:00Z", "", 1, False),
        ("2026-10-22T00:00:00Z", "", "2026-10-23T12:00:00Z", 0, False),
        ("2026-10-24T00:00:00Z", "", "2026-10-23T12:00:00Z", 1, False),
        ("2026-10-24T00:00:00Z", "", "2026-10-21T12:00:00Z", 2, False),
    ],
    ids=[
        "before-fix",
        "after-fix",
        "old-then-new",
        "at-merge",
        "before-direct-landing",
        "after-direct-landing",
        "both-after-direct-landing",
    ],
)
def test_followups_only_count_retry_passes_after_the_latest_test_fix(
    last_retry: str, merged: str, landed: str, remaining: int, preceding_old: bool
) -> None:
    from tests.store_double import StoreDouble

    added = []
    ledger = SimpleNamespace(followup=lambda slug, text, **kwargs: added.append(text))
    store = SimpleNamespace(redis=StoreDouble())
    config = SimpleNamespace(repo="/repo", lab_url="")
    budget = _budget(TEST)
    if preceding_old:
        budget["over_budget"].insert(0, {"test": TEST + "_earlier", "runs": ["11", "12"]})
    artifact = _gh([], budget)
    responses = {
        "repos/{owner}/{repo}/commits?sha=dev&path=tests%2Fswarm_ledger%2Ftest_alerts_page.py&per_page=1": (
            ".[0].sha // empty",
            "fix-sha\n",
        ),
        "repos/{owner}/{repo}/commits/fix-sha/pulls": (
            '[.[] | select(.base.ref == "dev" and .merged_at != null) | .merged_at] | max // empty',
            merged + "\n",
        ),
        "repos/{owner}/{repo}/commits/fix-sha": (".commit.committer.date", landed + "\n"),
        "repos/{owner}/{repo}/actions/runs/11": ("{created_at,html_url}", "2026-10-22T00:00:00Z\n"),
        "repos/{owner}/{repo}/actions/runs/12": ("{created_at,html_url}", "2026-10-22T00:00:00Z\n"),
        "repos/{owner}/{repo}/actions/runs/31": ("{created_at,html_url}", "2026-10-22T00:00:00Z\n"),
        "repos/{owner}/{repo}/actions/runs/32": ("{created_at,html_url}", last_retry + "\n"),
    }
    calls = []

    def run(command, **kwargs):
        if "/actions/artifacts" in command[2]:
            return artifact(command, **kwargs)
        calls.append(command)
        query, output = responses[command[2]]
        assert command == ["gh", "api", command[2], "--jq", query]
        assert kwargs == {"cwd": "/repo", "capture_output": True, "text": True, "check": True, "timeout": 60}
        return subprocess.CompletedProcess(command, 0, output, "")

    actions = flakes.refresh("sw", config, store, ledger, NOW_MS, run=run)

    if remaining:
        assert len(added) == 1
        assert f"retry in {remaining} dev runs" in added[0]
    else:
        assert added == []
        assert not store.redis.exists(defects.key("sw", "flaky", TEST))
    before = 2 - remaining
    if preceding_old:
        assert actions.pop(0) == "2 retry passes were before the newest test change"
    assert actions == ([f"{before} retry passes were before the newest test change"] if before else []) + (
        [f"filed a ledger follow up for a test flaky in {remaining} dev runs within seven days"] if remaining else []
    )
    assert len(calls) == (4 if merged else 5) + (4 if preceding_old else 0)
