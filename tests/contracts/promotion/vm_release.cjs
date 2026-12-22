const assert = require('node:assert/strict');
const test = require('node:test');
const raise = require('../../../.github/scripts/vm_release.cjs');

const FILE = 'stacks/automation-vm/agentihooks-version';
const API = { owner: 'the-cloud-clockwork', repo: 'antoncore' };
const REPO = { full_name: 'the-cloud-clockwork/antoncore' };
const encode = text => Buffer.from(text).toString('base64');
const raisePull = (number, tag, login = 'tcc-main-ci[bot]') => ({ number, user: { login },
  html_url: `https://github.com/the-cloud-clockwork/antoncore/pull/${number}`,
  head: { ref: `agentihooks-release/${tag}`, sha: `head${number}`, repo: REPO } });

function fixture({ pinned = 'v2.17.1436\n', raisedPin = 'v2.17.1453\n', open = [], branchExists = false, files = [FILE],
  gate = ['completed', 'success'] } = {}) {
  const calls = [];
  const record = (name, result) => async params => {
    calls.push([name, params]);
    return { data: result };
  };
  const github = {
    paginate: async (method, params) => (await method(params)).data,
    rest: {
      repos: {
        getContent: async params => {
          calls.push(['getContent', params]);
          return { data: { content: encode(params.ref === 'devhead' ? pinned : raisedPin), sha: 'blob' } };
        },
        createOrUpdateFileContents: record('createOrUpdateFileContents', { commit: { sha: 'raised' } }),
      },
      git: {
        getRef: record('getRef', { object: { sha: 'devhead' } }),
        createRef: async params => {
          calls.push(['createRef', params]);
          if (branchExists) throw Object.assign(new Error('Reference already exists'), { status: 422 });
          return { data: {} };
        },
        updateRef: record('updateRef', {}),
        deleteRef: record('deleteRef', {}),
      },
      pulls: {
        list: record('list', open),
        create: record('create', { number: 9, html_url: 'https://github.com/the-cloud-clockwork/antoncore/pull/9' }),
        update: record('update', {}),
        merge: record('merge', {}),
        listFiles: record('listFiles', files.map(filename => ({ filename }))),
      },
      actions: {
        listWorkflowRunsForRepo: record('listWorkflowRunsForRepo', [{ id: 5 }]),
        listJobsForWorkflowRun: record('listJobsForWorkflowRun', [{ name: 'Gate — Required', status: gate[0], conclusion: gate[1] }]),
      },
    },
  };
  const named = name => calls.filter(([call]) => call === name).map(([, params]) => params);
  return { github, core: { info: () => {} }, calls, named };
}

test('a newer release raises the antoncore dev version file through a pull request into dev', async () => {
  const f = fixture();
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('getContent')[0], { ...API, path: FILE, ref: 'devhead' });
  assert.deepEqual(f.named('createRef'), [{ ...API, ref: 'refs/heads/agentihooks-release/v2.17.1453', sha: 'devhead' }]);
  const [write] = f.named('createOrUpdateFileContents');
  assert.equal(write.path, FILE);
  assert.equal(write.branch, 'agentihooks-release/v2.17.1453');
  assert.equal(write.sha, 'blob');
  assert.equal(Buffer.from(write.content, 'base64').toString(), 'v2.17.1453\n');
  const [pull] = f.named('create');
  assert.equal(pull.base, 'dev');
  assert.equal(pull.head, 'agentihooks-release/v2.17.1453');
  assert.deepEqual(f.named('merge'), []);
});

test('an equal or older release writes nothing', async () => {
  for (const release of ['v2.17.1436', '2.17.1435', 'v2.16.2000']) {
    const f = fixture();
    await raise({ github: f.github, core: f.core, release });
    assert.deepEqual(f.calls.map(([name]) => name), ['getRef', 'getContent', 'list'], release);
  }
});

