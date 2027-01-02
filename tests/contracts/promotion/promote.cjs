const assert = require('node:assert/strict');
const test = require('node:test');
const promote = require('../../../.github/scripts/promote.cjs');

const LAB_APP = 5243008;
const GRADED = '9'.repeat(40);

const labCheck = (fields = {}) => ({ id: 950, name: 'Gate — Required', app: { id: LAB_APP }, status: 'completed',
  conclusion: 'success', html_url: 'https://github.com/owner/repo/runs/950', ...fields });

const pageSize = per_page => Math.min(per_page ?? 30, 100);

const servedPage = (items, { page = 1, per_page }) => {
  const size = pageSize(per_page);
  return items.slice((page - 1) * size, page * size);
};

const gateRun = (id, { head, sha = head, ...fields } = {}) => ({ id, path: '.github/workflows/test.yml', event: 'workflow_dispatch',
  head_branch: 'dev', head_repository: { full_name: 'owner/repo' }, actor: { login: 'tcc-main-ci[bot]' }, head_sha: sha,
  display_title: head === sha ? `Tests since ${'0'.repeat(40)}` : `Tests of ${head} since ${'0'.repeat(40)}`,
  workflow_id: 10, run_number: id, created_at: '2026-10-28T01:00:00Z', ...fields });
const roundOf = (method, args, actions, short = 'success') => {
  if (method === actions.listWorkflowRuns && args.workflow_id === 'dev-push.yml') {
    return [{ id: 50, head_sha: args.head_sha, event: 'push', head_branch: 'dev' }];
  }
  return method === actions.listJobsForWorkflowRun && args.run_id === 50 ?
    [{ name: 'Short set', run_id: 50, status: 'completed', conclusion: short }] : null;
};

function fixture(options = {}) {
  const writes = [];
  const refs = [];
  const outputs = {};
  const infos = [];
  const context = {
    repo: { owner: 'owner', repo: 'repo' }, eventName: 'workflow_dispatch', ref: 'refs/heads/dev',
    actor: 'tcc-main-ci[bot]', sha: GRADED, payload: { repository: { full_name: 'owner/repo' } },
    serverUrl: 'https://github.com', runId: 42,
    ...options.context,
  };
  const gate = context.runId;
  context.runId = 1000 + gate;
  context.payload = { inputs: { head: context.sha, gate: `${gate}` }, ...context.payload };
  context.payload.inputs = { gate: `${gate}`, ...context.payload.inputs };
  const run = gateRun(gate, { head: context.payload.inputs.head, sha: context.sha, ...options.gate });
  const commit = (sha, tree, message = '') => ({ sha, commit: { tree: { sha: tree }, message } });
  const pull = { number: 7, head: { sha: options.pullHead || 'snapshot', repo: { full_name: 'owner/repo' } },
    base: { ref: 'main' }, html_url: 'https://github.com/owner/repo/pull/7' };
  const runUrl = `https://github.com/owner/repo/actions/runs/${gate}`;
  const jobs = [{ id: 71, run_id: gate, name: 'Promotion ready', status: 'completed', conclusion: 'success' },
    { id: 72, run_id: gate, name: 'Gate — Required', status: 'completed', conclusion: 'success' }];
  const checks = [
    { id: 901, name: 'Gate — Required', status: 'completed', conclusion: 'success', details_url: `${runUrl}/job/72` },
    { id: 900, name: 'Promotion ready', status: 'completed', conclusion: 'success', details_url: `${runUrl}/job/71` },
  ];
  const lab = [labCheck()];
  const statuses = [];
  const pages = [];
  const grades = [];
  let elapsed = 0;
  let reads = 0;
  let readiness = 0;
  let mainReads = 0;
  const github = { rest: {
    actions: {
      getWorkflowRun: async ({ run_id }) => { assert.equal(run_id, gate); return { data: run }; },
      listWorkflowRuns: async args => ({ data: { workflow_runs: servedPage([], args) } }),
      listJobsForWorkflowRun: async args => ({ data: { jobs: servedPage(jobs, args) } }),
    },
    checks: { listForRef: async args => ({ data: { check_runs: servedPage(args.ref === 'snapshot' ?
      lab.filter(run => !args.app_id || run.app.id === args.app_id) : checks, args) } }) },
    git: {
      getTree: async () => ({ data: { tree: [{ path: '.github', sha: 'same' }] } }),
      getRef: async ({ ref }) => {
        if (ref === 'heads/dev') return { data: { object: { sha: ++reads === 1 ? options.dev || GRADED : options.moved || GRADED } } };
        if (options.snapshot || options.existing) return { data: { object: { sha: options.snapshot || 'snapshot' } } };
        throw Object.assign(new Error('Not Found'), { status: 404 });
      },
      createCommit: async args => { refs.push(['commit', args]); return { data: { sha: 'snapshot' } }; },
      getCommit: async ({ commit_sha }) => ({ data: { sha: commit_sha, tree: { sha: commit_sha === 'snapshot' ? 'tree' : 'other' },
        parents: options.snapshotParents || [{ sha: 'main' }] } }),
      createRef: async args => { refs.push(['create', args]); },
      deleteRef: async args => {
        refs.push(['delete', args]);
        if (options.deleted) throw Object.assign(new Error(options.deleted === 422 ? 'Reference does not exist' : 'Not Found'), { status: options.deleted });
        if (options.deleteFailed) throw Object.assign(new Error('Server error'), { status: 500 });
      },
    },
    repos: {
      createCommitStatus: async args => { grades.push(args); },
      getCommit: async ({ ref }) => ({ data: ref === context.sha ? commit(context.sha, 'tree') :
        ref === 'main' && options.mainMoves && ++mainReads > 2 ? commit('moved', 'old', `Promote green dev to main (#8)\n\nGraded dev revision: ${options.mainMoves}\n`) :
        ref === 'main' ? commit('main', options.already ? 'tree' : 'old', options.promoted ? `Promote green dev to main (#6)\n\nGraded dev revision: ${options.promoted}\n` : '') : commit('rebased', options.wrongTree ? 'wrong' : 'tree') }),
      listCommitStatusesForRef: async args => ({ data: servedPage(statuses, args) }),
      compareCommits: async args => { if (args.head === 'dev') return { data: { status: 'ahead' } }; refs.push(['compare', args]); return { data: { status: options.orders?.[args.base] || options.order || 'ahead' } }; },
    },
    pulls: {
      get: async () => ({ data: { ...pull, mergeable: options.conflict ? false : true, rebaseable: !options.nonrebaseable,
        mergeable_state: options.mergeState || (options.pending || options.waitOnce && readiness++ === 0 ? 'blocked' : 'clean') } }),
      list: async () => ({ data: options.existing ? [pull] : [] }),
      create: async args => { writes.push(['create', args]); return { data: pull }; },
      update: async args => { writes.push(['update', args]); },
      merge: async args => {
        writes.push(['merge', args]);
        if (options.refused) throw new Error('Required checks are pending');
        return { data: { merged: !options.unmerged, sha: 'rebased' } };
      },
    },
  } };
  github.paginate = async (method, args, map) => {
    pages.push(args);
    const round = roundOf(method, args, github.rest.actions);
    if (round) return round;
    const lists = [github.rest.actions.listWorkflowRuns, github.rest.actions.listJobsForWorkflowRun, github.rest.checks.listForRef,
      github.rest.repos.listCommitStatusesForRef];
    if (!lists.includes(method)) throw new Error('Unexpected paginated endpoint');
    let items = [];
    let done = false;
    for (let page = 1; !done; page++) {
      const response = await method({ ...args, page });
      const data = Array.isArray(response.data) ? response.data : Object.values(response.data).find(Array.isArray);
      items = items.concat(map ? map({ ...response, data }, () => { done = true; }) : data);
      done ||= data.length < pageSize(args.per_page);
    }
    return items;
  };
  const summary = { addHeading() { return this; }, addTable() { return this; }, async write() {} };
  const core = { setOutput: (key, value) => { outputs[key] = value; }, summary, info: message => { infos.push(message); } };
  github.graphql = async () => ({ repository: { object: { statusCheckRollup: { contexts: {
    nodes: [], pageInfo: { hasNextPage: false, endCursor: null },
  } } } } });
  return { github, context, core, writes, refs, outputs, jobs, checks, lab, statuses, pages, grades, infos,
    now: () => elapsed, sleep: async ms => { elapsed += ms; } };
}

