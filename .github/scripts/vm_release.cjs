const OWNER = 'the-cloud-clockwork';
const REPO = 'antoncore';
const FILE = 'stacks/automation-vm/agentihooks-version';
const BASE = 'dev';
const PREFIX = 'agentihooks-release/';
const GATE = 'Gate — Required';

function parse(tag) {
  const match = /^v(\d+)\.(\d+)\.(\d+)$/.exec(tag);
  if (!match) throw new Error(`Not a stable release tag: ${tag}`);
  return match.slice(1).map(Number);
}

function newer(tag, current) {
  const [next, pinned] = [parse(tag), parse(current)];
  const index = next.findIndex((part, i) => part !== pinned[i]);
  return index >= 0 && next[index] > pinned[index];
}

async function deleteBranch(github, api, branch) {
  try {
    await github.rest.git.deleteRef({ ...api, ref: `heads/${branch}` });
  } catch (error) {
    if (![404, 422].includes(error.status)) throw error;
  }
}

async function branchFrom(github, api, branch, sha) {
  try {
    await github.rest.git.createRef({ ...api, ref: `refs/heads/${branch}`, sha });
  } catch (error) {
    if (error.status !== 422) throw error;
    await github.rest.git.updateRef({ ...api, ref: `heads/${branch}`, sha, force: true });
  }
}

async function gate(github, api, sha) {
  const runs = await github.paginate(github.rest.actions.listWorkflowRunsForRepo,
    { ...api, head_sha: sha, event: 'pull_request', per_page: 100 });
  const gates = [];
  for (const run of runs) {
    const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRun,
      { ...api, run_id: run.id, filter: 'latest', per_page: 100 });
    gates.push(...jobs.filter(job => job.name === GATE));
  }
  if (gates.some(job => job.status === 'completed' && job.conclusion === 'success')) return 'success';
  if (gates.length && gates.every(job => job.status === 'completed')) return 'failure';
  return 'pending';
}

async function closeSuperseded(github, api, keep, tag) {
  const pulls = await github.paginate(github.rest.pulls.list, { ...api, state: 'open', base: BASE, per_page: 100 });
  for (const pull of pulls) {
    const older = pull.head.ref.slice(PREFIX.length);
    if (pull.number === keep || !pull.head.ref.startsWith(PREFIX) || pull.head.repo?.full_name !== `${OWNER}/${REPO}` ||
      !/^v\d+\.\d+\.\d+$/.test(older) || !newer(tag, older)) continue;
    await github.rest.pulls.update({ ...api, pull_number: pull.number, state: 'closed' });
    await deleteBranch(github, api, pull.head.ref);
  }
}

module.exports = async ({ github, core, release, sleep = ms => new Promise(resolve => setTimeout(resolve, ms)),
  now = Date.now, wait = 40 * 60 * 1000 }) => {
  const tag = release.startsWith('v') ? release : `v${release}`;
  parse(tag);
  const api = { owner: OWNER, repo: REPO };
  const head = (await github.rest.git.getRef({ ...api, ref: `heads/${BASE}` })).data.object.sha;
  const file = (await github.rest.repos.getContent({ ...api, path: FILE, ref: head })).data;
  const current = Buffer.from(file.content, 'base64').toString().trim();
  if (!newer(tag, current)) {
    core.info(`antoncore ${BASE} pins ${current}; ${tag} is not newer, nothing to raise`);
    return;
  }
  const branch = `${PREFIX}${tag}`;
  const title = `Install agentihooks ${tag} on the automation VM`;
  await branchFrom(github, api, branch, head);
  const raised = (await github.rest.repos.createOrUpdateFileContents({ ...api, path: FILE, branch, sha: file.sha,
    message: title, content: Buffer.from(`${tag}\n`).toString('base64') })).data.commit.sha;
  const open = (await github.rest.pulls.list({ ...api, state: 'open', base: BASE, head: `${OWNER}:${branch}` })).data[0];
  const pull = open || (await github.rest.pulls.create({ ...api, base: 'dev', head: branch, title,
    body: `Raised by the agentihooks release https://github.com/${OWNER}/agentihooks/releases/tag/${tag}.` })).data;
  await closeSuperseded(github, api, pull.number, tag);
  core.info(`Raise pull request ${pull.html_url} at ${raised}`);
  const deadline = now() + wait;
  for (;;) {
    const state = await gate(github, api, raised);
    if (state === 'success') break;
    if (state === 'failure') throw new Error(`${GATE} failed on ${pull.html_url}`);
    if (now() > deadline) throw new Error(`${GATE} did not finish on ${pull.html_url}`);
    await sleep(30 * 1000);
  }
  await github.rest.pulls.merge({ ...api, pull_number: pull.number, sha: raised, merge_method: 'squash' });
  await deleteBranch(github, api, branch);
  core.info(`Merged ${pull.html_url}; antoncore promotion carries ${tag} to the automation VM`);
};
