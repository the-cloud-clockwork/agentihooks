const { runJobs } = require('./executor_jobs.cjs');

const GATE_EVENT = 'workflow_dispatch';
const GATE_PATH = '.github/workflows/test.yml';
const STARTER = 'tcc-main-ci[bot]';
const GRADE = 'Gate — Required';
const READY = 'Promotion ready';
const LAB_APP = 5243008;
const SHADOW_GRADE = 'lab-shadow/required';
const EXEMPT = ['mutation-start', 'test-summary'];
const settled = job => EXEMPT.includes(job.name.split(' (')[0]) ||
  (job.status === 'completed' && ['success', 'skipped'].includes(job.conclusion));

function besideRelease(jobs) {
  const named = held => EXEMPT.filter(name => jobs.some(job => job.name.split(' (')[0] === name && held(job)));
  const red = named(job => job.status === 'completed' && !['success', 'skipped'].includes(job.conclusion));
  const open = named(job => job.status !== 'completed');
  return [['Red beside the release', red.join(', ') || 'none'], ['Not finished beside the release', open.join(', ') || 'none'],
    ['Mutation in this gate', 'not graded, only in a run of its own']];
}

async function snapshotGradeComplete(github, context, api, report) {
  const jobs = await runJobs(github, api, context.runId);
  const passed = name => jobs.some(job => job.run_id === context.runId && job.name === name &&
    job.status === 'completed' && job.conclusion === 'success');
  if (!passed(READY)) throw new Error('Selected promotion grade is no longer ready');
  report(jobs);
  const red = jobs.filter(job => job.status === 'completed' && !settled(job));
  if (red.length) throw new Error(`Graded run jobs did not pass: ${red.map(job => `${job.name} ${job.conclusion}`).join(', ')}`);
  return passed(GRADE) && jobs.every(settled);
}

async function snapshotChecksComplete(github, api, snapshot, number) {
  let cursor = null;
  let complete = true;
  do {
    const result = await github.graphql(`query($owner: String!, $repo: String!, $snapshot: GitObjectID!, $number: Int!, $cursor: String) {
      repository(owner: $owner, name: $repo) {
        object(oid: $snapshot) { ... on Commit { statusCheckRollup {
          contexts(first: 100, after: $cursor) {
            nodes {
              ... on CheckRun { name status conclusion isRequired(pullRequestNumber: $number) }
              ... on StatusContext { context state isRequired(pullRequestNumber: $number) }
            }
            pageInfo { hasNextPage endCursor }
          }
        } } }
      }
    }`, { ...api, snapshot, number, cursor });
    const contexts = result.repository.object.statusCheckRollup?.contexts;
    for (const check of contexts?.nodes || []) {
      if (!check.isRequired) continue;
      const pending = check.context ? ['EXPECTED', 'PENDING'].includes(check.state) : check.status !== 'COMPLETED';
      const passed = check.context ? check.state === 'SUCCESS' : ['SUCCESS', 'SKIPPED', 'NEUTRAL'].includes(check.conclusion);
      if (!pending && !passed) throw new Error(`Required snapshot check failed: ${check.context || check.name}`);
      if (pending) complete = false;
    }
    cursor = contexts?.pageInfo.hasNextPage ? contexts.pageInfo.endCursor : null;
  } while (cursor);
  return complete;
}

async function labGradePassed(github, api, snapshot) {
  const runs = (await github.paginate(github.rest.checks.listForRef, { ...api, ref: snapshot, app_id: LAB_APP, per_page: 100 }))
    .filter(run => run.app?.id === LAB_APP).sort((a, b) => b.id - a.id);
  const gate = runs.find(run => run.name === GRADE);
  if (gate) {
    if (gate.status !== 'completed') return false;
    if (gate.conclusion !== 'success') throw new Error(`The lab ended ${GRADE} ${gate.conclusion} on the snapshot: ${gate.html_url}`);
    return true;
  }
  const shadow = runs.find(run => run.name === SHADOW_GRADE && run.status === 'completed');
  if (shadow) throw new Error(`The lab graded the snapshot without ${GRADE}, its shadow grade ended ${shadow.conclusion}: ${shadow.html_url}`);
  return false;
}