function retryFixture(kind, status = 502, completed = false) {
  const f = fixture();
  const waits = [];
  let attempts = 0;
  let written;
  const original = f.github.rest.pulls[kind];
  f.github.rest.pulls[kind] = async args => {
    attempts++;
    const response = await original(args);
    written = response.data;
    if (attempts === 1) throw Object.assign(new Error('GitHub write failed'), { status });
    return response;
  };
  const list = f.github.rest.pulls.list;
  f.github.rest.pulls.list = async args => kind === 'create' && attempts && completed ? { data: [written] } : list(args);
  const get = f.github.rest.pulls.get;
  f.github.rest.pulls.get = async args => {
    const response = await get(args);
    return { data: { ...response.data, merged: kind === 'merge' && attempts > 0 && completed,
      merge_commit_sha: kind === 'merge' && attempts > 0 && completed ? 'rebased' : null } };
  };
  const sleep = f.sleep;
  f.sleep = async ms => { waits.push(ms); await sleep(ms); };
  return { ...f, waits, attempts: () => attempts };
}

for (const kind of ['create', 'merge']) {
  for (let status = 500; status < 600; status++) {
    test(`promotion ${kind} retries a ${status} answer then succeeds`, async () => {
      const f = retryFixture(kind, status);
      await promote(f);
      assert.equal(f.attempts(), 2);
      assert.deepEqual(f.waits, [5000]);
      assert.equal(f.outputs.main, 'rebased');
    });
  }

  test(`promotion ${kind} reads a completed write after a 502 without repeating it`, async () => {
    const f = retryFixture(kind, 502, true);
    await promote(f);
    assert.equal(f.attempts(), 1);
    assert.equal(f.outputs.main, 'rebased');
  });

  test(`promotion ${kind} stops after four server errors with bounded backoff`, async () => {
    const f = retryFixture(kind);
    const write = f.github.rest.pulls[kind];
    f.github.rest.pulls[kind] = async args => {
      await write(args);
      throw Object.assign(new Error('GitHub write failed'), { status: 502 });
    };
    await assert.rejects(promote(f), /GitHub write failed/);
    assert.equal(f.attempts(), 4);
    assert.deepEqual(f.waits, [5000, 10000, 20000]);
    assert.equal(f.outputs.main, undefined);
  });

  for (const status of [undefined, 403, 404, 422, 499, 600]) {
    test(`promotion ${kind} does not retry status ${status}`, async () => {
      const f = retryFixture(kind, status);
      if (status === undefined) {
        const write = f.github.rest.pulls[kind];
        f.github.rest.pulls[kind] = async args => {
          try { return await write(args); } catch (error) { delete error.status; throw error; }
        };
      }
      await assert.rejects(promote(f), /GitHub write failed/);
      assert.equal(f.attempts(), 1);
      assert.deepEqual(f.waits, []);
      assert.equal(f.outputs.main, undefined);
    });
  }

  test(`promotion ${kind} rejects a recovered pull request with another snapshot`, async () => {
    const f = retryFixture(kind, 502, true);
    const method = kind === 'create' ? 'list' : 'get';
    const read = f.github.rest.pulls[method];
    f.github.rest.pulls[method] = async args => {
      const response = await read(args);
      if (!f.attempts()) return response;
      if (kind === 'create') return { data: response.data.map(pull => ({ ...pull, head: { ...pull.head, sha: 'foreign' } })) };
      return { data: { ...response.data, head: { ...response.data.head, sha: 'foreign' } } };
    };
    await assert.rejects(promote(f), /snapshot|graded head/);
    assert.equal(f.attempts(), 1);
    assert.equal(f.outputs.main, undefined);
  });
}

test('a promotion merge retry rechecks the lab grade after its server error', async () => {
  const f = retryFixture('merge');
  const sleep = f.sleep;
  f.sleep = async ms => { await sleep(ms); f.lab[0].conclusion = 'failure'; };
  await assert.rejects(promote(f), /Gate — Required failure/);
  assert.equal(f.attempts(), 1);
  assert.equal(f.outputs.main, undefined);
});

test('a promotion merge retry rechecks the graded run after its server error', async () => {
  const f = retryFixture('merge');
  const sleep = f.sleep;
  f.sleep = async ms => { await sleep(ms); f.jobs[0].conclusion = 'failure'; };
  await assert.rejects(promote(f), /Promotion ready.*failure|graded.*failure|no longer ready/i);
  assert.equal(f.attempts(), 1);
  assert.equal(f.outputs.main, undefined);
});

test('merges on the required gate the lab posted and posts no status of its own', async () => {
  const f = fixture();
  await promote(f);
  assert.equal(f.now(), 0);
  assert.equal(f.outputs.main, 'rebased');
  assert.deepEqual(f.grades, []);
  assert.ok(f.pages.some(args => args.ref === 'snapshot' && args.app_id === LAB_APP));
});

for (const conclusion of ['failure', 'neutral', 'skipped', 'cancelled', 'timed_out', 'action_required', 'stale']) {
  test(`the lab gate refuses the promotion at once when it ended ${conclusion}`, async () => {
    const f = fixture();
    f.lab[0].conclusion = conclusion;
    await assert.rejects(promote(f), new RegExp(`The lab ended Gate — Required ${conclusion} on the snapshot: https://github.com/owner/repo/runs/950$`));
    assert.equal(f.now(), 0);
    assert.equal(f.outputs.main, undefined);
    assert.deepEqual(f.grades, []);
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  });
}

test('the lab gate holds the promotion while it still runs', async () => {
  const f = fixture();
  Object.assign(f.lab[0], { status: 'in_progress', conclusion: null });
  const sleep = f.sleep;
  f.sleep = async ms => {
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
    await sleep(ms);
    if (f.now() >= 15000) Object.assign(f.lab[0], { status: 'completed', conclusion: 'success' });
  };
  await promote(f);
  assert.equal(f.now(), 15000);
  assert.equal(f.outputs.main, 'rebased');
});

for (const [name, lab] of [
  ['the lab posted nothing', []],
  ['another App posted that name', [labCheck({ app: { id: 15368 } })]],
  ['the lab posted only another gate', [labCheck({ name: 'lab/lint' })]],
  ['the shadow grade still runs', [labCheck({ name: 'lab-shadow/required', status: 'in_progress', conclusion: null })]],
]) {
  test(`the lab gate is never assumed: ${name}`, async () => {
    const f = fixture();
    f.lab.splice(0, 1, ...lab);
    await assert.rejects(promote(f), /did not become mergeable within thirty minutes/);
    assert.equal(f.now(), 1800000);
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  });
}

for (const conclusion of ['success', 'failure']) {
  test(`the lab gate is missing for good once the snapshot only got a shadow grade ending ${conclusion}`, async () => {
    const f = fixture();
    f.lab.splice(0, 1, labCheck({ name: 'lab-shadow/required', conclusion }));
    await assert.rejects(promote(f), /The lab graded the snapshot without Gate — Required, its shadow grade ended/);
    assert.equal(f.now(), 0);
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  });
}

for (const [older, newer, merges] of [['failure', 'success', true], ['success', 'failure', false]]) {
  test(`the lab gate reads its newest check run: ${older} then ${newer}`, async () => {
    const f = fixture();
    f.lab.splice(0, 1, labCheck({ id: 951, conclusion: newer }), labCheck({ id: 950, conclusion: older }));
    await (merges ? promote(f) : assert.rejects(promote(f), /The lab ended Gate — Required failure/));
    assert.equal(f.outputs.main, merges ? 'rebased' : undefined);
  });
}

for (const status of ['queued', 'waiting', 'pending', 'in_progress']) {
  test(`holds the release until the job that started it ended: ${status}`, async () => {
    const f = fixture();
    const start = { id: 76, run_id: 42, name: 'release start', status, conclusion: null };
    f.jobs.push(start);
    const sleep = f.sleep;
    f.sleep = async ms => {
      await sleep(ms);
      if (f.now() === 10000) Object.assign(start, { status: 'completed', conclusion: 'success' });
    };
    await promote(f);
    assert.equal(f.now(), 10000);
    assert.equal(f.outputs.main, 'rebased');
  });
}

