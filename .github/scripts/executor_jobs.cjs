const EXECUTOR = 'the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main';
const EXECUTOR_REF = 'refs/heads/main';
const ENTRY = /^(.+) \/ (admission|execute(?:_[a-z]+)*)$/;

const attested = run => (run.referenced_workflows || []).some(row => row.path === EXECUTOR && row.ref === EXECUTOR_REF);
const keyOf = (job, name) => JSON.stringify([job.run_attempt ?? null, name]);

function calls(jobs) {
  const found = new Map();
  const refused = new Set();
  for (const job of jobs) {
    const name = job.name || '';
    const entry = ENTRY.exec(name);
    if (!entry) {
      refused.add(keyOf(job, name));
      refused.add(keyOf(job, name.slice(0, Math.max(0, name.lastIndexOf(' / ')))));
      continue;
    }
    const key = keyOf(job, entry[1]);
    if (!found.has(key)) found.set(key, { name: entry[1], parts: new Map() });
    const { parts } = found.get(key);
    if (parts.has(entry[2])) refused.add(key);
    parts.set(entry[2], job);
  }
  for (const key of refused) found.delete(key);
  return found;
}

function fold({ name, parts }) {
  const admission = parts.get('admission');
  if (!admission) return null;
  const ran = [...parts].filter(([part, job]) => part !== 'admission' && job.conclusion !== 'skipped').map(([, job]) => job);
  const live = ran.filter(job => job.conclusion !== 'cancelled');
  const started = live.length ? live : ran.slice(0, 1);
  if (started.length > 1) return null;
  const shared = { name, protected: true, ...('created_at' in admission && { created_at: admission.created_at }) };
  if (admission.conclusion && admission.conclusion !== 'success') return { ...admission, ...shared };
  if (started.length && admission.conclusion === 'success') return { ...started[0], ...shared };
  return { ...admission, ...shared, status: 'queued', conclusion: null, completed_at: null, steps: [],
    runner_id: null, runner_name: null, runner_group_id: null, runner_group_name: null };
}

async function logicalJobs(jobs, readRun) {
  const folded = new Map();
  for (const [key, call] of calls(jobs)) {
    const job = fold(call);
    if (job) folded.set(key, job);
  }
  if (!folded.size || !attested(await readRun())) return jobs;
  const seen = new Set();
  return jobs.flatMap(job => {
    const entry = ENTRY.exec(job.name || '');
    const key = entry && keyOf(job, entry[1]);
    if (!key || !folded.has(key)) return [job];
    if (seen.has(key)) return [];
    seen.add(key);
    return [folded.get(key)];
  });
}

const runJobs = async (github, api, run_id) => logicalJobs(
  await github.paginate(github.rest.actions.listJobsForWorkflowRun, { ...api, run_id, filter: 'latest', per_page: 50 }),
  async () => (await github.rest.actions.getWorkflowRun({ ...api, run_id })).data);

module.exports = { logicalJobs, runJobs };
