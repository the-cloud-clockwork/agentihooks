const OWNER = 'the-cloud-clockwork';
const REPO = 'antoncore';
const FILE = 'stacks/automation-vm/agentihooks-version';
const BASE = 'dev';
const PREFIX = 'agentihooks-release/';
const STABLE = /^v(\d+)\.(\d+)\.(\d+)$/;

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

module.exports = async ({ github, core, release }) => {
  const tag = release.startsWith('v') ? release : `v${release}`;
  parse(tag);
  const api = { owner: OWNER, repo: REPO };
  const head = (await github.rest.git.getRef({ ...api, ref: `heads/${BASE}` })).data.object.sha;
  const file = (await github.rest.repos.getContent({ ...api, path: FILE, ref: head })).data;
  const current = Buffer.from(file.content, 'base64').toString().trim();
  if (!newer(tag, current)) {
    core.info(`${REPO} ${BASE} pins ${current}; ${tag} is not newer, nothing to raise`);
    return;
  }
  const raises = (await github.paginate(github.rest.pulls.list, { ...api, state: 'open', base: BASE, per_page: 100 }))
    .map(pull => ({ pull, raised: raiseTag(pull) })).filter(({ raised }) => raised);
  const ahead = raises.find(({ raised }) => raised !== tag && !newer(tag, raised));
  if (ahead) {
    core.info(`${ahead.pull.html_url} already raises ${ahead.raised}; ${tag} is not newer`);
    return;
  }
  const branch = `${PREFIX}${tag}`;
  const title = `Install agentihooks ${tag} on the automation VM`;
  await branchFrom(github, api, branch, head);
  await github.rest.repos.createOrUpdateFileContents({ ...api, path: FILE, branch, sha: file.sha,
    message: title, content: Buffer.from(`${tag}\n`).toString('base64') });
  const open = raises.find(({ raised }) => raised === tag)?.pull;
  const pull = open || (await github.rest.pulls.create({ ...api, base: 'dev', head: branch, title,
    body: `Raised by the agentihooks release https://github.com/${OWNER}/agentihooks/releases/tag/${tag}. ` +
      'The agentihooks release merge workflow squash merges it once CI Validate passes on its head.' })).data;
  for (const { pull: older } of raises.filter(({ raised }) => newer(tag, raised))) {
    await github.rest.pulls.update({ ...api, pull_number: older.number, state: 'closed' });
    await deleteBranch(github, api, older.head.ref);
  }
  core.info(`Raise pull request ${pull.html_url} sets ${FILE} to ${tag}`);
};