for (const [why, gate, said] of [
  ['of another workflow', { path: '.github/workflows/proofs.yml' }, /is a run of \.github\/workflows\/proofs\.yml/],
  ['of a push', { event: 'push' }, /ran for push on dev/],
  ['of another branch', { head_branch: 'plant' }, /ran for workflow_dispatch on plant/],
  ['of another repository', { head_repository: { full_name: 'fork/repo' } }, /ran for another repository/],
  ['somebody started by hand', { actor: { login: 'someone' } }, /was started by someone/],
  ['that graded another head', { display_title: `Tests of ${'8'.repeat(40)} since ${'0'.repeat(40)}` }, /graded 8{40}/],
]) {
  test(`refuses a gate run ${why}`, async () => {
    for (const end of [promote, promote.closeAbandoned]) {
      const f = fixture({ gate });
      await assert.rejects(end({ ...f, app: 'promotion-app' }), said);
      assert.deepEqual(f.writes, []);
      assert.deepEqual(f.outputs, {});
    }
  });
}

for (const gate of [undefined, '', 'latest', '42; x']) {
  test(`refuses a release that names no gate run: ${gate}`, async () => {
    const f = fixture();
    f.context.payload.inputs.gate = gate;
    await assert.rejects(promote(f), /names no gate run/);
    assert.deepEqual(f.writes, []);
  });
}

test('refuses a release somebody started by hand', async () => {
  for (const end of [promote, promote.closeAbandoned]) {
    const f = fixture({ context: { actor: 'someone' } });
    await assert.rejects(end({ ...f, app: 'promotion-app' }), /The release was started by someone/);
    assert.deepEqual(f.writes, []);
    assert.deepEqual(f.outputs, {});
  }
});

test('a gate that was not ready releases nothing and closes no other promotion', async () => {
  for (const end of [promote, promote.closeAbandoned]) {
    const f = fixture();
    f.jobs[0].conclusion = 'failure';
    await assert.rejects(end({ ...f, app: 'promotion-app' }), /The gate run 42 is not ready to release/);
    assert.deepEqual(f.writes, []);
    assert.deepEqual(f.refs, []);
  }
});

test('compares the workflow files with the commit its gate ran on, never with the release run', async () => {
  const f = fixture();
  f.context.sha = 'a later tip of dev';
  const trees = [];
  f.github.rest.git.getTree = async ({ tree_sha }) => { trees.push(tree_sha); return { data: { tree: [{ path: '.github', sha: 'same' }] } }; };
  await promote(f);
  assert.deepEqual([...new Set(trees)], [GRADED]);
  assert.equal(f.outputs.graded, GRADED);
  assert.match(f.writes[0][1].body, /actions\/runs\/42$/);
});

test('logs every changed grade poll once with all unsettled job statuses', async () => {
  const f = fixture();
  const current = { id: 76, run_id: 42, name: 'release start', status: 'in_progress', conclusion: null };
  f.jobs.push(current);
  const gate = f.jobs[1];
  gate.status = 'queued';
  const lint = { id: 75, run_id: 42, name: 'lint', status: 'queued', conclusion: null };
  f.jobs.push(lint);
  const sleep = f.sleep;
  f.sleep = async ms => {
    await sleep(ms);
    f.jobs.reverse();
    if (f.now() === 10000) {
      lint.status = 'in_progress';
      current.status = 'queued';
    }
    if (f.now() === 20000) {
      gate.status = lint.status = current.status = 'completed';
      lint.conclusion = current.conclusion = 'success';
    }
  };
  await promote(f);
  assert.equal(f.now(), 20000);
  assert.deepEqual(f.infos.filter(message => message.startsWith('Promotion grade poll:')), [
    'Promotion grade poll: unsettled jobs=Gate — Required queued, lint queued, release start in_progress',
    'Promotion grade poll: unsettled jobs=Gate — Required queued, lint in_progress, release start queued',
    'Promotion grade poll: unsettled jobs=none',
  ]);
});

test('logs every unsettled job beyond one hundred without another jobs request', async () => {
  const f = fixture();
  f.jobs[1].status = 'queued';
  f.jobs.push(...Array.from({ length: 110 }, (_, id) => ({
    id: 100 + id, run_id: 42, name: `extra-${id}`, status: 'queued', conclusion: null,
  })));
  const sleep = f.sleep;
  f.sleep = async ms => {
    await sleep(ms);
    for (const job of f.jobs) {
      job.status = 'completed';
      job.conclusion = 'success';
    }
  };
  await promote(f);
  const polls = f.infos.filter(message => message.startsWith('Promotion grade poll:'));
  assert.equal(polls.length, 2);
  assert.ok(polls[0].includes('Gate — Required queued'));
  for (let id = 0; id < 110; id++) assert.ok(polls[0].includes(`extra-${id} queued`));
  assert.equal(polls[1], 'Promotion grade poll: unsettled jobs=none');
  assert.equal(f.pages.filter(args => args.run_id === 42).length, 3);
});

test('holds a green lab gate until the original grade completes', async () => {
  const f = fixture();
  f.jobs[1].status = 'queued';
  const sleep = f.sleep;
  f.sleep = async ms => {
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
    await sleep(ms);
    if (f.now() >= 15000) f.jobs[1].status = 'completed';
  };
  await promote(f);
  assert.equal(f.now(), 15000);
  assert.equal(f.outputs.main, 'rebased');
});

test('never merges a green lab gate over a failed original grade', async () => {
  const f = fixture();
  f.jobs[1].conclusion = 'failure';
  await assert.rejects(promote(f));
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
});

for (const name of ['sonar', 'unit (3.12, 19)', 'coverage-ratchet', 'swarm-image / smoke', 'helm-kind / kind',
  'hierarchy-cpu / grade', 'ledger-load']) {
  test(`the lab gate alone never releases while a job it does not grade is red: ${name}`, async () => {
    const f = fixture();
    f.jobs.push({ id: 75, run_id: 42, name, status: 'completed', conclusion: 'failure' });
    await assert.rejects(promote(f), error => error.message === `Graded run jobs did not pass: ${name} failure`);
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
    assert.equal(f.outputs.main, undefined);
  });
}

for (const conclusion of ['failure', 'cancelled', 'timed_out', 'neutral', 'action_required', 'stale']) {
  test(`fails at once when a job of its own graded run ended ${conclusion}`, async () => {
    const f = fixture();
    f.jobs.push({ id: 75, run_id: 42, name: 'lint', status: 'completed', conclusion });
    await assert.rejects(promote(f), new RegExp(`Graded run jobs did not pass: lint ${conclusion}$`));
    assert.equal(f.now(), 0);
    assert.equal(f.outputs.main, undefined);
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  });
}

test('fails at once on a red job of its graded run past the first page of jobs', async () => {
  const f = fixture();
  f.jobs.push(...Array.from({ length: 100 - f.jobs.length }, (_, id) => ({ id: 100 + id, run_id: 42, name: `green-${id}`,
    status: 'completed', conclusion: 'success' })), { id: 75, run_id: 42, name: 'lint', status: 'completed', conclusion: 'failure' });
  await assert.rejects(promote(f), /Graded run jobs did not pass: lint failure$/);
  assert.equal(f.now(), 0);
  assert.equal(f.outputs.main, undefined);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
});

test('waits for the lab gate to appear before merging', async () => {
  const f = fixture();
  const paginate = f.github.paginate;
  f.github.paginate = async (method, args) => args.ref === 'snapshot' && f.now() < 15000 ? [] : paginate(method, args);
  await promote(f);
  assert.equal(f.now(), 15000);
  assert.equal(f.outputs.main, 'rebased');
});

test('finds the lab gate behind a full first page of other lab checks', async () => {
  const f = fixture();
  f.lab.unshift(...Array.from({ length: 100 }, (_, id) => labCheck({ id: 1000 + id, name: `lab/gate-${id}` })));
  await promote(f);
  assert.equal(f.now(), 0);
  assert.equal(f.outputs.main, 'rebased');
});

test('waits past four minutes for the snapshot required checks to turn green', async () => {
  const f = fixture({ pending: true });
  const get = f.github.rest.pulls.get;
  f.github.rest.pulls.get = async args => {
    const result = await get(args);
    if (f.now() >= 327000) result.data.mergeable_state = 'clean';
    return result;
  };
  await promote(f);
  assert.equal(f.outputs.main, 'rebased');
  assert.ok(f.now() >= 327000);
  assert.ok(f.now() < 1800000);
});

