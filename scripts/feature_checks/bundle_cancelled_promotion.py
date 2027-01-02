import os
import subprocess
from pathlib import Path
from typing import Any, cast

from hooks.context import profile_chain

RECORDS = r"""{"checks":[{"completed_at":"2027-01-02T00:53:29Z","conclusion":"failure","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164825014401","id":164825014401,"name":"promote","started_at":"2027-01-02T00:48:19Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164825014401"},{"completed_at":"2027-01-02T00:48:09Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164824926605","id":164824926605,"name":"gate-required","started_at":"2027-01-02T00:48:02Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164824926605"},{"completed_at":"2027-01-02T00:45:31Z","conclusion":"skipped","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164824025632","id":164824025632,"name":"promote","started_at":"2027-01-02T00:45:32Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164824025632"},{"completed_at":"2027-01-02T00:45:31Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164823897883","id":164823897883,"name":"gate-required","started_at":"2027-01-02T00:45:18Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823897883"},{"completed_at":"2027-01-02T00:44:48Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223805420/job/164823549064","id":164823549064,"name":"gate-required","started_at":"2027-01-02T00:44:37Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823549064"},{"completed_at":"2027-01-02T00:43:15Z","conclusion":"cancelled","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823199134","id":164823199134,"name":"promote","started_at":"2027-01-02T00:43:16Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823199134"},{"completed_at":"2027-01-02T00:43:15Z","conclusion":"failure","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823116332","id":164823116332,"name":"gate-required","started_at":"2027-01-02T00:43:08Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823116332"},{"completed_at":"2027-01-02T00:43:02Z","conclusion":"cancelled","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823113595","id":164823113595,"name":"video-director-mutation","started_at":"2027-01-02T00:43:02Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823113595"},{"completed_at":"2027-01-02T00:43:02Z","conclusion":"cancelled","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823112697","id":164823112697,"name":"progress-email-mutation","started_at":"2027-01-02T00:43:02Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823112697"},{"completed_at":"2027-01-02T00:43:02Z","conclusion":"cancelled","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823112587","id":164823112587,"name":"types","started_at":"2027-01-02T00:43:02Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823112587"},{"completed_at":"2027-01-02T00:43:02Z","conclusion":"cancelled","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823112440","id":164823112440,"name":"pytest-shellcheck","started_at":"2027-01-02T00:43:02Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823112440"},{"completed_at":"2027-01-02T00:43:01Z","conclusion":"cancelled","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823025719","id":164823025719,"name":"reuse","started_at":"2027-01-02T00:42:54Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823025719"},{"completed_at":"2027-01-02T00:43:02Z","conclusion":"cancelled","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53224582185/job/164823025256","id":164823025256,"name":"hive-profiles","started_at":"2027-01-02T00:42:55Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823025256"},{"completed_at":"2027-01-02T00:36:08Z","conclusion":"skipped","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164820648277","id":164820648277,"name":"video-director-mutation","started_at":"2027-01-02T00:36:08Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820648277"},{"completed_at":"2027-01-02T00:36:08Z","conclusion":"skipped","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164820648024","id":164820648024,"name":"progress-email-mutation","started_at":"2027-01-02T00:36:08Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820648024"},{"completed_at":"2027-01-02T00:36:07Z","conclusion":"skipped","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164820647701","id":164820647701,"name":"types","started_at":"2027-01-02T00:36:08Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820647701"},{"completed_at":"2027-01-02T00:47:54Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164820646241","id":164820646241,"name":"pytest-shellcheck","started_at":"2027-01-02T00:36:13Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820646241"},{"completed_at":"2027-01-02T00:36:07Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164820553670","id":164820553670,"name":"reuse","started_at":"2027-01-02T00:35:58Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820553670"},{"completed_at":"2027-01-02T00:37:24Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223818749/job/164820553392","id":164820553392,"name":"hive-profiles","started_at":"2027-01-02T00:36:01Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820553392"},{"completed_at":"2027-01-02T00:44:13Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223805420/job/164820506987","id":164820506987,"name":"tests","started_at":"2027-01-02T00:35:50Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820506987"},{"completed_at":"2027-01-02T00:36:30Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223805418/job/164820506662","id":164820506662,"name":"publish","started_at":"2027-01-02T00:35:52Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820506662"},{"completed_at":"2027-01-02T00:36:16Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223805420/job/164820506601","id":164820506601,"name":"checks","started_at":"2027-01-02T00:35:50Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820506601"},{"completed_at":"2027-01-02T00:33:35Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164819410827","id":164819410827,"name":"types","started_at":"2027-01-02T00:33:04Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164819410827"},{"completed_at":"2027-01-02T00:33:41Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164819410737","id":164819410737,"name":"video-director-mutation","started_at":"2027-01-02T00:33:03Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164819410737"},{"completed_at":"2027-01-02T00:33:08Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164819410730","id":164819410730,"name":"progress-email-mutation","started_at":"2027-01-02T00:32:57Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164819410730"},{"completed_at":"2027-01-02T00:45:11Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164819410663","id":164819410663,"name":"pytest-shellcheck","started_at":"2027-01-02T00:33:14Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164819410663"},{"completed_at":"2027-01-02T00:34:30Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164818998323","id":164818998323,"name":"hive-profiles","started_at":"2027-01-02T00:31:46Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164818998323"},{"completed_at":"2027-01-02T00:32:40Z","conclusion":"success","details_url":"https://github.com/the-cloud-clockwork/agentihooks-bundle/actions/runs/53223340801/job/164818998169","id":164818998169,"name":"reuse","started_at":"2027-01-02T00:32:29Z","status":"completed","url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164818998169"}],"jobs":[{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820553392","conclusion":"success","id":164820553392,"name":"hive-profiles","run_id":53223818749,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820553670","conclusion":"success","id":164820553670,"name":"reuse","run_id":53223818749,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820646241","conclusion":"success","id":164820646241,"name":"pytest-shellcheck","run_id":53223818749,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820647701","conclusion":"skipped","id":164820647701,"name":"types","run_id":53223818749,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820648024","conclusion":"skipped","id":164820648024,"name":"progress-email-mutation","run_id":53223818749,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164820648277","conclusion":"skipped","id":164820648277,"name":"video-director-mutation","run_id":53223818749,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164824926605","conclusion":"success","id":164824926605,"name":"gate-required","run_id":53223818749,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164825014401","conclusion":"failure","id":164825014401,"name":"promote","run_id":53223818749,"status":"completed"}],"cancelledJobs":[{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823025256","conclusion":"cancelled","id":164823025256,"name":"hive-profiles","run_id":53224582185,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823025719","conclusion":"cancelled","id":164823025719,"name":"reuse","run_id":53224582185,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823112440","conclusion":"cancelled","id":164823112440,"name":"pytest-shellcheck","run_id":53224582185,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823112587","conclusion":"cancelled","id":164823112587,"name":"types","run_id":53224582185,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823112697","conclusion":"cancelled","id":164823112697,"name":"progress-email-mutation","run_id":53224582185,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823113595","conclusion":"cancelled","id":164823113595,"name":"video-director-mutation","run_id":53224582185,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823116332","conclusion":"failure","id":164823116332,"name":"gate-required","run_id":53224582185,"status":"completed"},{"check_run_url":"https://api.github.com/repos/the-cloud-clockwork/agentihooks-bundle/check-runs/164823199134","conclusion":"cancelled","id":164823199134,"name":"promote","run_id":53224582185,"status":"completed"}],"run":{"conclusion":"cancelled","event":"workflow_dispatch","head_repository":{"full_name":"the-cloud-clockwork/agentihooks-bundle"},"head_sha":"d46c84ef95933ac8714a4b2217b764f9183a88bf","id":53224582185,"path":".github/workflows/tests.yml","repository":{"full_name":"the-cloud-clockwork/agentihooks-bundle"},"status":"completed"}}"""

