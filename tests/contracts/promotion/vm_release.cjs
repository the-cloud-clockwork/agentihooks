const assert = require('node:assert/strict');
const test = require('node:test');
const raise = require('../../../.github/scripts/vm_release.cjs');

const FILE = 'stacks/automation-vm/agentihooks-version';
const encode = text => Buffer.from(text).toString('base64');

function fixture({ pinned = 'v2.17.1436\n', gates = [['completed', 'success']], open = [], existing = [], branchExists = false } = {}) {
  const calls = [];
  const infos = [];
  let polls = 0;
  const record = (name, result) => async params => {
    calls.push([name, params]);
    return { data: typeof result === 'function' ? result(params) : result };
  };
  const github = {
    paginate: async (method, params) => (await method(params)).data,
    rest: {
      repos: {
        getContent: record('getContent', { content: encode(pinned), sha: 'blob' }),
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
        list: record('list', params => (params.head ? existing : open)),
        create: record('create', { number: 9, html_url: 'https://github.com/the-cloud-clockwork/antoncore/pull/9' }),
        update: record('update', {}),
        merge: record('merge', { merged: true }),
      },
      actions: {
        listWorkflowRunsForRepo: record('listWorkflowRunsForRepo', [{ id: 5 }]),
        listJobsForWorkflowRun: record('listJobsForWorkflowRun', () => {
          const [status, conclusion] = gates[Math.min(polls++, gates.length - 1)];
          return [{ name: 'Gate — Required', status, conclusion }, { name: 'python-tests', status: 'completed', conclusion: 'success' }];
        }),
      },
    },
  };
  const core = { info: message => infos.push(message) };
  const named = name => calls.filter(([call]) => call === name).map(([, params]) => params);
  return { github, core, calls, named, infos, sleep: async () => {}, now: () => 0 };
}

test('a newer release raises the antoncore dev version file and merges on a green gate', async () => {
  const f = fixture();
  await raise({ github: f.github, core: f.core, release: '2.17.1453', sleep: f.sleep, now: f.now });
  assert.deepEqual(f.named('getContent'), [{ owner: 'the-cloud-clockwork', repo: 'antoncore', path: FILE, ref: 'devhead' }]);
  assert.deepEqual(f.named('createRef'), [{ owner: 'the-cloud-clockwork', repo: 'antoncore', ref: 'refs/heads/agentihooks-release/v2.17.1453', sha: 'devhead' }]);
  const [write] = f.named('createOrUpdateFileContents');
  assert.equal(write.path, FILE);
  assert.equal(write.branch, 'agentihooks-release/v2.17.1453');
  assert.equal(write.sha, 'blob');
  assert.equal(Buffer.from(write.content, 'base64').toString(), 'v2.17.1453\n');
  const [pull] = f.named('create');
  assert.equal(pull.base, 'dev');
  assert.equal(pull.head, 'agentihooks-release/v2.17.1453');
  assert.deepEqual(f.named('listWorkflowRunsForRepo')[0].head_sha, 'raised');
  assert.deepEqual(f.named('merge'), [{ owner: 'the-cloud-clockwork', repo: 'antoncore', pull_number: 9, sha: 'raised', merge_method: 'squash' }]);
});

test('an equal or older release writes nothing', async () => {
  for (const release of ['v2.17.1436', '2.17.1435', 'v2.16.2000']) {
    const f = fixture();
    await raise({ github: f.github, core: f.core, release, sleep: f.sleep, now: f.now });
    assert.deepEqual(f.calls.map(([name]) => name), ['getRef', 'getContent'], release);
  }
});

test('a release that is not a stable tag is refused before any read', async () => {
  for (const release of ['v2.17.1453-rc1', 'deadbeef', '']) {
    const f = fixture();
    await assert.rejects(raise({ github: f.github, core: f.core, release, sleep: f.sleep, now: f.now }));
    assert.deepEqual(f.calls, []);
  }
});

test('a pending gate is polled until it passes', async () => {
  const f = fixture({ gates: [['queued', null], ['in_progress', null], ['completed', 'success']] });
  await raise({ github: f.github, core: f.core, release: '2.17.1453', sleep: f.sleep, now: f.now });
  assert.equal(f.named('listJobsForWorkflowRun').length, 3);
  assert.equal(f.named('merge').length, 1);
});

test('a red gate fails without merging and leaves the pull request open', async () => {
  const f = fixture({ gates: [['completed', 'failure']] });
  await assert.rejects(raise({ github: f.github, core: f.core, release: '2.17.1453', sleep: f.sleep, now: f.now }), /Gate — Required/);
  assert.deepEqual(f.named('merge'), []);
  assert.deepEqual(f.named('update'), []);
});

test('a gate still pending at the deadline fails without merging', async () => {
  const f = fixture({ gates: [['in_progress', null]] });
  let clock = 0;
  await assert.rejects(raise({ github: f.github, core: f.core, release: '2.17.1453', sleep: f.sleep, now: () => (clock += 60 * 60 * 1000) }), /did not finish/);
  assert.deepEqual(f.named('merge'), []);
});

test('older raise pull requests are closed and other pull requests are left alone', async () => {
  const repo = { full_name: 'the-cloud-clockwork/antoncore' };
  const open = [
    { number: 4, head: { ref: 'agentihooks-release/v2.17.1440', repo } },
    { number: 6, head: { ref: 'engineer-1', repo } },
  ];
  const f = fixture({ open });
  await raise({ github: f.github, core: f.core, release: '2.17.1453', sleep: f.sleep, now: f.now });
  assert.deepEqual(f.named('update').map(params => [params.pull_number, params.state]), [[4, 'closed']]);
  assert.ok(f.named('deleteRef').some(params => params.ref === 'heads/agentihooks-release/v2.17.1440'));
});

test('a newer open raise pull request is left open when an older release runs after it', async () => {
  const repo = { full_name: 'the-cloud-clockwork/antoncore' };
  const open = [{ number: 11, head: { ref: 'agentihooks-release/v2.17.1460', repo } }];
  const f = fixture({ open });
  await raise({ github: f.github, core: f.core, release: '2.17.1455', sleep: f.sleep, now: f.now });
  assert.deepEqual(f.named('update'), []);
  assert.ok(!f.named('deleteRef').some(params => params.ref === 'heads/agentihooks-release/v2.17.1460'));
});

test('a rerun resets the existing raise branch and reuses its open pull request', async () => {
  const existing = [{ number: 12, html_url: 'https://github.com/the-cloud-clockwork/antoncore/pull/12' }];
  const f = fixture({ existing, branchExists: true });
  await raise({ github: f.github, core: f.core, release: '2.17.1453', sleep: f.sleep, now: f.now });
  assert.deepEqual(f.named('updateRef'), [{ owner: 'the-cloud-clockwork', repo: 'antoncore', ref: 'heads/agentihooks-release/v2.17.1453', sha: 'devhead', force: true }]);
  assert.equal(Buffer.from(f.named('createOrUpdateFileContents')[0].content, 'base64').toString(), 'v2.17.1453\n');
  assert.deepEqual(f.named('create'), []);
  assert.equal(f.named('merge')[0].pull_number, 12);
});