for (const node of [
  { __typename: 'CheckRun', name: 'measure', status: 'COMPLETED', conclusion: 'FAILURE' },
  { __typename: 'StatusContext', context: 'measure', state: 'ERROR' },
]) {
  test(`fails immediately on a required snapshot failure ${node.__typename}`, async () => {
    const f = fixture({ pending: true });
    f.github.graphql = async () => ({ repository: { object: { statusCheckRollup: { contexts: {
      nodes: [{ ...node, isRequired: true }], pageInfo: { hasNextPage: false, endCursor: null },
    } } } } });
    await assert.rejects(promote(f), /Required snapshot check failed: measure/);
    assert.equal(f.now(), 0);
    assert.equal(f.outputs.main, undefined);
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  });
}

test('stops pending snapshot checks at the thirty minute deadline', async () => {
  const f = fixture({ pending: true });
  await assert.rejects(promote(f), /thirty minutes/);
  assert.equal(f.now(), 1800000);
  assert.equal(f.outputs.main, undefined);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
});

for (const state of ['EXPECTED', 'PENDING']) {
test(`waits for every required snapshot context even when mergeability reads clean: ${state}`, async () => {
  const f = fixture();
  const queries = [];
  f.github.graphql = async (query, variables) => {
    queries.push(variables);
    assert.match(query, /isRequired\(pullRequestNumber: \$number\)/);
    return { repository: { object: { statusCheckRollup: { contexts: {
      nodes: variables.cursor ? [
        { context: 'required status', isRequired: true, state: f.now() < 330000 ? state : 'SUCCESS' },
        { name: 'optional check', isRequired: false, status: 'COMPLETED', conclusion: 'FAILURE' },
      ] : [{ name: 'required check', isRequired: true, status: 'COMPLETED', conclusion: 'SUCCESS' }],
      pageInfo: { hasNextPage: !variables.cursor, endCursor: variables.cursor ? null : 'next-page' },
    } } } } };
  };
  await promote(f);
  assert.equal(f.now(), 330000);
  assert.equal(f.outputs.main, 'rebased');
  assert.deepEqual(queries[0], { owner: 'owner', repo: 'repo', snapshot: 'snapshot', number: 7, cursor: null });
  assert.equal(queries[1].cursor, 'next-page');
});
}

test('reads a required failure on a later page even while another check is pending', async () => {
  const f = fixture({ pending: true });
  f.github.graphql = async (query, { cursor }) => ({ repository: { object: { statusCheckRollup: { contexts: {
    nodes: cursor ? [{ name: 'late failure', isRequired: true, status: 'COMPLETED', conclusion: 'CANCELLED' }] :
      [{ name: 'queued check', isRequired: true, status: 'QUEUED', conclusion: null }],
    pageInfo: { hasNextPage: !cursor, endCursor: cursor ? null : 'next-page' },
  } } } } });
  await assert.rejects(promote(f), /Required snapshot check failed: late failure/);
  assert.equal(f.now(), 0);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
});

test('promotes the graded tree as one commit on main and records both revisions', async () => {
  const f = fixture();
  await promote(f);
  assert.equal(f.writes[0][1].base, 'main');
  assert.equal(f.writes[0][1].head, `promotion/${GRADED}`);
  assert.match(f.refs[0][1].message, new RegExp(GRADED));
  assert.deepEqual(f.refs, [
    ['commit', { owner: 'owner', repo: 'repo', message: f.refs[0][1].message, tree: 'tree', parents: ['main'] }],
    ['create', { owner: 'owner', repo: 'repo', ref: `refs/heads/promotion/${GRADED}`, sha: 'snapshot' }],
    ['delete', { owner: 'owner', repo: 'repo', ref: `heads/promotion/${GRADED}` }],
  ]);
  assert.match(f.writes[0][1].body, new RegExp(GRADED));
  assert.equal(f.writes[1][0], 'merge');
  const { merge_method, ...request } = f.writes[1][1];
  assert.ok(['rebase', 'squash'].includes(merge_method));
  assert.deepEqual(request, { owner: 'owner', repo: 'repo', pull_number: 7, sha: 'snapshot', commit_message: f.writes[0][1].body });
  assert.equal(f.outputs.main, 'rebased');
  assert.equal(f.outputs.graded, GRADED);
});

for (const context of [
  { eventName: 'push' }, { eventName: 'pull_request' },
  { ref: 'refs/heads/diffcheck/plant' }, { payload: { repository: { full_name: 'foreign/repo' } } },
]) {
  test(`ignores an untrusted trigger ${JSON.stringify(context)}`, async () => {
    const f = fixture({ context });
    await promote(f);
    assert.deepEqual(f.writes, []);
    assert.deepEqual(f.outputs, {});
  });
}

test('promotes the graded revision after dev has advanced', async () => {
  const f = fixture({ dev: 'newer' });
  await promote(f);
  assert.equal(f.writes[0][1].head, `promotion/${GRADED}`);
  assert.equal(f.writes[1][1].sha, 'snapshot');
  assert.equal(f.outputs.graded, GRADED);
  assert.equal(f.outputs.main, 'rebased');
});

test('squashes the graded integration history when GitHub cannot rebase it', async () => {
  const f = fixture({ nonrebaseable: true });
  await promote(f);
  assert.equal(f.writes[1][1].merge_method, 'squash');
});

test('reuses an existing promotion pull request', async () => {
  const f = fixture({ existing: true });
  await promote(f);
  assert.deepEqual(f.writes.map(([kind]) => kind), ['merge']);
});

for (const status of [404, 422]) {
  test(`automatic branch deletion does not prevent release outputs (${status})`, async () => {
    const f = fixture({ deleted: status });
    await promote(f);
    assert.equal(f.outputs.main, 'rebased');
    assert.equal(f.outputs.graded, GRADED);
  });
}

test('snapshot deletion failures are reported', async () => {
  const f = fixture({ deleteFailed: true });
  await assert.rejects(promote(f), /Server error/);
  assert.equal(f.outputs.main, undefined);
});

test('reuses a matching snapshot left before pull request creation', async () => {
  const f = fixture({ snapshot: 'snapshot' });
  await promote(f);
  assert.deepEqual(f.refs.map(([kind]) => kind), ['delete']);
  assert.equal(f.outputs.main, 'rebased');
});

test('rejects a snapshot that does not hold the graded tree', async () => {
  const f = fixture({ snapshot: 'ungraded' });
  await assert.rejects(promote(f), /snapshot/);
  assert.deepEqual(f.writes, []);
  assert.deepEqual(f.refs, []);
});

for (const snapshotParents of [[{ sha: 'older' }], [{ sha: 'main' }, { sha: GRADED }], []]) {
  test(`rejects a snapshot that is not one commit on main ${JSON.stringify(snapshotParents)}`, async () => {
    const f = fixture({ snapshot: 'snapshot', snapshotParents });
    await assert.rejects(promote(f), /snapshot/);
    assert.deepEqual(f.writes, []);
    assert.deepEqual(f.refs, []);
  });
}

test('waits for GitHub to compute a clean merge', async () => {
  const f = fixture({ waitOnce: true });
  await promote(f);
  assert.equal(f.outputs.main, 'rebased');
});

for (const options of [{ conflict: true }, { pending: true }]) {
  test(`never merges a blocked pull request ${JSON.stringify(options)}`, async () => {
    const f = fixture({ existing: true, ...options });
    await assert.rejects(promote(f));
    assert.deepEqual(f.writes, []);
    assert.equal(f.outputs.main, undefined);
  });
}

test('promotes the graded revision while dev keeps moving', async () => {
  const f = fixture({ existing: true, moved: 'newer' });
  await promote(f);
  assert.deepEqual(f.writes.map(([kind]) => kind), ['merge']);
  assert.equal(f.writes[0][1].sha, 'snapshot');
  assert.equal(f.outputs.main, 'rebased');
});

test('a moved pull request cannot merge', async () => {
  const f = fixture({ existing: true, pullHead: 'ungraded' });
  await assert.rejects(promote(f), /snapshot commit/);
  assert.deepEqual(f.writes, []);
});