REPLAY = r"""const assert = require('node:assert/strict');
const fs = require('node:fs');
const promote = require(process.argv[1]);
const recorded = JSON.parse(fs.readFileSync(0, 'utf8'));

function fixture(change) {
  const { checks, jobs, cancelledJobs, run } = structuredClone(recorded);
  const own = jobs.find(job => job.name === 'promote');
  own.status = 'in_progress';
  own.conclusion = null;
  Object.assign(checks.find(check => check.url === own.check_run_url), { status: 'in_progress', conclusion: null });
  change({ checks, jobs, cancelledJobs, run });
  const repository = 'the-cloud-clockwork/agentihooks-bundle';
  const context = {
    repo: { owner: 'the-cloud-clockwork', repo: 'agentihooks-bundle' },
    eventName: 'workflow_dispatch', ref: 'refs/heads/dev', sha: run.head_sha,
    runId: 53223818749, serverUrl: 'https://github.com',
    payload: { repository: { full_name: repository } },
  };
  const pull = {
    number: 859, html_url: 'offline',
    head: { sha: 'snapshot', repo: { full_name: repository } },
    base: { ref: 'main' }, mergeable: true, mergeable_state: 'clean',
  };
  let merges = 0;
  const data = value => async () => ({ data: value });
  const rest = {
    repos: {
      getCommit: async ({ ref }) => ({ data: {
        sha: ref, commit: { tree: { sha: ref === 'main' ? 'old' : 'graded-tree' } },
      } }),
      listCommitStatusesForRef: data([]),
    },
    actions: {
      listJobsForWorkflowRun: async ({ run_id }) => {
        assert.ok([context.runId, run.id].includes(run_id));
        return { data: run_id === context.runId ? jobs : cancelledJobs };
      },
      getWorkflowRun: async ({ run_id }) => {
        assert.equal(run_id, run.id);
        return { data: run };
      },
    },
    checks: { listForRef: data(checks) },
    git: {
      getRef: data({ object: { sha: 'snapshot' } }),
      getCommit: data({ tree: { sha: 'graded-tree' }, parents: [{ sha: 'main' }] }),
      deleteRef: data({}),
    },
    pulls: {
      list: data([pull]), get: data(pull),
      merge: async () => { merges++; return { data: { merged: true, sha: 'merged' } }; },
    },
  };
  const summary = { addHeading() { return this; }, addTable() { return this; }, async write() {} };
  return {
    input: {
      github: { rest, paginate: async (method, args) => (await method(args)).data },
      context, core: { setOutput() {}, summary }, sleep: async () => {},
    },
    merges: () => merges,
  };
}

(async () => {
  const green = fixture(() => {});
  await promote(green.input);
  assert.equal(green.merges(), 1);
  for (const change of [
    ({ jobs }) => { jobs.find(job => job.name === 'gate-required').conclusion = 'failure'; },
    ({ jobs }) => { jobs.splice(jobs.findIndex(job => job.name === 'gate-required'), 1); },
    ({ cancelledJobs }) => { cancelledJobs.find(job => job.name === 'types').conclusion = 'failure'; },
  ]) {
    const red = fixture(change);
    await assert.rejects(promote(red.input), /four minutes/);
    assert.equal(red.merges(), 0);
  }
  process.stdout.write('passed');
})().catch(error => { console.error(error.message); process.exitCode = 1; });
"""


def replayed(replay: str, records: str = "") -> bool:
    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    if bundle is None:
        return False
    script = bundle / ".github/scripts/promote.cjs"
    if not script.is_file():
        return False
    try:
        result = subprocess.run(
            ["node", "-e", replay, str(script.resolve())],
            input=records,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout == "passed"


def check() -> bool:
    return replayed(REPLAY, RECORDS)
