const OWNER = 'the-cloud-clockwork';
const REPO = 'antoncore';
const FILE = 'stacks/automation-vm/agentihooks-version';
const BASE = 'dev';
const PREFIX = 'agentihooks-release/';
const STABLE = /^v(\d+)\.(\d+)\.(\d+)$/;
const AUTHOR = 'tcc-main-ci[bot]';
const GATE = 'Gate — Required';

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

async function gate(github, api, sha) {
  const runs = await github.paginate(github.rest.actions.listWorkflowRunsForRepo,
    { ...api, head_sha: sha, event: 'pull_request', per_page: 100 });
  for (const run of runs) {
    const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRun,
      { ...api, run_id: run.id, filter: 'latest', per_page: 100 });
    if (jobs.some(job => job.name === GATE && job.status === 'completed' && job.conclusion === 'success')) return true;
  }
  return false;
}

async function mergeGreen(github, core, api, current) {
  const pulls = await github.paginate(github.rest.pulls.list, { ...api, state: 'open', base: BASE, per_page: 100 });
  for (const pull of pulls) {
    const tag = raiseTag(pull);
    if (!tag || pull.user?.login !== AUTHOR) continue;
    if (!newer(tag, current)) {
      core.info(`${pull.html_url} raises ${tag}, not newer than the pinned ${current}; left open`);
      continue;
    }
    const files = await github.paginate(github.rest.pulls.listFiles, { ...api, pull_number: pull.number, per_page: 100 });
    if (files.length !== 1 || files[0].filename !== FILE) {
      core.info(`${pull.html_url} changes more than ${FILE}; left for a person`);
      continue;
    }
    const raised = (await github.rest.repos.getContent({ ...api, path: FILE, ref: pull.head.sha })).data;
    if (Buffer.from(raised.content, 'base64').toString().trim() !== tag) {
      core.info(`${pull.html_url} does not pin ${tag}; left for a person`);
      continue;
    }
    if (!await gate(github, api, pull.head.sha)) {
      core.info(`${pull.html_url} waits for ${GATE} on ${pull.head.sha}`);
      continue;
    }
    await github.rest.pulls.merge({ ...api, pull_number: pull.number, sha: pull.head.sha, merge_method: 'squash' });
    await deleteBranch(github, api, pull.head.ref);
    core.info(`Merged ${pull.html_url}; promotion carries ${tag} to the automation VM`);
  }
}

async function raise(github, core, api, release) {
  const tag = release.startsWith('v') ? release : `v${release}`;
  parse(tag);
  const head = (await github.rest.git.getRef({ ...api, ref: `heads/${BASE}` })).data.object.sha;
  const file = (await github.rest.repos.getContent({ ...api, path: FILE, ref: head })).data;
  const current = Buffer.from(file.content, 'base64').toString().trim();
  if (!newer(tag, current)) {
    core.info(`${REPO} ${BASE} pins ${current}; ${tag} is not newer, nothing to raise`);
    return current;
  }
  const raises = (await github.paginate(github.rest.pulls.list, { ...api, state: 'open', base: BASE, per_page: 100 }))
    .map(pull => ({ pull, raised: raiseTag(pull) })).filter(({ raised }) => raised);
  const ahead = raises.find(({ pull, raised }) => pull.user?.login === AUTHOR && !newer(tag, raised));
  if (ahead) {
    core.info(`${ahead.pull.html_url} already raises ${ahead.raised}; nothing newer to raise`);
    return current;
  }
  const branch = `${PREFIX}${tag}`;
  const title = `Install agentihooks ${tag} on the automation VM`;
  await branchFrom(github, api, branch, head);
  await github.rest.repos.createOrUpdateFileContents({ ...api, path: FILE, branch, sha: file.sha,
    message: title, content: Buffer.from(`${tag}\n`).toString('base64') });
  const pull = (await github.rest.pulls.create({ ...api, base: 'dev', head: branch, title,
    body: `Raised by the agentihooks release https://github.com/${OWNER}/agentihooks/releases/tag/${tag}. ` +
      'The agentihooks VM release workflow squash merges it once Gate — Required passes on its head.' })).data;
  for (const { pull: older } of raises.filter(({ raised }) => newer(tag, raised))) {
    await github.rest.pulls.update({ ...api, pull_number: older.number, state: 'closed' });
    await deleteBranch(github, api, older.head.ref);
  }
  core.info(`Raise pull request ${pull.html_url} sets ${FILE} to ${tag}`);
  return current;
}

module.exports = async ({ github, core, release }) => {
  const api = { owner: OWNER, repo: REPO };
  await mergeGreen(github, core, api, await raise(github, core, api, release));
};