function repeating(sleep) {
  return async (request, landed) => {
    for (let attempt = 0; ; attempt++) {
      try {
        const found = attempt ? await landed() : undefined;
        return found || await request();
      } catch (error) {
        if (!(error.status >= 500 && error.status < 600)) throw error;
        if (attempt === 3) {
          const found = await landed();
          if (found) return found;
          throw error;
        }
        await sleep(5000 * 2 ** attempt);
      }
    }
  };
}

async function deleteSnapshot(github, api, ref) {
  try {
    await github.rest.git.deleteRef({ ...api, ref });
  } catch (error) {
    if (error.status !== 404 && !(error.status === 422 && error.message.includes('Reference does not exist'))) throw error;
  }
}

async function supersededBy(github, api, graded, main) {
  const promoted = /^Graded dev revision: ([0-9a-f]{40})$/m.exec(main.commit.message)?.[1];
  if (!promoted || (await github.rest.repos.compareCommits({ ...api, base: promoted, head: graded })).data.status === 'ahead') return null;
  return promoted;
}

const gradedHead = run => /^Tests of ([0-9a-f]{40}) since /.exec(run.display_title || '')?.[1] || run.head_sha;

async function gateOf(github, context, api, repository) {
  if (context.actor !== STARTER) throw new Error(`The release was started by ${context.actor}, only CI starts one`);
  const { head, gate } = context.payload.inputs || {};
  if (!/^[0-9]+$/.test(gate || '')) throw new Error('The release names no gate run');
  const run = (await github.rest.actions.getWorkflowRun({ ...api, run_id: Number(gate) })).data;
  const wrong = [
    [run.path?.split('@')[0] === GATE_PATH, `is a run of ${run.path}`],
    [run.event === GATE_EVENT && run.head_branch === 'dev', `ran for ${run.event} on ${run.head_branch}`],
    [run.head_repository?.full_name === repository, 'ran for another repository'],
    [run.actor?.login === STARTER, `was started by ${run.actor?.login}`],
    [gradedHead(run) === head, `graded ${gradedHead(run)}`],
  ].filter(([holds]) => !holds).map(([, why]) => why);
  if (wrong.length) throw new Error(`The gate run ${gate} cannot release ${head}: it ${wrong.join(', ')}`);
  if (!(await runJobs(github, api, run.id)).some(job => job.run_id === run.id && job.name === READY &&
      job.status === 'completed' && job.conclusion === 'success')) throw new Error(`The gate run ${gate} is not ready to release`);
  return { ...context, sha: run.head_sha, runId: run.id };
}

async function refusal(github, api, head, tip) {
  if (!/^[0-9a-f]{40}$/.test(head)) return 'is not a full commit';
  const order = (await github.rest.repos.compareCommits({ ...api, base: head, head: 'dev' })).data.status;
  if (!['ahead', 'identical'].includes(order)) return 'is not in the history of dev';
  const files = async sha => (await github.rest.git.getTree({ ...api, tree_sha: sha })).data.tree
    .find(entry => entry.path === '.github')?.sha;
  if (await files(head) !== await files(tip)) return 'has other workflow files than its gate run';
  const pushes = await github.paginate(github.rest.actions.listWorkflowRuns, {
    ...api, workflow_id: 'dev-push.yml', branch: 'dev', event: 'push', head_sha: head, per_page: 100,
  });
  for (const push of pushes.filter(run => run.head_sha === head && run.event === 'push' && run.head_branch === 'dev')) {
    const jobs = await runJobs(github, api, push.id);
    if (jobs.some(job => job.name === 'Short set' && job.status === 'completed' && job.conclusion === 'success')) return null;
  }
  return 'has no green Short set';
}

