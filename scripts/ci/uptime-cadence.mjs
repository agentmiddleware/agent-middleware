// Read-only. GitHub's five-minute cron can be delayed or dropped.
import { execFileSync } from 'node:child_process';
import { appendFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const minute = 60_000;
const threshold = 15 * minute;

export function cadence(runs, now, currentRun, scheduledFirstAttempt = false) {
  // A rerun changes run_started_at, so it cannot prove when the original ran.
  // Probe failures are still observations. Canceled and queued runs are not.
  // Compare scheduled starts, excluding time spent running the current probes.
  // Manual checks, pushes, reruns and the standalone CLI measure age as of now.
  const current = runs.find(r => r.event === 'schedule' && String(r.id) === currentRun &&
    r.run_attempt === 1 && r.conclusion === null);
  if (scheduledFirstAttempt && !current) {
    return { state: 'unknown', detail: 'Current scheduled start is unavailable.' };
  }
  const reference = current ? Date.parse(current.run_started_at) : now;
  const starts = runs
    .filter(r => r.event === 'schedule' && String(r.id) !== currentRun &&
      r.run_attempt === 1 && ['success', 'failure'].includes(r.conclusion))
    .map(r => Date.parse(r.run_started_at))
    .sort((a, b) => b - a);

  if (!Number.isFinite(reference) || reference > now || !starts.length ||
      starts.some(t => !Number.isFinite(t) || t > reference)) {
    return { state: 'unknown', detail: 'No usable scheduled run history.' };
  }
  const age = reference - starts[0];
  const timing = current ? 'min before this scheduled start' : 'min ago';
  const gaps = starts.slice(1).map((start, i) => starts[i] - start);
  const history = gaps.length
    ? `${gaps.filter(g => g >= threshold).length} of ${gaps.length} prior intervals were at least 15 min. Longest interval: ${Math.floor(Math.max(...gaps) / minute)} min.`
    : 'No prior intervals to compare.';
  return {
    state: age >= threshold ? 'stale' : 'recent',
    detail: `Last prior scheduled start: ${new Date(starts[0]).toISOString()} (${Math.floor(age / minute)} ${timing}). ${history}`,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const repo = process.env.GITHUB_REPOSITORY || 'agentmiddleware/agent-middleware';
  let result;
  try {
    const response = execFileSync('gh', ['api',
      `repos/${repo}/actions/workflows/uptime-api.yml/runs?event=schedule&per_page=100`,
    ], { encoding: 'utf8', timeout: 10_000, maxBuffer: 10 * 1024 * 1024 });
    const scheduledFirstAttempt = process.env.GITHUB_EVENT_NAME === 'schedule' &&
      process.env.GITHUB_RUN_ATTEMPT === '1';
    result = cadence(JSON.parse(response).workflow_runs, Date.now(), process.env.GITHUB_RUN_ID, scheduledFirstAttempt);
  } catch {
    result = { state: 'unknown', detail: 'Could not read scheduled runs. Check GitHub Actions read access.' };
  }

  const message = `Uptime schedule ${result.state}. ${result.detail}`;
  console.log(message);
  if (process.env.GITHUB_STEP_SUMMARY) {
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### Schedule coverage\n\n${message}\n\nService health during gaps is unknown.\n`);
    if (result.state !== 'recent') console.log(`::warning::${message} Check the independent timer.`);
  }
  if (process.argv.includes('--check') && result.state !== 'recent') process.exitCode = 1;
}