test('an open pull request without its snapshot branch cannot merge', async () => {
  const f = fixture({ existing: true });
  f.github.rest.git.getRef = async () => { throw Object.assign(new Error('Not Found'), { status: 404 }); };
  await assert.rejects(promote(f), /Not Found/);
  assert.deepEqual(f.writes, []);
  assert.deepEqual(f.refs, []);
});

const last = 'a'.repeat(40);

const newer = 'b'.repeat(40);

function batchFixture({ ready = true, order = 'ahead', late = false, marker = {}, candidate = {}, unstable = false } = {}) {
  const f = fixture({ mergeState: unstable ? 'unstable' : undefined });
  const getCommit = f.github.rest.repos.getCommit;
  f.github.rest.repos.getCommit = async args => args.ref === newer ?
    { data: { sha: newer, commit: { tree: { sha: 'tree' }, message: '' } } } : getCommit(args);
  const paginate = f.github.paginate;
  let selections = 0;
  f.github.paginate = async (method, args) => {
    if (method === f.github.rest.actions.listWorkflowRuns && args.workflow_id !== 'dev-push.yml') {
      selections++;
      assert.equal(args.workflow_id, 10);
      assert.equal(args.branch, 'dev');
      assert.equal(args.event, 'workflow_dispatch');
      assert.equal(args.created, '>=2026-10-28T01:00:00Z');
      return [{ id: 43, run_number: 43, head_sha: newer, event: 'workflow_dispatch', head_branch: 'dev', ...candidate }];
    }
    if (method === f.github.rest.actions.listJobsForWorkflowRun && args.run_id === 43) {
      return [{ name: 'Promotion ready', run_id: 43, status: 'completed',
        conclusion: ready && (!late || selections > 1) ? 'success' : 'failure', ...marker },
        { name: 'Gate — Required', run_id: 43, status: 'completed', conclusion: 'success' }];
    }
    return paginate(method, args);
  };
  f.github.rest.repos.compareCommits = async ({ head }) => ({ data: { status: head === 'dev' ? 'ahead' : order } });
  return f;
}

test('skips the older grade and releases the newest verified green head', async () => {
  const f = batchFixture();
  await promote(f);
  assert.deepEqual(f.writes.map(([kind]) => kind), ['create', 'merge']);
  assert.equal(f.writes[0][1].head, `promotion/${newer}`);
  assert.match(f.writes[0][1].body, /actions\/runs\/43/);
  assert.equal(f.outputs.graded, newer);
  assert.equal(f.outputs.superseded, newer);
  assert.equal(f.outputs.main, 'rebased');
});

test('a late older green run replacing the newest pending run releases only the newest grade', async () => {
  const f = batchFixture();
  await promote(f);
  assert.equal(f.writes.filter(([kind]) => kind === 'merge').length, 1);
  assert.equal(f.writes[0][1].head, `promotion/${newer}`);
  assert.match(f.writes[0][1].body, new RegExp(`Graded dev revision: ${newer}`));
  assert.equal(f.outputs.graded, newer);
  assert.equal(f.outputs.superseded, newer);
  assert.equal(f.outputs.main, 'rebased');
});

test('never reads the jobs of a newer first attempt run still queued', async () => {
  const f = batchFixture({ candidate: { status: 'queued', run_attempt: 1 } });
  const paginate = f.github.paginate;
  f.github.paginate = async (method, args) => {
    assert.ok(!(method === f.github.rest.actions.listJobsForWorkflowRun && args.run_id === 43));
    return paginate(method, args);
  };
  await promote(f);
  assert.equal(f.outputs.graded, f.context.sha);
  assert.equal(f.outputs.superseded, undefined);
});

test('a newer gate run whose first attempt ran no job is no green grade', async () => {
  const f = batchFixture({ marker: { conclusion: 'skipped' },
    candidate: { status: 'completed', conclusion: 'skipped', run_attempt: 1 } });
  await promote(f);
  assert.equal(f.outputs.graded, f.context.sha);
  assert.equal(f.outputs.superseded, undefined);
});

test('still reads a queued rerun that keeps its finished readiness job', async () => {
  const f = batchFixture({ candidate: { status: 'queued', run_attempt: 2 } });
  await promote(f);
  assert.equal(f.outputs.superseded, newer);
  assert.equal(f.outputs.graded, newer);
});

test('an unstable snapshot of a selected newer grade merges', async () => {
  const f = batchFixture({ unstable: true });
  await promote(f);
  assert.equal(f.outputs.main, 'rebased');
  assert.equal(f.outputs.graded, newer);
});

test('never releases a selected grade whose readiness is revoked before merge', async () => {
  const f = batchFixture();
  const paginate = f.github.paginate;
  let reads = 0;
  f.github.paginate = async (method, args) => {
    const result = await paginate(method, args);
    if (method === f.github.rest.actions.listJobsForWorkflowRun && args.run_id === 43 && ++reads > 1) {
      return result.map(job => ({ ...job, conclusion: 'failure' }));
    }
    return result;
  };
  await assert.rejects(promote(f), /no longer ready/);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  assert.equal(f.outputs.main, undefined);
});

test('fails at once naming a job already red in the picked newer grade', async () => {
  const f = batchFixture();
  const paginate = f.github.paginate;
  f.github.paginate = async (method, args) => {
    const result = await paginate(method, args);
    return method === f.github.rest.actions.listJobsForWorkflowRun && args.run_id === 43 ?
      [...result, { name: 'lint', run_id: 43, status: 'completed', conclusion: 'cancelled' }] : result;
  };
  await assert.rejects(promote(f), /Graded run jobs did not pass: lint cancelled$/);
  assert.equal(f.now(), 0);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  assert.equal(f.outputs.main, undefined);
});

test('releases the picked newer grade past an exempt side job it holds red', async () => {
  const f = batchFixture();
  const paginate = f.github.paginate;
  f.github.paginate = async (method, args) => {
    const result = await paginate(method, args);
    return method === f.github.rest.actions.listJobsForWorkflowRun && args.run_id === 43 ?
      [...result, { name: 'test-summary', run_id: 43, status: 'completed', conclusion: 'cancelled' }] : result;
  };
  await promote(f);
  assert.equal(f.now(), 0);
  assert.equal(f.outputs.graded, newer);
  assert.equal(f.outputs.main, 'rebased');
});

test('closes its snapshot when a newer grade becomes ready before merge', async () => {
  const f = batchFixture({ late: true });
  await promote(f);
  assert.deepEqual(f.writes.map(([kind]) => kind), ['create', 'update']);
  assert.equal(f.writes[1][1].state, 'closed');
  assert.equal(f.refs.at(-1)[0], 'delete');
  assert.equal(f.outputs.superseded, newer);
  assert.equal(f.outputs.main, undefined);
});

test('one release serves a batch and an older green grade released afterwards is refused', async () => {
  const latest = fixture({ context: { sha: newer, runId: 43 } });
  const older = batchFixture();
  let main = { sha: 'main', commit: { tree: { sha: 'old' }, message: '' } };
  for (const f of [latest, older]) {
    const get = f.github.rest.repos.getCommit;
    f.github.rest.repos.getCommit = async args => args.ref === 'main' ? { data: main } : get(args);
    f.github.rest.repos.compareCommits = async ({ base, head }) => {
      if (head === 'dev') return { data: { status: 'ahead' } };
      assert.notEqual(base, head);
      return { data: { status: head === newer ? 'ahead' : 'behind' } };
    };
  }
  const merge = latest.github.rest.pulls.merge;
  latest.github.rest.pulls.merge = async args => {
    const result = await merge(args);
    main = { sha: result.data.sha, commit: { tree: { sha: 'tree' },
      message: `Graded dev revision: ${latest.context.sha}` } };
    return result;
  };
  await promote(latest);
  await assert.rejects(promote(older), new RegExp(`is not ahead of the promoted revision ${newer}`));
  assert.notEqual(latest.context.sha, older.context.sha);
  assert.notEqual(latest.context.runId, older.context.runId);
  assert.equal(latest.outputs.graded, newer);
  assert.equal([...latest.writes, ...older.writes].filter(([kind]) => kind === 'merge').length, 1);
  assert.equal(latest.outputs.main, 'rebased');
  assert.deepEqual(older.outputs, {});
});

