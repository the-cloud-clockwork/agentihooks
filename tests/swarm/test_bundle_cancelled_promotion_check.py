import subprocess
from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import bundle_cancelled_promotion
from scripts.swarm import fresh_proof


@pytest.mark.feature("bundle-cancelled-promotion-fresh-proof")
def test_bundle_cancelled_promotion_check_is_registered() -> None:
    assert fresh_proof.CHECKS["bundle-cancelled-promotion"] is bundle_cancelled_promotion.check


POLICY = r"""
module.exports = async ({github, context, sleep}) => {
  const look = async () => (await github.rest.pulls.list({})).data.find(({head}) => head.sha === 'snapshot');
  let pull = await look();
  for (let tries = 0; !pull; tries++) {
    try {
      pull = (await github.rest.pulls.create({})).data;
    } catch (error) {
      if (!(error.status >= 500) || tries === 3) throw error;
      await sleep(5000);
      pull = await look();
    }
  }
  const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRun, {run_id: context.runId});
  const checks = await github.paginate(github.rest.checks.listForRef, {});
  const bad = checks.find(check => check.name === 'gate-required' && check.conclusion === 'failure');
  if (bad) {
    const foreign = Number(/runs\/(\d+)/.exec(bad.details_url)[1]);
    const run = (await github.rest.actions.getWorkflowRun({run_id: foreign})).data;
    const cancelledJobs = await github.paginate(github.rest.actions.listJobsForWorkflowRun, {run_id: foreign});
    if (!jobs.some(job => job.name === 'gate-required' && job.conclusion === 'success') ||
        cancelledJobs.some(job => job.name === 'types' && job.conclusion === 'failure') ||
        run.conclusion !== 'cancelled') throw new Error('four minutes');
  }
  await github.rest.pulls.merge({});
};
"""


def bundle(root: Path, source: str = POLICY) -> Path:
    script = root / ".github/scripts/promote.cjs"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(source)
    return root


@pytest.mark.feature("bundle-cancelled-promotion-fresh-proof")
def test_replay_checks_loaded_script_and_rejects_lost_protections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = bundle(tmp_path)
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: root)
    assert bundle_cancelled_promotion.check()
    script = root / ".github/scripts/promote.cjs"
    for broken in (
        "module.exports = async ({github}) => { await github.rest.pulls.merge({}); };",
        "module.exports = async () => { throw new Error('four minutes'); };",
        POLICY.replace("cancelledJobs.some(job => job.name === 'types' && job.conclusion === 'failure')", "false"),
        POLICY.replace(
            "!jobs.some(job => job.name === 'gate-required' && job.conclusion === 'success')",
            "jobs.some(job => job.name === 'gate-required' && job.conclusion === 'failure')",
        ),
    ):
        script.write_text(broken)
        assert not bundle_cancelled_promotion.check()
    script.write_text("throw new Error('unreadable module');")
    assert not bundle_cancelled_promotion.check()


@pytest.mark.feature("bundle-cancelled-promotion-fresh-proof")
def test_replay_refuses_missing_bundle_script_or_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: None)
    assert not bundle_cancelled_promotion.check()
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: tmp_path)
    assert not bundle_cancelled_promotion.check()
    bundle(tmp_path)

    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("node")

    monkeypatch.setattr(subprocess, "run", missing)
    assert not bundle_cancelled_promotion.check()


@pytest.mark.feature("bundle-cancelled-promotion-fresh-proof")
def test_replay_timeout_and_missing_success_output_refuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = bundle(tmp_path)
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: root)

    def timed_out(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("node", 10)

    monkeypatch.setattr(subprocess, "run", timed_out)
    assert not bundle_cancelled_promotion.check()
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess("node", 0, ""))
    assert not bundle_cancelled_promotion.check()