async function newerGreenGrade(github, context, api) {
  const current = (await github.rest.actions.getWorkflowRun({ ...api, run_id: context.runId })).data;
  const runs = await github.paginate(github.rest.actions.listWorkflowRuns, {
    ...api, workflow_id: current.workflow_id, branch: 'dev', event: GATE_EVENT,
    created: `>=${current.created_at}`, per_page: 100,
  });
  for (const run of runs.filter(run => run.run_number > current.run_number &&
      run.event === GATE_EVENT && run.head_branch === 'dev' && !(run.run_attempt === 1 && run.status === 'queued'))
    .sort((a, b) => b.run_number - a.run_number)) {
    const jobs = await runJobs(github, api, run.id);
    if (!jobs.some(job => job.run_id === run.id && job.name === READY &&
        job.status === 'completed' && job.conclusion === 'success')) continue;
    const head = gradedHead(run);
    if ((await github.rest.repos.compareCommits({ ...api, base: context.sha, head })).data.status === 'ahead' &&
        (head === run.head_sha || !await refusal(github, api, head, run.head_sha))) {
      return { ...run, head_sha: head };
    }
  }
  return null;
}

async function endSuperseded(core, graded, main, promoted, reason = 'Main already promoted dev') {
  core.setOutput('graded', graded);
  core.setOutput('superseded', promoted);
  await core.summary.addHeading('Promotion superseded').addTable([
    ['Graded dev', graded], ['Main', main.sha], [reason, promoted],
  ]).write();
}

