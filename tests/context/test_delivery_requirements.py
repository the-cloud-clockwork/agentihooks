"""The delivery requirements summary: the code review file limit setting and the rules it names."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hooks.context import delivery_requirements

ROOT = Path(__file__).resolve().parents[2]
PROBE = (
    "from hooks import config\n"
    "from hooks.context import delivery_requirements\n"
    "print(config.CODEREVIEW_FILELIMIT)\n"
    "print(delivery_requirements.summary())\n"
)


def _fresh_process(tmp_path: Path, limit: str | None, probe: str = PROBE) -> list[str]:
    env = {key: value for key, value in os.environ.items() if key != "AGENTIHOOKS_CODEREVIEW_FILELIMIT"}
    env["AGENTIHOOKS_HOME"] = str(tmp_path)
    if limit is not None:
        env["AGENTIHOOKS_CODEREVIEW_FILELIMIT"] = limit
    run = subprocess.run(
        [sys.executable, "-c", probe], cwd=ROOT, env=env, capture_output=True, text=True, check=True, timeout=60
    )
    return run.stdout.splitlines()


@pytest.mark.feature("delivery-requirements-summary")
def test_the_file_limit_defaults_to_one_hundred_and_the_summary_names_it(tmp_path: Path) -> None:
    limit, summary = _fresh_process(tmp_path, None)
    assert limit == "100"
    assert "AGENTIHOOKS_DELIVERY_MIN_FILES (10) to AGENTIHOOKS_CODEREVIEW_FILELIMIT (100) changed files" in summary


@pytest.mark.feature("delivery-requirements-summary")
def test_an_env_file_limit_changes_the_number_the_summary_names(tmp_path: Path) -> None:
    limit, summary = _fresh_process(tmp_path, "35")
    assert limit == "35"
    assert "AGENTIHOOKS_DELIVERY_MIN_FILES (10) to AGENTIHOOKS_CODEREVIEW_FILELIMIT (35) changed files" in summary
    assert "100" not in summary


@pytest.mark.feature("delivery-requirements-summary")
@pytest.mark.parametrize(("limit", "floor"), [(1, 10), (20, 10), (9999, 3), (7, 10)])
def test_the_summary_stays_within_fifty_words_and_names_both_rules(limit: int, floor: int) -> None:
    text = delivery_requirements.render(limit, floor)
    assert len(text.split()) <= 50
    assert "=" not in text
    assert text.lower().count("split") == text.lower().count("never split") == 1
    assert text == (
        "Delivery requirements: one complete pull request for related work, "
        f"from AGENTIHOOKS_DELIVERY_MIN_FILES ({floor}) to AGENTIHOOKS_CODEREVIEW_FILELIMIT ({limit}) changed files "
        "without padding, never split. Fold siblings before claim with fenced ownership. "
        "Small deliveries need checked isolation or outage evidence. "
        "Above the cap, send the count to the master. Deliver the source root fix."
    )


@pytest.mark.feature("delivery-requirements-summary")
def test_the_summary_reads_the_current_file_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.CODEREVIEW_FILELIMIT", 7)
    monkeypatch.setattr("hooks.config.DELIVERY_MIN_FILES", 3)
    assert delivery_requirements.summary() == delivery_requirements.render(7, 3)


@pytest.mark.feature("delivery-requirements-summary")
def test_a_full_session_start_budget_keeps_the_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks import config
    from hooks.common import inject_context
    from hooks.targets import emitter

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(config, "HOOK_INJECTION_MAX_CHARS", 9000)
    monkeypatch.setattr(emitter, "_buffer", [])
    monkeypatch.setattr(emitter, "_forced", True)
    monkeypatch.setattr(emitter, "_plain", True)
    inject_context("PROJECT CONTEXT\n" + "p\n" * 6000, also_log=False, skip_compression=True)
    delivery_requirements.inject_on_session_start()
    emitter.flush("SessionStart")

    assert delivery_requirements.summary() in capsys.readouterr().out


@pytest.mark.feature("delivery-requirements-summary")
def test_a_first_import_under_a_replaced_injector_uses_the_restored_injector(tmp_path: Path) -> None:
    probe = """import os
from unittest.mock import patch

os.environ["AGENTIHOOKS_TARGET"] = "claude"
from hooks import common

with patch.object(common, "inject_context"):
    from hooks.context import delivery_requirements

from hooks.targets import emitter
emitter._buffer = []
emitter._forced = True
emitter._plain = True
delivery_requirements.inject_on_session_start()
emitter.flush("SessionStart")
"""
    output = "\n".join(_fresh_process(tmp_path, None, probe))
    assert delivery_requirements.summary() in output