for (const options of [
  { ready: false }, { order: 'behind' }, { order: 'diverged' },
  { marker: { status: 'in_progress', conclusion: null } },
  { marker: { conclusion: 'cancelled' } }, { marker: { conclusion: 'skipped' } },
  { marker: { run_id: 44 } }, { marker: { name: 'Gate — Required' } },
  { candidate: { run_number: 41 } }, { candidate: { event: 'push' } },
  { candidate: { head_branch: 'main' } },
]) {
  test(`keeps the current green grade eligible ${JSON.stringify(options)}`, async () => {
    const f = batchFixture(options);
    await promote(f);
    assert.equal(f.outputs.main, 'rebased');
  });
}

test('promotes a revision that descends from the last promotion', async () => {
  const f = fixture({ promoted: last, order: 'ahead' });
  await promote(f);
  assert.deepEqual(f.refs[0], ['compare', { owner: 'owner', repo: 'repo', base: last, head: GRADED }]);
  assert.equal(f.outputs.main, 'rebased');
  assert.equal(f.outputs.superseded, undefined);
});

for (const order of ['behind', 'identical', 'diverged']) {
  test(`refuses a graded revision that is ${order} the last promotion`, async () => {
    const f = fixture({ promoted: last, order });
    await assert.rejects(promote(f), new RegExp(`is not ahead of the promoted revision ${last}`));
    assert.deepEqual(f.writes, []);
    assert.deepEqual(f.refs.map(([kind]) => kind), ['compare']);
    assert.deepEqual(f.outputs, {});
  });
}

test('ends superseded when main takes a newer promotion during the wait', async () => {
  const f = fixture({ promoted: last, mainMoves: newer, orders: { [last]: 'ahead', [newer]: 'behind' } });
  await promote(f);
  assert.deepEqual(f.writes, [['create', f.writes[0][1]], ['update', { owner: 'owner', repo: 'repo', pull_number: 7, state: 'closed' }]]);
  assert.deepEqual(f.refs.map(([kind, args]) => kind === 'compare' ? args.base : kind), [last, last, 'commit', 'create', newer, 'delete']);
  assert.equal(f.outputs.superseded, newer);
  assert.equal(f.outputs.main, undefined);
});

test('never merges a stale snapshot when main moved without a newer promotion', async () => {
  const f = fixture({ promoted: last, mainMoves: newer, order: 'ahead' });
  await assert.rejects(promote(f), /main moved/);
  assert.deepEqual(f.writes.map(([kind]) => kind), ['create']);
  assert.equal(f.outputs.main, undefined);
});

test('a created pull request on another head cannot merge', async () => {
  const f = fixture({ pullHead: 'ungraded' });
  await assert.rejects(promote(f), /snapshot commit/);
  assert.deepEqual(f.writes.map(([kind]) => kind), ['create']);
});

for (const options of [{ refused: true }, { wrongTree: true }, { unmerged: true }]) {
  test(`a rejected merge or changed tree cannot release ${JSON.stringify(options)}`, async () => {
    const f = fixture(options);
    await assert.rejects(promote(f));
    assert.equal(f.outputs.main, undefined);
  });
}

test('a repeated promotion does not open or merge another pull request', async () => {
  const f = fixture({ already: true });
  await promote(f);
  assert.deepEqual(f.writes, []);
  assert.equal(f.outputs.main, 'main');
});

const unstableFixture = () => fixture({ existing: true, mergeState: 'unstable' });

for (const [name, alter] of [
  ['a red check of a dispatched run', f => f.checks.push({ name: 'load', status: 'completed', conclusion: 'failure',
    details_url: 'https://github.com/owner/repo/actions/runs/44/job/80' })],
  ['a running check of another workflow', f => f.checks.push({ name: 'kind', status: 'in_progress', conclusion: null,
    details_url: 'https://github.com/owner/repo/actions/runs/45/job/81' })],
  ['a failed commit status', f => f.statuses.push({ context: 'policy', state: 'failure' })],
]) {
  test(`an unstable snapshot merges on its first poll despite ${name} on the triggering commit`, async () => {
    const f = unstableFixture();
    alter(f);
    await promote(f);
    assert.equal(f.now(), 0);
    assert.equal(f.outputs.main, 'rebased');
    assert.deepEqual(f.writes.map(([kind]) => kind), ['merge']);
  });
}

test('an unstable snapshot merges without reading the checks or statuses of the triggering commit', async () => {
  const f = unstableFixture();
  await promote(f);
  assert.equal(f.outputs.main, 'rebased');
  assert.equal(f.writes[0][1].sha, 'snapshot');
  assert.ok(f.pages.every(args => args.per_page === ('run_id' in args ? 50 : 100)));
  assert.equal(f.pages.filter(args => args.ref === GRADED).length, 0);
  assert.equal(f.pages.find(args => args.run_id === 42).filter, 'latest');
});

const BESIDE = ['mutation-start', 'test-summary'];

for (const [label, job] of [
  ['a red unit shard', { name: 'unit (3.12, 4)', status: 'completed', conclusion: 'failure' }],
  ['a unit shard that still runs', { name: 'unit (3.12, 4)', status: 'in_progress', conclusion: null }],
  ['a red mutation job', { name: 'mutation-shard (47)', status: 'completed', conclusion: 'failure' }],
  ['an unknown red job', { name: 'mutation-extra', status: 'completed', conclusion: 'failure' }],
  ['an unknown red matrix job', { name: 'extra (mutation)', status: 'completed', conclusion: 'failure' }],
]) {
  test(`${label} beside red exempt jobs blocks promotion`, async () => {
    const f = unstableFixture();
    BESIDE.forEach((name, id) => f.jobs.push({ id: 80 + id, run_id: 42, name, status: 'completed', conclusion: 'failure' }));
    f.jobs.push({ id: 75, run_id: 42, ...job });
    await assert.rejects(promote(f));
    assert.deepEqual(f.writes, []);
  });
}

for (const [label, alter] of [
  ['red', grade => { grade.conclusion = 'failure'; }],
  ['cancelled', grade => { grade.conclusion = 'cancelled'; }],
  ['missing', (grade, f) => { f.jobs.splice(f.jobs.indexOf(grade), 1); }],
]) {
  test(`a ${label} Gate Required holds the release while every exempt job is green`, async () => {
    const f = unstableFixture();
    BESIDE.forEach((name, id) => f.jobs.push({ id: 80 + id, run_id: 42, name, status: 'completed', conclusion: 'success' }));
    alter(f.jobs.find(job => job.name === 'Gate — Required'), f);
    await assert.rejects(promote(f));
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
    assert.ok(f.grades.every(grade => grade.state !== 'success'));
  });
}

for (const name of BESIDE) {
  for (const outcome of ['queued', 'in_progress', 'failure', 'cancelled']) {
    test(`an exempt side job never holds the release: ${name} ${outcome}`, async () => {
      const f = unstableFixture();
      const pending = outcome === 'queued' || outcome === 'in_progress';
      const job = { name, status: pending ? outcome : 'completed', conclusion: pending ? null : outcome };
      f.jobs.push({ id: 75, run_id: 42, ...job });
      f.checks.push(job);
      await promote(f);
      assert.equal(f.now(), 0);
      assert.equal(f.outputs.main, 'rebased');
    });
  }
}

for (const [label, jobs, red, open] of [
  ['red exempt jobs', [['mutation-start', 'failure'], ['test-summary', 'cancelled']], 'mutation-start, test-summary', 'none'],
  ['an exempt job that still runs', [['mutation-start', null], ['test-summary', 'success']], 'none', 'mutation-start'],
  ['a gate that started its mutation run', [['mutation-start', 'success']], 'none', 'none'],
  ['a gate that names no mutation job', [], 'none', 'none'],
]) {
  test(`the promotion summary names ${label}`, async () => {
    const f = unstableFixture();
    const tables = [];
    const summary = f.core.summary;
    const addTable = summary.addTable;
    summary.addTable = rows => { tables.push(...rows); return addTable.call(summary, rows); };
    jobs.forEach(([name, conclusion], id) => f.jobs.push({ id: 80 + id, run_id: 42, name,
      status: conclusion ? 'completed' : 'in_progress', conclusion }));
    await promote(f);
    assert.deepEqual(f.grades, []);
    assert.deepEqual(tables.find(([name]) => name === 'Red beside the release')?.[1], red);
    assert.deepEqual(tables.find(([name]) => name === 'Not finished beside the release')?.[1], open);
    assert.equal(tables.find(([name]) => name === 'Mutation in this gate')?.[1], 'not graded, only in a run of its own');
  });
}

