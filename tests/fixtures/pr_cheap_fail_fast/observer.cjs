const fs = require('node:fs');

const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const calls = [];
let index = 0;
const snapshots = input.snapshots;
const current = () => snapshots[Math.min(index, snapshots.length - 1)];
const actions = {
  getWorkflowRun: async (args) => {
    calls.push(['run', args]);
    return { data: current().run };
  },
  listJobsForWorkflowRunAttempt: async (args) => {
    calls.push(['jobs', args]);
    return { data: { jobs: current().jobs } };
  },
  cancelWorkflowRun: async (args) => {
    calls.push(['cancel', args]);
  },
};
const github = {
  rest: { actions },
  paginate: async (method, args) => {
    if (method !== actions.listJobsForWorkflowRunAttempt) throw new Error('Wrong pagination endpoint');
    calls.push(['paginate', args]);
    return (await method(args)).data.jobs;
  },
};
const context = { repo: { owner: 'o', repo: 'r' }, payload: { workflow_run: input.source } };
const core = {
  info: (message) => calls.push(['info', message]),
  setFailed: (message) => calls.push(['failed', message]),
};
globalThis.setTimeout = (callback, milliseconds) => {
  calls.push(['sleep', milliseconds]);
  index += 1;
  callback();
};
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
new AsyncFunction('github', 'context', 'core', input.script)(github, context, core)
  .then(() => process.stdout.write(JSON.stringify(calls)))
  .catch((error) => { process.stderr.write(error.stack); process.exitCode = 1; });
