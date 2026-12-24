const assert = require('node:assert/strict');
const test = require('node:test');
const raise = require('../../../.github/scripts/vm_release.cjs');

const FILE = 'stacks/automation-vm/agentihooks-version';
const API = { owner: 'the-cloud-clockwork', repo: 'antoncore' };
const REPO = { full_name: 'the-cloud-clockwork/antoncore' };
const encode = text => Buffer.from(text).toString('base64');
const raisePull = (number, tag, login = 'tcc-main-ci[bot]') => ({ number, user: { login }, created_at: new Date().toISOString(),
  html_url: `https://github.com/the-cloud-clockwork/antoncore/pull/${number}`,
  head: { ref: `agentihooks-release/${tag}`, sha: `head${number}`, repo: REPO } });

function fixture({ pinned = 'v2.17.1436\n', raisedPin = 'v2.17.1453\n', open = [], branchExists = false, files = [FILE],
  gate = ['completed', 'success'], runs = [{ id: 5, status: gate[0] }], refusal = null } = {}) {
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
        merge: async params => {
          calls.push(['merge', params]);
          if (refusal) throw Object.assign(new Error('Merge refused'), { status: refusal });
          return { data: { sha: 'merged' } };
        },
        listFiles: record('listFiles', files.map(filename => ({ filename }))),
      },
      actions: {
        listWorkflowRunsForRepo: record('listWorkflowRunsForRepo', runs),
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

test('a pinned commit is left alone and named, with no pull request read, merged or raised', async () => {
  const commit = '9faf4c7ab4e6a1d84200b83cd1697bd81b79258b';
  const f = fixture({ pinned: `${commit}\n`, open: [raisePull(4, 'v2.17.1440')], raisedPin: 'v2.17.1440\n' });
  const said = [];
  await raise({ github: f.github, core: { info: line => said.push(line) }, release: '2.17.1453' });
  assert.deepEqual(f.calls.map(([name]) => name), ['getRef', 'getContent']);
  assert.equal(said.length, 1);
  assert.match(said[0], new RegExp(`pins the commit ${commit}.*v2\\.17\\.1453`));
});

test('a pin that is neither a stable tag nor a full commit hash still fails the run', async () => {
  for (const pinned of ['dev', '9faf4c7ab', '9FAF4C7AB4E6A1D84200B83CD1697BD81B79258B', '9faf4c7ab4e6a1d84200b83cd1697bd81b79258b0']) {
    const f = fixture({ pinned: `${pinned}\n` });
    await assert.rejects(raise({ github: f.github, core: f.core, release: '2.17.1453' }), /Not a stable release tag/);
    assert.deepEqual(f.named('create'), [], pinned);
  }
});

test('a red older raise is closed for the newer release and other pull requests are left alone', async () => {
  const f = fixture({ open: [raisePull(4, 'v2.17.1440'), { number: 6, head: { ref: 'engineer-1', repo: REPO } }],
    raisedPin: 'v2.17.1440\n', gate: ['completed', 'failure'] });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.equal(f.named('create').length, 1);
  assert.deepEqual(f.named('merge'), []);
  assert.deepEqual(f.named('update').map(params => [params.pull_number, params.state]), [[4, 'closed']]);
  assert.deepEqual(f.named('deleteRef').map(params => params.ref), ['heads/agentihooks-release/v2.17.1440']);
});

test('a green older raise is merged before the newer release is raised on the merged head', async () => {
  const f = fixture({ open: [raisePull(4, 'v2.17.1440')], raisedPin: 'v2.17.1440\n' });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('merge').map(params => params.pull_number), [4]);
  assert.deepEqual(f.named('update'), []);
  assert.deepEqual(f.named('createRef'), [{ ...API, ref: 'refs/heads/agentihooks-release/v2.17.1453', sha: 'merged' }]);
  const order = f.calls.map(([name]) => name);
  assert.ok(order.indexOf('merge') < order.indexOf('createRef'));
});

test('an older raise whose gate still runs stays open and holds back the newer release', async () => {
  for (const options of [{ gate: ['in_progress', null] }, { gate: ['queued', null] }, { runs: [] }]) {
    const f = fixture({ open: [raisePull(4, 'v2.17.1440')], raisedPin: 'v2.17.1440\n', ...options });
    await raise({ github: f.github, core: f.core, release: '2.17.1453' });
    for (const write of ['createRef', 'updateRef', 'createOrUpdateFileContents', 'create', 'update', 'merge', 'deleteRef']) {
      assert.deepEqual(f.named(write), [], `${JSON.stringify(options)} ${write}`);
    }
  }
});

test('an older raise whose gate never started within an hour is replaced', async () => {
  const stale = { ...raisePull(4, 'v2.17.1440'), created_at: new Date(Date.now() - 61 * 60 * 1000).toISOString() };
  const f = fixture({ open: [stale], raisedPin: 'v2.17.1440\n', runs: [] });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.equal(f.named('create').length, 1);
  assert.deepEqual(f.named('update').map(params => params.pull_number), [4]);
});

test('a green raise GitHub refuses to merge is replaced by the newer release and the run still fails', async () => {
  for (const refusal of [405, 409]) {
    const f = fixture({ open: [raisePull(4, 'v2.17.1440')], raisedPin: 'v2.17.1440\n', refusal });
    await assert.rejects(raise({ github: f.github, core: f.core, release: '2.17.1453' }), { status: refusal });
    assert.equal(f.named('create').length, 1);
    assert.deepEqual(f.named('update').map(params => params.pull_number), [4]);
  }
  const f = fixture({ open: [raisePull(4, 'v2.17.1440')], raisedPin: 'v2.17.1440\n', refusal: 500 });
  await assert.rejects(raise({ github: f.github, core: f.core, release: '2.17.1453' }), { status: 500 });
  assert.deepEqual(f.named('update'), []);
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
