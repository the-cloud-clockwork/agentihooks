from scripts.feature_checks import bundle_cancelled_promotion

REPLAY = r"""const assert = require('node:assert/strict');
const promote = require(process.argv[1]);

const serverError = () => Object.assign(new Error('Unexpected end of JSON input'), { status: 500 });
const refusal = () => Object.assign(new Error('Refused'), { status: 422 });

function fixture({ error, failures, landed = false, foreign = false }) {
  const repository = 'the-cloud-clockwork/agentihooks-bundle';
  const context = {
    repo: { owner: 'the-cloud-clockwork', repo: 'agentihooks-bundle' },
    eventName: 'workflow_dispatch', ref: 'refs/heads/dev', sha: 'graded',
    runId: 17, serverUrl: 'https://github.com',
    payload: { repository: { full_name: repository } },
  };
  const pull = {
    number: 23, html_url: 'offline',
    head: { sha: 'snapshot', repo: { full_name: repository } },
    base: { ref: 'main' }, mergeable: true, mergeable_state: 'clean',
  };
  const runs = `https://github.com/${repository}/actions/runs/17/job/`;
  const gate = { name: 'gate-required', status: 'completed', conclusion: 'success', url: 'check/1', details_url: `${runs}1` };
  const own = { name: 'promote', status: 'in_progress', conclusion: null, url: 'check/2', details_url: `${runs}2` };
  const jobs = [gate, own].map((check, index) => ({ ...check, id: index + 1, run_id: 17, check_run_url: check.url }));
  const seen = { creates: 0, pulls: 0, merges: 0, waited: 0 };
  const data = value => async () => ({ data: value });
  const rest = {
    repos: {
      getCommit: async ({ ref }) => ({ data: {
        sha: ref, commit: { tree: { sha: ref === 'main' ? 'old' : 'graded-tree' } },
      } }),
      listCommitStatusesForRef: data([]),
    },
    actions: { listJobsForWorkflowRun: data(jobs) },
    checks: { listForRef: data([gate, own]) },
    git: {
      getRef: async () => { throw Object.assign(new Error('Not Found'), { status: 404 }); },
      createCommit: data({ sha: 'snapshot' }), createRef: data({}), deleteRef: data({}),
      getCommit: data({ tree: { sha: 'graded-tree' }, parents: [{ sha: 'main' }] }),
    },
    pulls: {
      list: async () => ({ data: [
        ...foreign && seen.creates ? [{ ...pull, head: { ...pull.head, sha: 'other' } }] : [],
        ...seen.pulls ? [pull] : [],
      ] }),
      get: data(pull),
      create: async () => {
        const fails = ++seen.creates <= failures;
        if (!fails || landed) seen.pulls++;
        if (fails) throw error();
        return { data: pull };
      },
      merge: async () => { seen.merges++; return { data: { merged: true, sha: 'merged' } }; },
    },
  };
  const summary = { addHeading() { return this; }, addTable() { return this; }, async write() {} };
  return {
    seen,
    input: {
      github: { rest, paginate: async (method, args) => (await method(args)).data },
      context, core: { setOutput() {}, summary },
      sleep: async ms => { seen.waited += ms; }, now: () => seen.waited,
    },
  };
}

(async () => {
  const once = fixture({ error: serverError, failures: 1 });
  await promote(once.input);
  assert.deepEqual([once.seen.creates, once.seen.pulls, once.seen.merges], [2, 1, 1]);

  const made = fixture({ error: serverError, failures: 1, landed: true });
  await promote(made.input);
  assert.deepEqual([made.seen.creates, made.seen.pulls, made.seen.merges], [1, 1, 1]);

  const beside = fixture({ error: serverError, failures: 1, foreign: true });
  await promote(beside.input);
  assert.deepEqual([beside.seen.creates, beside.seen.pulls, beside.seen.merges], [2, 1, 1]);

  const refused = fixture({ error: refusal, failures: Infinity });
  await assert.rejects(promote(refused.input), /Refused/);
  assert.deepEqual(refused.seen, { creates: 1, pulls: 0, merges: 0, waited: 0 });

  const endless = fixture({ error: serverError, failures: Infinity });
  await assert.rejects(promote(endless.input), /Unexpected end of JSON input/);
  assert.deepEqual([endless.seen.creates, endless.seen.pulls, endless.seen.merges], [4, 0, 0]);
  assert.ok(endless.seen.waited < 60000);
  process.stdout.write('passed');
})().catch(error => { console.error(error.message); process.exitCode = 1; });
"""


def check() -> bool:
    return bundle_cancelled_promotion.replayed(REPLAY)
