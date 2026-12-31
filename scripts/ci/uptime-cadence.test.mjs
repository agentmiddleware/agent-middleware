// No network. Execute the real CLI against a stubbed GitHub API.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import { cadence } from './uptime-cadence.mjs';

const now = Date.UTC(2026, 0, 1);
function run(minutes, overrides = {}) {
  return {
    event: 'schedule', id: minutes, conclusion: 'success', run_attempt: 1,
    run_started_at: new Date(now - minutes * 60_000).toISOString(), ...overrides,
  };
}

test('a failed probe still establishes a recent observation', () => {
  const result = cadence([run(10), run(5, { conclusion: 'failure' })], now);
  assert.equal(result.state, 'recent');
  assert.match(result.detail, /5 min ago.*0 of 1/);
});

test('the current run, manual checks, reruns and canceled or pending runs cannot hide a gap', () => {
  const result = cadence([
    run(1), run(2, { event: 'workflow_dispatch' }), run(3, { run_attempt: 2 }),
    run(4, { conclusion: 'cancelled' }), run(5, { conclusion: null }), run(15),
  ], now, '1');
  assert.equal(result.state, 'stale');
  assert.match(result.detail, /15 min ago/);
  assert.equal(cadence([run(15)], now - 1).state, 'recent');
});

test('scheduled gaps exclude probe duration and warn from exactly 15 minutes', () => {
  const current = run(2, { conclusion: null });
  const short = cadence([run(16), current], now, '2');
  assert.equal(short.state, 'recent');
  assert.match(short.detail, /14 min before this scheduled start/);
  assert.equal(cadence([run(17), current], now, '2').state, 'stale');
  assert.equal(cadence([current], now, '2').state, 'unknown');
});

test('manual checks, pushes, reruns and CLI use wall time, even during a scheduled run', () => {
  for (const overrides of [{ event: 'workflow_dispatch' }, { event: 'push' }, { run_attempt: 2 }]) {
    const current = run(2, { conclusion: null, ...overrides });
    assert.equal(cadence([run(16), current], now, '2').state, 'stale');
  }
  assert.equal(cadence([run(16), run(2, { conclusion: null })], now).state, 'stale');
});

test('a recent run can follow a long blind spot', () => {
  const result = cadence([run(10), run(5), run(1053), run(1068)], now);
  assert.equal(result.state, 'recent');
  assert.match(result.detail, /2 of 3 prior intervals.*1043 min/);
});

test('absent, invalid and future run times do not imply healthy sampling', () => {
  for (const runs of [[], [run(-1)], [run(5, { run_started_at: null })]]) {
    assert.equal(cadence(runs, now).state, 'unknown');
  }
});

test('the Actions report warns without changing probe status and optional --check fails closed', t => {
  const directory = mkdtempSync(join(tmpdir(), 'amw-cadence-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const cli = fileURLToPath(new URL('uptime-cadence.mjs', import.meta.url));
  const env = { PATH: directory, GITHUB_STEP_SUMMARY: join(directory, 'summary') };
  const gh = join(directory, 'gh');
  const history = minutes => {
    const started = new Date(Date.now() - minutes * 60_000).toISOString();
    const response = { workflow_runs: [run(minutes, { run_started_at: started })] };
    writeFileSync(gh, `#!/bin/sh\ncase "$2" in *status=completed*) exit 1;; esac\necho '${JSON.stringify(response)}'\n`, { mode: 0o700 });
  };
  history(5);
  const recent = spawnSync(process.execPath, [cli, '--check'], { env, encoding: 'utf8' });
  assert.equal(recent.status, 0, recent.stderr);
  assert.doesNotMatch(recent.stdout, /::warning::/);
  const missing = spawnSync(process.execPath, [cli, '--check'], {
    env: { ...env, GITHUB_EVENT_NAME: 'schedule', GITHUB_RUN_ATTEMPT: '1', GITHUB_RUN_ID: '99' },
    encoding: 'utf8',
  });
  assert.equal(missing.status, 1);
  assert.match(missing.stdout, /Current scheduled start is unavailable/);
  history(20);
  const stale = spawnSync(process.execPath, [cli], { env, encoding: 'utf8' });
  assert.equal(stale.status, 0, stale.stderr);
  assert.match(stale.stdout, /::warning::Uptime schedule stale/);
  assert.match(readFileSync(env.GITHUB_STEP_SUMMARY, 'utf8'), /Service health during gaps is unknown/);
  writeFileSync(gh, '#!/bin/sh\nexit 1\n');
  const unknown = spawnSync(process.execPath, [cli, '--check'], { env, encoding: 'utf8' });
  assert.equal(unknown.status, 1);
  assert.match(unknown.stdout, /::warning::Uptime schedule unknown/);
});