for (const [name, alter] of [
  ['no job at all', f => { f.jobs.length = 0; }],
  ['a gate that was not ready', f => { f.jobs[0].conclusion = 'failure'; }],
  ['readiness of another run', f => { f.jobs[0].run_id = 41; }],
  ['readiness that still runs', f => { Object.assign(f.jobs[0], { status: 'in_progress', conclusion: null }); }],
]) {
  test(`an unverified gate blocks promotion: ${name}`, async () => {
    const f = unstableFixture();
    alter(f);
    await assert.rejects(promote(f));
    assert.deepEqual(f.writes, []);
  });
}

test('finds the readiness job beyond the first hundred jobs', async () => {
  const f = unstableFixture();
  f.jobs.unshift(...Array.from({ length: 110 }, (_, id) => ({ id, run_id: 42, name: `extra-${id}`, status: 'completed', conclusion: 'success' })));
  await promote(f);
  assert.equal(f.outputs.main, 'rebased');
});

const current = 'e'.repeat(40);
const appPull = (number, graded, { login = 'promotion-app[bot]', full_name = 'owner/repo', ref = `promotion/${graded}` } = {}) =>
  ({ number, user: { login }, head: { ref, sha: `snapshot-${number}`, repo: full_name && { full_name } }, base: { ref: 'main' } });

function cleanupFixture(open, options = {}) {
  const writes = [];
  const tables = [];
  const ancestry = { ['a'.repeat(40)]: 'ahead', ['b'.repeat(40)]: 'ahead', ['c'.repeat(40)]: 'behind', ['d'.repeat(40)]: 'diverged' };
  const pulls = open.map(pull => ({ ...pull, state: 'open' }));
  const github = { rest: {
    actions: { listWorkflowRuns: () => {}, listJobsForWorkflowRun: () => {},
      getWorkflowRun: async ({ run_id }) => ({ data: gateRun(run_id, { head: context.payload.inputs.head, sha: context.sha }) }) },
    pulls: {
      list: () => {},
      update: async args => {
        if (options.closeFails === args.pull_number) throw Object.assign(new Error('Validation Failed'), { status: 422 });
        writes.push(['close', args]);
        pulls.find(pull => pull.number === args.pull_number).state = 'closed';
      },
    },
    repos: { compareCommits: async ({ base, head }) => {
      if (head === 'dev') return { data: { status: 'ahead' } };
      if (options.compareFails === base) throw Object.assign(new Error('No common ancestor'), { status: 404 });
      return { data: { status: head === current ? ancestry[base] : 'diverged' } };
    } },
    issues: { createComment: async args => { writes.push(['comment', args]); } },
    git: {
      getTree: async () => ({ data: { tree: [{ path: '.github', sha: 'same' }] } }),
      getRef: async ({ ref }) => {
        if (options.gone) throw Object.assign(new Error('Not Found'), { status: 404 });
        const pull = pulls.find(candidate => `heads/${candidate.head.ref}` === ref);
        return { data: { object: { sha: options.moved === pull.number ? 'elsewhere' : pull.head.sha } } };
      },
      deleteRef: async args => {
        writes.push(['delete', args]);
        if (options.deleted) throw Object.assign(new Error(options.deleted === 422 ? 'Reference does not exist' : 'Not Found'), { status: options.deleted });
      },
    },
  } };
  github.paginate = async (method, args) => {
    const round = roundOf(method, args, github.rest.actions);
    if (round) return round;
    if (method === github.rest.actions.listJobsForWorkflowRun) {
      return [{ name: 'Promotion ready', run_id: args.run_id, status: 'completed', conclusion: 'success' }];
    }
    assert.equal(method, github.rest.pulls.list);
    assert.deepEqual(args, { owner: 'owner', repo: 'repo', state: 'open', base: 'main', per_page: 100 });
    return pulls.filter(pull => pull.state === 'open');
  };
  const summary = { addHeading() { return this; }, addTable(rows) { tables.push(rows); return this; }, async write() {} };
  const context = {
    repo: { owner: 'owner', repo: 'repo' }, eventName: 'workflow_dispatch', ref: 'refs/heads/dev', sha: current,
    actor: 'tcc-main-ci[bot]',
    payload: { repository: { full_name: 'owner/repo' } }, serverUrl: 'https://github.com', runId: 42, ...options.context,
  };
  context.payload = { ...context.payload, inputs: { head: context.sha, gate: '41', ...context.payload.inputs } };
  return { github, context, core: { summary }, app: 'app' in options ? options.app : 'promotion-app', writes, tables, pulls };
}

const census = () => [
  appPull(3, 'a'.repeat(40)), appPull(4, 'b'.repeat(40)), appPull(5, current), appPull(6, 'c'.repeat(40)),
  appPull(7, 'd'.repeat(40)), appPull(8, 'a'.repeat(40), { login: 'someone' }), appPull(9, 'a'.repeat(40), { full_name: 'fork/repo' }),
  appPull(10, 'a'.repeat(40), { full_name: null }), appPull(11, 'a'.repeat(40), { ref: 'feature' }),
  appPull(12, 'a'.repeat(39), { ref: `promotion/${'a'.repeat(39)}` }),
];
const kinds = f => f.writes.map(([kind, args]) => [kind, args.pull_number || args.issue_number || args.ref]);

test('closes only the abandoned attempts the promotion app opened and deletes their snapshots', async () => {
  const f = cleanupFixture(census());
  await promote.closeAbandoned(f);
  assert.deepEqual(kinds(f), [
    ['comment', 3], ['close', 3], ['delete', `heads/promotion/${'a'.repeat(40)}`],
    ['comment', 4], ['close', 4], ['delete', `heads/promotion/${'b'.repeat(40)}`],
  ]);
  assert.match(f.writes[0][1].body, new RegExp(`${current}.*${'a'.repeat(40)}`, 's'));
  assert.match(f.writes[0][1].body, /actions\/runs\/42\.$/);
  assert.deepEqual(f.pulls.filter(pull => pull.state === 'open').map(pull => pull.number), [5, 6, 7, 8, 9, 10, 11, 12]);
  assert.deepEqual(f.tables[0].slice(1).map(([pull]) => pull), ['#3', '#4']);
});

test('repeating the cleanup changes nothing', async () => {
  const f = cleanupFixture(census());
  await promote.closeAbandoned(f);
  const first = f.writes.length;
  await promote.closeAbandoned(f);
  assert.equal(f.writes.length, first);
});

test('keeps a snapshot branch that moved away from its pull request head', async () => {
  const f = cleanupFixture([appPull(3, 'a'.repeat(40))], { moved: 3 });
  await promote.closeAbandoned(f);
  assert.deepEqual(kinds(f), [['comment', 3], ['close', 3]]);
});

for (const options of [{ gone: true }, { deleted: 404 }, { deleted: 422 }]) {
  test(`an already deleted abandoned snapshot is accepted ${JSON.stringify(options)}`, async () => {
    const f = cleanupFixture([appPull(3, 'a'.repeat(40))], options);
    await promote.closeAbandoned(f);
    assert.deepEqual(kinds(f).filter(([kind]) => kind === 'close'), [['close', 3]]);
  });
}