module.exports = async ({ github, context, core, sleep = ms => new Promise(resolve => setTimeout(resolve, ms)), now = Date.now }) => {
  const { owner, repo } = context.repo;
  const repository = `${owner}/${repo}`;
  if (context.eventName !== GATE_EVENT || context.ref !== 'refs/heads/dev' ||
      context.payload.repository.full_name !== repository) return;
  const api = { owner, repo };
  context = await gateOf(github, context, api, repository);
  const sent = context.payload.inputs.head;
  const refused = await refusal(github, api, sent, context.sha);
  if (refused) throw new Error(`The graded head ${sent} ${refused}`);
  const held = await supersededBy(github, api, sent, (await github.rest.repos.getCommit({ ...api, ref: 'main' })).data);
  if (held && held !== sent) throw new Error(`The graded head ${sent} is not ahead of the promoted revision ${held}`);
  context = { ...context, sha: sent };
  const triggering = context;
  const newer = await newerGreenGrade(github, triggering, api);
  if (newer) {
    core.setOutput('superseded', newer.head_sha);
    await core.summary.addHeading('Older graded head skipped').addTable([
      ['Triggering dev', triggering.sha], ['Newest green dev', newer.head_sha],
    ]).write();
    context = { ...context, sha: newer.head_sha, runId: newer.id };
  }
  const graded = (await github.rest.repos.getCommit({ ...api, ref: context.sha })).data;
  let main = (await github.rest.repos.getCommit({ ...api, ref: 'main' })).data;
  if (newer && main.commit.tree.sha === graded.commit.tree.sha) {
    return endSuperseded(core, triggering.sha, main, newer.head_sha, 'Newer green dev already promoted');
  }
  let beside = [];
  if (main.commit.tree.sha !== graded.commit.tree.sha) {
    const head = `promotion/${context.sha}`;
    const ref = `heads/${head}`;
    const listPulls = async () => (await github.rest.pulls.list({ ...api, state: 'open', base: 'main', head: `${owner}:${head}` })).data;
    const pulls = await listPulls();
    const ask = repeating(sleep);
    let promoted = await supersededBy(github, api, context.sha, main);
    if (promoted) return endSuperseded(core, context.sha, main, promoted);
    const body = `Graded dev revision: ${context.sha}\n\nTests: ${context.serverUrl}/${repository}/actions/runs/${context.runId}`;
    let snapshot;
    try {
      snapshot = (await github.rest.git.getRef({ ...api, ref })).data.object.sha;
    } catch (error) {
      if (error.status !== 404 || pulls.length) throw error;
      snapshot = (await github.rest.git.createCommit({
        ...api, message: `Promote green dev to main\n\n${body}`, tree: graded.commit.tree.sha, parents: [main.sha],
      })).data.sha;
      await github.rest.git.createRef({ ...api, ref: `refs/${ref}`, sha: snapshot });
    }
    const staged = (await github.rest.git.getCommit({ ...api, commit_sha: snapshot })).data;
    if (staged.tree.sha !== graded.commit.tree.sha || staged.parents.length !== 1 || staged.parents[0].sha !== main.sha) {
      throw new Error('Promotion snapshot is not the graded tree on main');
    }
    const pull = pulls[0] || await ask(async () => (await github.rest.pulls.create({
      ...api, base: 'main', head, title: 'Promote green dev to main', body,
    })).data, async () => (await listPulls())[0]);
    if (pull.head.sha !== snapshot || pull.head.repo.full_name !== repository || pull.base.ref !== 'main') {
      throw new Error('Promotion pull request does not match the snapshot commit');
    }
    let runPassed = false;
    let ready = false;
    let previousPoll;
    const reportPoll = jobs => {
      beside = besideRelease(jobs);
      const unsettled = jobs.filter(job => job.status !== 'completed')
        .map(job => `${job.name} ${job.status}`).sort();
      const poll = `Promotion grade poll: unsettled jobs=${unsettled.join(', ') || 'none'}`;
      if (poll !== previousPoll) {
        core.info(poll);
        previousPoll = poll;
      }
    };
    core.info('Waiting for the graded run and the required gate of the lab before merging.');
    const deadline = now() + 30 * 60 * 1000;
    while (now() < deadline) {
      const latest = (await github.rest.pulls.get({ ...api, pull_number: pull.number })).data;
      if (latest.head.sha !== snapshot) throw new Error('Promotion pull request moved away from the graded head');
      if (latest.mergeable === false) throw new Error('Promotion pull request has merge conflicts');
      runPassed ||= await snapshotGradeComplete(github, context, api, reportPoll);
      const labPassed = await labGradePassed(github, api, snapshot);
      const complete = runPassed && labPassed && await snapshotChecksComplete(github, api, snapshot, pull.number);
      if (complete && latest.mergeable === true && ['clean', 'unstable'].includes(latest.mergeable_state)) {
        ready = true;
        break;
      }
      await sleep(Math.min(5000, Math.max(0, deadline - now())));
    }
    if (!ready) throw new Error('Promotion checks did not become mergeable within thirty minutes');
    const current = (await github.rest.repos.getCommit({ ...api, ref: 'main' })).data;
    if (current.sha !== main.sha) {
      promoted = await supersededBy(github, api, context.sha, current);
      if (promoted) {
        await github.rest.pulls.update({ ...api, pull_number: pull.number, state: 'closed' });
        await deleteSnapshot(github, api, ref);
        return endSuperseded(core, context.sha, current, promoted);
      }
      throw new Error('Promotion snapshot is stale, main moved during the wait');
    }
    const latestGreen = await newerGreenGrade(github, triggering, api);
    if (newer && !latestGreen) throw new Error('Selected promotion grade is no longer ready');
    if (latestGreen && latestGreen.head_sha !== context.sha) {
      await github.rest.pulls.update({ ...api, pull_number: pull.number, state: 'closed' });
      await deleteSnapshot(github, api, ref);
      return endSuperseded(core, context.sha, main, latestGreen.head_sha, 'Newer green dev awaiting promotion');
    }
    const merged = await ask(async () => (await github.rest.pulls.merge({
      ...api, pull_number: pull.number, sha: snapshot, merge_method: 'squash', commit_message: body,
    })).data, async () => {
      const latest = (await github.rest.pulls.get({ ...api, pull_number: pull.number })).data;
      if (latest.head.sha !== snapshot) throw new Error('Promotion pull request moved away from the graded head');
      if (latest.merged) return { merged: true, sha: latest.merge_commit_sha };
      if (latest.mergeable !== true || !['clean', 'unstable'].includes(latest.mergeable_state)) {
        throw new Error('Promotion pull request is no longer mergeable');
      }
      if (!await snapshotGradeComplete(github, context, api, reportPoll) ||
          !await labGradePassed(github, api, snapshot) ||
          !await snapshotChecksComplete(github, api, snapshot, pull.number)) {
        throw new Error('Promotion checks changed before the merge was repeated');
      }
      if ((await github.rest.repos.getCommit({ ...api, ref: 'main' })).data.sha !== main.sha) {
        throw new Error('Promotion snapshot is stale, main moved before the merge was repeated');
      }
      const green = await newerGreenGrade(github, triggering, api);
      if (green && green.head_sha !== context.sha || newer && !green) {
        throw new Error('Selected promotion grade changed before the merge was repeated');
      }
    });
    if (!merged.merged) throw new Error('GitHub refused the promotion merge');
    main = (await github.rest.repos.getCommit({ ...api, ref: merged.sha })).data;
    if (main.commit.tree.sha !== graded.commit.tree.sha) throw new Error('Promoted tree differs from the graded dev tree');
    await deleteSnapshot(github, api, ref);
    core.setOutput('pull-request', pull.html_url);
  }
  core.setOutput('graded', context.sha);
  core.setOutput('main', main.sha);
  await core.summary.addHeading('Promotion').addTable([
    ['Graded dev', context.sha], ['Promoted main', main.sha], ['Tree', graded.commit.tree.sha], ...beside,
  ]).write();
};

