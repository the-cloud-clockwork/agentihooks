const { runJobs } = require('./executor_jobs.cjs');

const OWNER = 'the-cloud-clockwork';
const REPO = 'antoncore';
const FILE = 'stacks/automation-vm/agentihooks-version';
const BASE = 'dev';
const PREFIX = 'agentihooks-release/';
const STABLE = /^v(\d+)\.(\d+)\.(\d+)$/;
const COMMIT = /^[0-9a-f]{40}$/;
const AUTHOR = 'tcc-main-ci[bot]';
const GATE = 'Gate — Required';
const UNSTARTED_MS = 60 * 60 * 1000;

function parse(tag) {
  const match = STABLE.exec(tag);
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

function raiseTag(pull) {
  const tag = pull.head.ref.slice(PREFIX.length);
  return pull.head.ref.startsWith(PREFIX) && pull.head.repo?.full_name === `${OWNER}/${REPO}` && STABLE.test(tag) ? tag : null;
}

async function gate(github, api, pull) {
  const runs = await github.paginate(github.rest.actions.listWorkflowRunsForRepo,
    { ...api, head_sha: pull.head.sha, event: 'pull_request', per_page: 100 });
  if (!runs.length) return Date.now() - Date.parse(pull.created_at) < UNSTARTED_MS ? 'running' : 'red';
  const gates = [];
  for (const run of runs) gates.push(...(await runJobs(github, api, run.id)).filter(job => job.name === GATE));
  if (gates.some(job => job.status === 'completed' && job.conclusion === 'success')) return 'green';
  return (gates.length ? gates : runs).some(row => row.status !== 'completed') ? 'running' : 'red';
}

async function pinned(github, api, ref) {
  const file = (await github.rest.repos.getContent({ ...api, path: FILE, ref })).data;
  return { tag: Buffer.from(file.content, 'base64').toString().trim(), sha: file.sha };
}

async function mergeGreen(github, core, api, head, current) {
  let waiting = null;
  let refused = null;
  const merged = new Set();
  const raises = (await github.paginate(github.rest.pulls.list, { ...api, state: 'open', base: BASE, per_page: 100 }))
    .map(pull => ({ pull, raised: raiseTag(pull) })).filter(({ raised }) => raised)
    .sort((a, b) => (newer(b.raised, a.raised) ? 1 : -1));
  for (const { pull, raised: tag } of raises) {
    if (pull.user?.login !== AUTHOR) continue;
    if (!newer(tag, current)) {
      core.info(`${pull.html_url} raises ${tag}, not newer than the pinned ${current}; left open`);
      continue;
    }
    const files = await github.paginate(github.rest.pulls.listFiles, { ...api, pull_number: pull.number, per_page: 100 });
    if (files.length !== 1 || files[0].filename !== FILE) {
      core.info(`${pull.html_url} changes more than ${FILE}; left for a person`);
      continue;
    }
    if ((await pinned(github, api, pull.head.sha)).tag !== tag) {
      core.info(`${pull.html_url} does not pin ${tag}; left for a person`);
      continue;
    }
    const verdict = await gate(github, api, pull);
    if (verdict !== 'green') {
      core.info(`${pull.html_url} has a ${verdict} ${GATE} on ${pull.head.sha}`);
      if (verdict === 'running') waiting ??= { pull, raised: tag };
      continue;
    }
    try {
      head = (await github.rest.pulls.merge({ ...api, pull_number: pull.number, sha: pull.head.sha, merge_method: 'squash' })).data.sha;
    } catch (error) {
      if (![405, 409].includes(error.status)) throw error;
      refused ??= error;
      continue;
    }
    current = tag;
    merged.add(pull);
    await deleteBranch(github, api, pull.head.ref);
    core.info(`Merged ${pull.html_url}; promotion carries ${tag} to the automation VM`);
  }
  return { head, current, waiting, refused, raises: raises.filter(({ pull }) => !merged.has(pull)) };
}

async function raise(github, core, api, tag, { head, current, waiting, raises }) {
  if (!newer(tag, current)) {
    core.info(`${REPO} ${BASE} pins ${current}; ${tag} is not newer, nothing to raise`);
    return;
  }
  const ahead = raises.find(({ pull, raised }) => pull.user?.login === AUTHOR && !newer(tag, raised));
  if (ahead) {
    core.info(`${ahead.pull.html_url} already raises ${ahead.raised}; nothing newer to raise`);
    return;
  }
  if (waiting) {
    core.info(`${waiting.pull.html_url} still waits for ${GATE}; a run after its verdict raises ${tag}`);
    return;
  }
  const branch = `${PREFIX}${tag}`;
  const title = `Install agentihooks ${tag} on the automation VM`;
  const { sha } = await pinned(github, api, head);
  await branchFrom(github, api, branch, head);
  await github.rest.repos.createOrUpdateFileContents({ ...api, path: FILE, branch, sha,
    message: title, content: Buffer.from(`${tag}\n`).toString('base64') });
  const pull = (await github.rest.pulls.create({ ...api, base: 'dev', head: branch, title,
    body: `Raised by the agentihooks release https://github.com/${OWNER}/agentihooks/releases/tag/${tag}. ` +
      'The agentihooks VM release workflow squash merges it once Gate — Required passes on its head.' })).data;
  for (const { pull: older } of raises.filter(({ raised }) => newer(tag, raised))) {
    await github.rest.pulls.update({ ...api, pull_number: older.number, state: 'closed' });
    await deleteBranch(github, api, older.head.ref);
  }
  core.info(`Raise pull request ${pull.html_url} sets ${FILE} to ${tag}`);
}

module.exports = async ({ github, core, release }) => {
  const tag = release.startsWith('v') ? release : `v${release}`;
  parse(tag);
  const api = { owner: OWNER, repo: REPO };
  const head = (await github.rest.git.getRef({ ...api, ref: `heads/${BASE}` })).data.object.sha;
  const current = (await pinned(github, api, head)).tag;
  if (COMMIT.test(current)) {
    core.info(`${REPO} ${BASE} pins the commit ${current}; left alone, ${tag} is not raised`);
    return;
  }
  const state = await mergeGreen(github, core, api, head, current);
  await raise(github, core, api, tag, state);
  if (state.refused) throw state.refused;
};
