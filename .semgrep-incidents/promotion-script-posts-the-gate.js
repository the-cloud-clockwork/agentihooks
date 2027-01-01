const GRADE = 'Gate — Required';

async function postsTheStatus(github, api, snapshot) {
  // ruleid: promotion-script-posts-the-gate
  await github.rest.repos.createCommitStatus({ ...api, sha: snapshot, context: GRADE, state: 'success' });
}

async function postsACheckRun(github, api, snapshot) {
  // ruleid: promotion-script-posts-the-gate
  await github.rest.checks.create({ ...api, head_sha: snapshot, name: GRADE, conclusion: 'success' });
}

async function readsTheLabsCheckRun(github, api, snapshot) {
  // ok: promotion-script-posts-the-gate
  const runs = await github.paginate(github.rest.checks.listForRef, { ...api, ref: snapshot, per_page: 100 });
  return runs.find(run => run.name === GRADE);
}

async function readsTheStatuses(github, api, snapshot) {
  // ok: promotion-script-posts-the-gate
  return github.paginate(github.rest.repos.listCommitStatusesForRef, { ...api, ref: snapshot, per_page: 100 });
}

module.exports = { postsTheStatus, postsACheckRun, readsTheLabsCheckRun, readsTheStatuses };