module.exports.closeAbandoned = async ({ github, context, core, app, deadline = Infinity }) => {
  const { owner, repo } = context.repo;
  const repository = `${owner}/${repo}`;
  if (context.eventName !== GATE_EVENT || context.ref !== 'refs/heads/dev' ||
      context.payload.repository.full_name !== repository) return;
  if (!app) throw new Error('The promotion App slug is required to recognise its own pull requests');
  const api = { owner, repo };
  const run = `${context.serverUrl}/${repository}/actions/runs/${context.runId}`;
  context = await gateOf(github, context, api, repository);
  const sent = context.payload.inputs.head;
  if (await refusal(github, api, sent, context.sha)) return;
  context = { ...context, sha: sent };
  const outcomes = [];
  const failures = [];
  const open = await github.paginate(github.rest.pulls.list, { ...api, state: 'open', base: 'main', per_page: 100 });
  for (const [index, pull] of open.entries()) {
    if (Date.now() > deadline) {
      outcomes.push([`${open.length - index} not examined`, '', 'left for the next run, the cleanup time budget ran out']);
      break;
    }
    const graded = /^promotion\/([0-9a-f]{40})$/.exec(pull.head.ref)?.[1];
    if (!graded || graded === context.sha || pull.user?.login !== `${app}[bot]` ||
        pull.head.repo?.full_name !== repository || pull.base.ref !== 'main') continue;
    try {
      if ((await github.rest.repos.compareCommits({ ...api, base: graded, head: context.sha })).data.status !== 'ahead') continue;
      await github.rest.issues.createComment({ ...api, issue_number: pull.number,
        body: `Abandoned: graded dev revision ${context.sha} supersedes ${graded}. Closed by the promotion run ${run}.` });
      await github.rest.pulls.update({ ...api, pull_number: pull.number, state: 'closed' });
      const ref = `heads/${pull.head.ref}`;
      let snapshot = 'deleted';
      try {
        if ((await github.rest.git.getRef({ ...api, ref })).data.object.sha === pull.head.sha) await deleteSnapshot(github, api, ref);
        else snapshot = 'kept, it moved';
      } catch (error) {
        if (error.status !== 404) throw error;
        snapshot = 'already gone';
      }
      outcomes.push([`#${pull.number}`, graded, `closed, snapshot ${snapshot}`]);
    } catch (error) {
      failures.push(`#${pull.number}: ${error.message}`);
      outcomes.push([`#${pull.number}`, graded, `failed: ${error.message}`]);
    }
  }
  await core.summary.addHeading('Abandoned promotion pull requests')
    .addTable([['Pull request', 'Graded dev', 'Outcome'], ...outcomes]).write();
  if (failures.length) throw new Error(`Abandoned promotion cleanup failed: ${failures.join('; ')}`);
};

module.exports.EXEMPT = EXEMPT;