test('a release that is not a stable tag is refused before any read', async () => {
  for (const release of ['v2.17.1453-rc1', 'deadbeef', '']) {
    const f = fixture();
    await assert.rejects(raise({ github: f.github, core: f.core, release }));
    assert.deepEqual(f.calls, []);
  }
});

test('older raise pull requests are closed and other pull requests are left alone', async () => {
  const f = fixture({ open: [raisePull(4, 'v2.17.1440'), { number: 6, head: { ref: 'engineer-1', repo: REPO } }],
    gate: ['in_progress', null] });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('update').map(params => [params.pull_number, params.state]), [[4, 'closed']]);
  assert.deepEqual(f.named('deleteRef').map(params => params.ref), ['heads/agentihooks-release/v2.17.1440']);
});

test('an open raise for the same or a newer release is never rewritten', async () => {
  for (const tag of ['v2.17.1455', 'v2.17.1460']) {
    const f = fixture({ open: [raisePull(11, tag)], gate: ['in_progress', null] });
    await raise({ github: f.github, core: f.core, release: '2.17.1455' });
    for (const write of ['createRef', 'updateRef', 'createOrUpdateFileContents', 'create', 'update', 'merge']) {
      assert.deepEqual(f.named(write), [], `${tag} ${write}`);
    }
  }
});

test('an existing raise branch without a pull request is reset to the dev head', async () => {
  const f = fixture({ branchExists: true });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('updateRef'), [{ ...API, ref: 'heads/agentihooks-release/v2.17.1453', sha: 'devhead', force: true }]);
  assert.equal(f.named('create').length, 1);
});

test('a raise whose Gate Required passed on its head is squash merged at that head', async () => {
  const f = fixture({ open: [raisePull(12, 'v2.17.1453')] });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('listWorkflowRunsForRepo')[0].head_sha, 'head12');
  assert.deepEqual(f.named('merge'), [{ ...API, pull_number: 12, sha: 'head12', merge_method: 'squash' }]);
  assert.deepEqual(f.named('deleteRef').map(params => params.ref), ['heads/agentihooks-release/v2.17.1453']);
});

test('a raise is never merged on a red or pending gate, by another author or with other files', async () => {
  const cases = [
    { gate: ['completed', 'failure'] },
    { gate: ['in_progress', null] },
    { open: [raisePull(12, 'v2.17.1453', 'someone')] },
    { files: [FILE, '.github/workflows/ci-validate.yml'] },
    { raisedPin: 'v2.17.1452\n' },
  ];
  for (const options of cases) {
    const f = fixture({ open: [raisePull(12, 'v2.17.1453')], ...options });
    await raise({ github: f.github, core: f.core, release: '2.17.1453' });
    assert.deepEqual(f.named('merge'), [], JSON.stringify(options));
  }
});

test('a raise is merged on a gate behind the protected executor and never on a lookalike', async () => {
  const called = { path: 'the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main', ref: 'refs/heads/main' };
  for (const [referenced_workflows, merges] of [[[called], 1], [[], 0], [[{ ...called, ref: 'refs/heads/dev' }], 0]]) {
    const f = fixture({ open: [raisePull(12, 'v2.17.1453')] });
    f.github.rest.actions.listJobsForWorkflowRun = async () => ({ data: ['admission', 'execute', 'execute_job'].map(part => ({
      name: `Gate — Required / ${part}`, status: 'completed', conclusion: part === 'execute' ? 'skipped' : 'success' })) });
    f.github.rest.actions.getWorkflowRun = async () => ({ data: { referenced_workflows } });
    await raise({ github: f.github, core: f.core, release: '2.17.1453' });
    assert.equal(f.named('merge').length, merges);
  }
});

test('a green raise that is not newer than the pin is never merged', async () => {
  const f = fixture({ pinned: 'v2.17.1460\n', open: [raisePull(12, 'v2.17.1453')] });
  await raise({ github: f.github, core: f.core, release: '2.17.1460' });
  assert.deepEqual(f.named('merge'), []);
});
