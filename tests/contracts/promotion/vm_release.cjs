const assert = require('node:assert/strict');
const test = require('node:test');
const raise = require('../../../.github/scripts/vm_release.cjs');

const FILE = 'stacks/automation-vm/agentihooks-version';
const API = { owner: 'the-cloud-clockwork', repo: 'antoncore' };
const REPO = { full_name: 'the-cloud-clockwork/antoncore' };
const encode = text => Buffer.from(text).toString('base64');
const raisePull = (number, tag) => ({ number, html_url: `https://github.com/the-cloud-clockwork/antoncore/pull/${number}`,
  head: { ref: `agentihooks-release/${tag}`, repo: REPO } });

function fixture({ pinned = 'v2.17.1436\n', open = [], branchExists = false } = {}) {
  const calls = [];
  const record = (name, result) => async params => {
    calls.push([name, params]);
    return { data: result };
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
        list: record('list', open),
        create: record('create', { number: 9, html_url: 'https://github.com/the-cloud-clockwork/antoncore/pull/9' }),
        update: record('update', {}),
        merge: record('merge', {}),
      },
    },
  };
  const named = name => calls.filter(([call]) => call === name).map(([, params]) => params);
  return { github, core: { info: () => {} }, calls, named };
}

test('a newer release raises the antoncore dev version file through a pull request into dev', async () => {
  const f = fixture();
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('getContent'), [{ ...API, path: FILE, ref: 'devhead' }]);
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
    assert.deepEqual(f.calls.map(([name]) => name), ['getRef', 'getContent'], release);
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
  const f = fixture({ open: [raisePull(4, 'v2.17.1440'), { number: 6, head: { ref: 'engineer-1', repo: REPO } }] });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('update').map(params => [params.pull_number, params.state]), [[4, 'closed']]);
  assert.deepEqual(f.named('deleteRef').map(params => params.ref), ['heads/agentihooks-release/v2.17.1440']);
});

test('an older release run after a newer open raise writes nothing', async () => {
  const f = fixture({ open: [raisePull(11, 'v2.17.1460')] });
  await raise({ github: f.github, core: f.core, release: '2.17.1455' });
  assert.deepEqual(f.calls.map(([name]) => name), ['getRef', 'getContent', 'list']);
});

test('a rerun resets the existing raise branch and reuses its open pull request', async () => {
  const f = fixture({ open: [raisePull(12, 'v2.17.1453')], branchExists: true });
  await raise({ github: f.github, core: f.core, release: '2.17.1453' });
  assert.deepEqual(f.named('updateRef'), [{ ...API, ref: 'heads/agentihooks-release/v2.17.1453', sha: 'devhead', force: true }]);
  assert.equal(Buffer.from(f.named('createOrUpdateFileContents')[0].content, 'base64').toString(), 'v2.17.1453\n');
  assert.deepEqual(f.named('create'), []);
  assert.deepEqual(f.named('update'), []);
});
