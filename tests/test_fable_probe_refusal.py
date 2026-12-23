import json
import subprocess
from pathlib import Path

import pytest

from scripts import claude_quota_balancer as balancer

RESET = 1798081200
NOW = RESET - 10000


def _refusal() -> str:
    return json.dumps(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "rejected",
                "rateLimitType": "seven_day_overage_included",
                "resetsAt": RESET,
                "unifiedWindows": {
                    "seven_day": {"utilization": 0.92, "resetsAt": RESET, "status": "allowed_warning"},
                    "seven_day_overage_included": {
                        "utilization": 1,
                        "resetsAt": RESET,
                        "status": "rejected",
                    },
                },
            },
        }
    )


@pytest.mark.feature("fable-failed-probe-reading")
def test_failed_fable_probe_retains_both_weeks_and_caches_the_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, _refusal(), "")

    monkeypatch.setattr(balancer.subprocess, "run", run)
    credential = balancer.Credential("AH_CC_TOKEN_ALPHA", "fixture-token")
    cache = tmp_path / "router.json"
    first, source = balancer.collect_results([credential], include_fable=True, environ={}, cache_file=cache, now=NOW)
    second, reused = balancer.collect_results(
        [credential], include_fable=True, environ={}, cache_file=cache, now=NOW + 30
    )
    assert (source, reused, len(calls)) == ("live", "cached", 1)
    assert first == second
    assert first[0].state == "BLOCKED"
    assert first[0].seven_day.used == 92
    assert (first[0].fable.used, first[0].fable.resets_at) == (100, RESET)
    table = balancer.render_table(second, now=NOW, include_fable=True)
    assert "ERROR" not in table
    assert "FABLE LEFT" in table
    assert "0%" in table
    assert "8%" in table
    assert "fixture-token" not in cache.read_text()


@pytest.mark.feature("fable-failed-probe-reading")
def test_unrelated_failed_probe_still_reports_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        balancer.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1, "provider unavailable", ""),
    )
    found = balancer.probe_credential(
        balancer.Credential("AH_CC_TOKEN_ALPHA", "fixture-token"), "fable", 60, {}, include_fable=True
    )
    assert (found.state, found.error) == ("ERROR", "claude exited 1")
