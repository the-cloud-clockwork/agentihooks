"""A mutation run whose shards were skipped ends red and still saves the test statistics it measured."""

import re

import pytest

from tests import mutation_run

pytestmark = pytest.mark.unit

RUN = {"event_name": "workflow_dispatch", "ref": "refs/heads/dev", "base_ref": ""}
OUTPUTS = {
    "mutation-plan": {"shards": "[0, 1]", "stats_parts": "[0, 1, 2, 3, 4]", "collected": "false", "forwarded": "false"},
    "mutation-refine": {"shards": "[0, 1]", "probe": "true", "probe_shards": "[0]"},
}
SAVE = "Save the test stats of a gate whose shards were skipped"


def _runs(condition: str, results: dict[str, str], github: dict[str, str]) -> bool:
    def value(match: re.Match[str]) -> str:
        job, field = match["job"], match["field"]
        return repr(results[job] if field == "result" else OUTPUTS.get(job, {}).get(field.partition(".")[2], ""))

    body = condition.removeprefix("${{").removesuffix("}}").replace("!cancelled()", "True")
    body = re.sub(r"needs\.(?P<job>[\w-]+)\.(?P<field>result|outputs\.\w+)", value, body)
    body = re.sub(r"github\.(\w+)", lambda match: repr(github[match[1]]), body)
    body = re.sub(r"!(?!=)", " not ", body.replace("&&", " and ").replace("||", " or "))
    return bool(eval(body.strip(), {"__builtins__": {}}))


@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_the_shards_wait_for_a_replan_that_ran_and_not_for_skipped_probes() -> None:
    shard = mutation_run.jobs()["mutation-shard"]
    green = dict.fromkeys(shard["needs"], "success")
    skipped = {"mutation-probe": "skipped", "mutation-replan": "skipped"}
    assert _runs(shard["if"], green, RUN)
    assert _runs(shard["if"], green | skipped, RUN)
    assert not _runs(shard["if"], green | {"mutation-replan": "failure"}, RUN)


@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_a_gate_whose_shards_were_skipped_ends_red() -> None:
    merge = mutation_run.jobs()["mutation"]
    skipped: dict[str, str] = dict.fromkeys(("mutation-probe", "mutation-replan", "mutation-shard"), "skipped")
    results: dict[str, str] = dict.fromkeys(merge["needs"], "success") | skipped
    assert _runs(merge["if"], results, RUN)
    finish = next(step for step in merge["steps"] if step.get("name") == "Fail when a shard did not finish")
    assert _runs(finish["if"], results, RUN)
    assert "exit 1" in finish["run"]


@pytest.mark.feature("red-gate-skips-unstarted-mutation")
def test_the_measured_test_stats_are_saved_once_whether_or_not_a_shard_ran() -> None:
    jobs = mutation_run.jobs()
    steps = {step.get("name"): step for step in jobs["mutation"]["steps"]}
    shard = {step.get("name"): step for step in jobs["mutation-shard"]["steps"]}
    names = list(steps)
    save = steps[SAVE]
    assert save["with"] == shard["Save the merged test stats"]["with"]
    download = steps["Download every part's test stats cache"]
    assert download["with"] == shard["Download every part's test stats cache"]["with"]
    assert names.index("Download every part's test stats cache") < names.index(SAVE)
    assert names.index(SAVE) < names.index("Merge the shard reports")
    results = dict.fromkeys(jobs["mutation"]["needs"], "success")
    for step in (download, save):
        condition = step["if"].partition(" && steps.")[0]
        assert not _runs(condition, results, RUN)
        assert _runs(condition, results | {"mutation-shard": "skipped"}, RUN)
        assert not _runs(condition, results | {"mutation-shard": "skipped", "mutation-stats": "skipped"}, RUN)
