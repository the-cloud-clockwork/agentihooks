const BASE = 'dev';
const MAIN = 'main';

async function raise(github, api, branch, number) {
  // ok: vm-release-opens-into-dev
  await github.rest.pulls.create({ ...api, base: BASE, head: branch, title: 'raise' });
  // ok: vm-release-opens-into-dev
  await github.rest.pulls.create({ ...api, base: 'dev', head: branch, title: 'raise' });
  // ok: vm-release-opens-into-dev
  await github.rest.pulls.update({ ...api, pull_number: number, state: 'closed' });
  // ruleid: vm-release-opens-into-dev
  await github.rest.pulls.create({ ...api, base: 'main', head: branch, title: 'raise' });
  // ruleid: vm-release-opens-into-dev
  await github.rest.pulls.create({ ...api, base: MAIN, head: branch, title: 'raise' });
  // ruleid: vm-release-opens-into-dev
  await github.rest.pulls.update({ ...api, pull_number: number, base: 'main' });
}

module.exports = raise;