for (const options of [{ closeFails: 3 }, { compareFails: 'a'.repeat(40) }]) {
  test(`a cleanup failure is reported after the other attempts close ${JSON.stringify(options)}`, async () => {
    const f = cleanupFixture([appPull(3, 'a'.repeat(40)), appPull(4, 'b'.repeat(40))], options);
    await assert.rejects(promote.closeAbandoned(f), /#3/);
    assert.deepEqual(kinds(f).filter(([kind]) => kind !== 'comment'), [['close', 4], ['delete', `heads/promotion/${'b'.repeat(40)}`]]);
  });
}

test('stops at its time budget and leaves the rest for the next run without failing', async () => {
  const f = cleanupFixture(census());
  await promote.closeAbandoned({ ...f, deadline: Date.now() - 1 });
  assert.deepEqual(f.writes, []);
  assert.deepEqual(f.tables[0].slice(1), [['10 not examined', '', 'left for the next run, the cleanup time budget ran out']]);
});

test('refuses to choose pull requests without the promotion app identity', async () => {
  const f = cleanupFixture(census(), { app: '' });
  await assert.rejects(promote.closeAbandoned(f), /App/);
  assert.deepEqual(f.writes, []);
});

for (const context of [
  { eventName: 'push' }, { eventName: 'pull_request' },
  { ref: 'refs/heads/diffcheck/plant' }, { payload: { repository: { full_name: 'foreign/repo' } } },
]) {
  test(`cleanup ignores an untrusted trigger ${JSON.stringify(context)}`, async () => {
    const f = cleanupFixture(census(), { context });
    await promote.closeAbandoned(f);
    assert.deepEqual(f.writes, []);
  });
}

test('never promotes past a red promotion check', async () => {
  const f = fixture();
  f.jobs[1].conclusion = 'failure';
  f.jobs.push({ id: 74, run_id: 42, name: 'coverage-baseline', status: 'completed', conclusion: 'failure' });
  await assert.rejects(promote(f), /Graded run jobs did not pass: Gate — Required failure, coverage-baseline failure$/);
  assert.equal(f.now(), 0);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
});

const CALLED = [{ path: 'the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main', ref: 'refs/heads/main' }];

function movedRun(f, called = CALLED) {
  const entry = (job, part, fields) => ({ ...job, id: job.id * 100 + part.length, name: `${job.name} / ${part}`, ...fields });
  const [current, ...others] = f.jobs;
  f.jobs.splice(0, f.jobs.length, current, ...others.flatMap(job => [
    entry(job, 'admission', { status: 'completed', conclusion: 'success' }),
    entry(job, 'execute', { status: 'completed', conclusion: 'skipped' }),
    entry(job, 'execute_job_apps', { status: 'completed', conclusion: 'skipped' }),
    entry(job, 'execute_job', {}),
  ]));
  const read = f.github.rest.actions.getWorkflowRun;
  f.github.rest.actions.getWorkflowRun = async args => ({ data: { ...(await read(args)).data, referenced_workflows: called } });
}

test('promotes the run whose graded jobs moved behind the protected executor', async () => {
  const f = fixture();
  for (let id = 100; id < 130; id++) f.jobs.push({ id, run_id: 42, name: `unit (3.12, ${id})`, status: 'completed', conclusion: 'success' });
  f.jobs.push({ id: 75, run_id: 42, name: 'test-summary', status: 'completed', conclusion: 'failure' });
  movedRun(f);
  await promote(f);
  assert.equal(f.now(), 0);
  assert.equal(f.outputs.main, 'rebased');
});

test('stops at once on a graded job that failed behind the protected executor', async () => {
  const f = fixture();
  f.jobs.push({ id: 75, run_id: 42, name: 'lint', status: 'completed', conclusion: 'failure' });
  movedRun(f);
  await assert.rejects(promote(f), /Graded run jobs did not pass: lint failure$/);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
});

test('waits for a grade still running behind the protected executor', async () => {
  const f = fixture();
  f.jobs[1].status = 'in_progress';
  f.jobs[1].conclusion = null;
  movedRun(f);
  const grade = f.jobs.find(job => job.name === 'Gate — Required / execute_job');
  const sleep = f.sleep;
  f.sleep = async ms => {
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
    await sleep(ms);
    if (f.now() >= 15000) Object.assign(grade, { status: 'completed', conclusion: 'success' });
  };
  await promote(f);
  assert.equal(f.now(), 15000);
});

for (const [from, called] of [['a run that never called the executor', []],
  ['another branch of the executor', [{ ...CALLED[0], ref: 'refs/heads/dev' }]],
  ["an outsider's copy of the executor", [{ ...CALLED[0], path: CALLED[0].path.replace('the-cloud-clockwork', 'outsider') }]]]) {
  test(`never promotes on a grade that only looks protected: ${from}`, async () => {
    const f = fixture();
    movedRun(f, called);
    await assert.rejects(promote(f), /did not become mergeable within thirty minutes/);
    assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
  });
}

test('never promotes on a lookalike grade beside the failed plain one', async () => {
  const f = fixture();
  movedRun(f);
  f.jobs.push({ id: 72, run_id: 42, name: 'Gate — Required', status: 'completed', conclusion: 'failure' });
  await assert.rejects(promote(f), /Graded run jobs did not pass: Gate — Required failure$/);
  assert.ok(f.writes.every(([kind]) => kind !== 'merge'));
});

const green = 'd'.repeat(40);
const lastPromoted = 'e'.repeat(40);

function graded(f, { head = green, order = 'ahead', files = 'same', short = 'success' } = {}) {
  f.github.rest.git.getTree = async ({ tree_sha }) => ({ data: { tree: [
    { path: 'README.md', sha: tree_sha }, { path: '.github', sha: tree_sha === head ? files : 'same' }] } });
  const compare = f.github.rest.repos.compareCommits;
  f.github.rest.repos.compareCommits = async args => args.head === 'dev' ? { data: { status: order } } : compare(args);
  const paginate = f.github.paginate;
  f.github.paginate = async (method, args) => {
    if (method === f.github.rest.actions.listWorkflowRuns && args.workflow_id === 'dev-push.yml' && args.head_sha === head) {
      assert.deepEqual([args.branch, args.event], ['dev', 'push']);
      return [{ id: 51, head_sha: head, event: 'push', head_branch: 'dev' }];
    }
    if (method === f.github.rest.actions.listJobsForWorkflowRun && args.run_id === 51) {
      return [{ name: 'Short set', run_id: 51, status: 'completed', conclusion: short }];
    }
    return paginate(method, args);
  };
  return f;
}

const sent = (options = {}, head = green) => fixture({ ...options, context: {
  payload: { repository: { full_name: 'owner/repo' }, inputs: { head } } } });

test('promotes the green head the gate was sent while the run sits on a newer dev commit', async () => {
  const f = graded(sent());
  await promote(f);
  assert.equal(f.writes[0][1].head, `promotion/${green}`);
  assert.match(f.writes[0][1].body, new RegExp(`^Graded dev revision: ${green}$`, 'm'));
  assert.equal(f.outputs.graded, green);
  assert.equal(f.outputs.main, 'rebased');
});

for (const [why, options, said] of [
  ['outside dev', { order: 'diverged' }, /is not in the history of dev/],
  ['ahead of dev', { order: 'behind' }, /is not in the history of dev/],
  ['with other workflow files', { files: 'other' }, /has other workflow files than its gate run/],
  ['with a red Short set', { short: 'failure' }, /has no green Short set/],
  ['with a cancelled Short set', { short: 'cancelled' }, /has no green Short set/],
]) {
  test(`refuses a sent head ${why}`, async () => {
    const f = graded(sent(), options);
    await assert.rejects(promote(f), said);
    assert.deepEqual(f.writes, []);
    assert.deepEqual(f.outputs, {});
  });
}

test('refuses a sent head that is not a full commit', async () => {
  const f = graded(sent({}, 'dev'), { head: 'dev' });
  await assert.rejects(promote(f), /cannot release dev: it graded 9{40}$/);
  assert.deepEqual(f.writes, []);
});

test('refuses a sent head that is not ahead of the promoted revision', async () => {
  const f = graded(sent({ promoted: lastPromoted, orders: { [lastPromoted]: 'behind' } }));
  await assert.rejects(promote(f), new RegExp(`is not ahead of the promoted revision ${lastPromoted}`));
  assert.deepEqual(f.writes, []);
});

for (const [short, expected] of [['success', newer], ['failure', GRADED]]) {
  test(`a newer run releases the head its title names only with a green Short set: ${short}`, async () => {
    const f = graded(batchFixture({ candidate: { head_sha: 'f'.repeat(40), display_title: `Tests of ${newer} since ${lastPromoted}` } }),
      { head: newer, short });
    await promote(f);
    assert.equal(f.outputs.graded, expected);
  });
}

for (const [short, closed] of [['success', [3, 4]], ['failure', []]]) {
  test(`the cleanup closes abandoned attempts for a sent head only when it is accepted: ${short}`, async () => {
    const f = graded(cleanupFixture(census(), { context: { sha: 'f'.repeat(40),
      payload: { repository: { full_name: 'owner/repo' }, inputs: { head: current } } } }), { head: current, short });
    await promote.closeAbandoned(f);
    assert.deepEqual(f.pulls.filter(pull => pull.state === 'closed').map(pull => pull.number), closed);
  });
}
