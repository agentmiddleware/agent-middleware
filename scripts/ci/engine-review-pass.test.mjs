// Run: node --test scripts/ci/engine-review-pass.test.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

// Execute the workflow's actual script so the gate stays inline and tests cannot
// drift onto a separate implementation. No GitHub calls leave this harness.
const workflow = readFileSync(new URL('../../.github/workflows/engine-review-pass.yml', import.meta.url), 'utf8');
const job = workflow.split(/^  engine-review-pass:\s*$/m)[1]?.split(/^  [\w-]+:/m)[0];
const script = job?.match(/^          script: \|\n((?: {12}[^\n]*\n|\n)+)/m)?.[1]
  .replace(/^ {12}/gm, '');
assert.ok(script, 'Engine Review Pass inline script must be present');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const runGate = new AsyncFunction('github', 'context', 'core', script);

const HEAD = 'abcdef01'.repeat(5);
const NO_PASS = 'Engine Review Pass failed: No passing review from a non-author engine for current head SHA. A marker counts only in a pull request review, not in a comment.';
const INVALID_AUTHOR = 'Invalid author engine. Please use an engine branch prefix such as gemini/ or claude/.';
const blockedBy = (engine) => `Engine Review Pass blocked: Blocked by ${engine}`;
const changesRequestedBy = (login) => `Engine Review Pass blocked: Changes requested by ${login}`;

function review(engine = 'qwen', overrides = {}) {
  return {
    id: 1,
    state: 'APPROVED',
    submitted_at: '2026-11-18T12:00:00Z',
    author_association: 'OWNER',
    user: { login: 'trusted-reviewer' },
    body: `REVIEW: PASS ${engine} ${HEAD}`,
    ...overrides,
  };
}

async function evaluate({
  branch = 'cursor/fix',
  reviews = [],
  comments = [],
  commits = [],
  commitCount = commits.length,
  body = '',
  labels = [],
  createCommitStatus,
  headRepo = { full_name: 'example/example' },
  openPulls = [],
  openPullsLater = openPulls,
  failingEndpoint = null,
  eventName = 'pull_request',
  action = 'opened',
  payloadExtras = {},
  number = 1,
  allowWarnings = false,
  allowErrors = false,
  expectStatuses = 1,
} = {}) {
  const statuses = [];
  const failures = [];
  const calls = [];
  const params = {};
  const warnings = [];
  const errors = [];
  const infos = [];
  const pr = { number, head: { ref: branch, sha: HEAD, repo: headRepo }, body, labels, commits: commitCount };
  const context = {
    repo: { owner: 'example', repo: 'example' },
    eventName,
    payload: { ...payloadExtras, action, pull_request: pr },
    runId: 1,
    workflow: 'PR Guards',
  };
  const github = {
    rest: {
      repos: {
        createCommitStatus: createCommitStatus
          ?? (async (status) => { statuses.push(status); }),
      },
      pulls: {
        get: async () => ({ data: pr }),
        listReviews: 'reviews',
        listReviewComments: 'reviewComments',
        listCommits: 'commits',
        list: 'openPulls',
      },
      issues: { listComments: 'issueComments' },
      actions: { listWorkflowRunsForRepo: 'runs' },
    },
    paginate: async (endpoint, args) => {
      calls.push(endpoint);
      params[endpoint] = args;
      if (endpoint === failingEndpoint) throw new Error('API down');
      if (endpoint === 'reviews') return reviews;
      if (endpoint === 'issueComments' || endpoint === 'reviewComments') return comments;
      if (endpoint === 'commits') return commits;
      if (endpoint === 'openPulls') {
        return calls.filter((call) => call === 'openPulls').length === 1 ? openPulls : openPullsLater;
      }
      assert.equal(endpoint, 'runs', 'Unexpected GitHub endpoint');
      return [];
    },
  };
  const core = {
    info: (message) => infos.push(message),
    warning: (message) => warnings.push(message),
    error: (message) => errors.push(message),
    setFailed: (message) => failures.push(message),
  };
  await runGate(github, context, core);
  if (!allowErrors) assert.deepEqual(errors, [], 'The script must reach a gate verdict, not throw');
  if (!allowWarnings) assert.deepEqual(warnings, [], 'All expected GitHub calls must be mocked');
  assert.equal(statuses.length, expectStatuses);
  if (expectStatuses >= 1) {
    assert.equal(statuses[0].sha, HEAD);
    assert.equal(statuses[0].context, 'Engine Review Pass');
  }
  return { status: statuses[0], statuses, failures, calls, params, warnings, errors, infos };
}

// Every run lists open pull requests first (the shared head SHA check); tests
// about which reviews, comments or commits a run reads leave that call out.
const withoutListing = (calls) => calls.filter((call) => call !== 'openPulls');

function expectVerdict(result, failure = null) {
  assert.equal(result.status.state, failure ? 'failure' : 'success');
  assert.deepEqual(result.failures, failure ? [failure] : []);
}

const reviewerEngines = [
  'claude', 'codex', 'cursor', 'gemini', 'grok', 'muse', 'kimi', 'pi',
  'qwen', 'hermes', 'antigravity', 'visual-designer', 'product-designer', 'oz',
];
const branchPrefixes = [...reviewerEngines, 'ci', 'dependabot'];

for (const engine of branchPrefixes) {
  test(`${engine}/ accepts a current-head PASS from another allowed engine`, async () => {
    const reviewer = engine === 'qwen' ? 'codex' : 'qwen';
    expectVerdict(await evaluate({ branch: `${engine}/fix`, reviews: [review(reviewer)] }));
  });
}

for (const engine of reviewerEngines) {
  test(`${engine}/ rejects its own engine's PASS`, async () => {
    expectVerdict(await evaluate({ branch: `${engine}/fix`, reviews: [review(engine)] }), NO_PASS);
  });
}

for (const association of ['OWNER', 'MEMBER', 'COLLABORATOR']) {
  test(`cursor/ accepts a non-author PASS from ${association}`, async () => {
    expectVerdict(await evaluate({ reviews: [review('kimi', { author_association: association })] }));
  });
}

test('branch and reviewer engines are case-insensitive', async () => {
  expectVerdict(await evaluate({ branch: 'CuRsOr/fix', reviews: [review('CoDeX')] }));
  expectVerdict(await evaluate({ branch: 'CuRsOr/fix', reviews: [review('CURSOR')] }), NO_PASS);
});

test('cursor is also an allowed non-author reviewer', async () => {
  expectVerdict(await evaluate({ branch: 'codex/fix', reviews: [review('cursor')] }));
});

const MISSING_AUTHOR_DECLARATION = 'Invalid author engine. For a branch without an engine prefix such as fix/, declare Author-Engine: <engine> as a commit trailer, a standalone PR body line, or an author-engine:<engine> label.';

for (const branch of ['cursor', '/cursor', '']) {
  test(`invalid author branch ${JSON.stringify(branch)} fails before reading reviews`, async () => {
    const result = await evaluate({ branch, reviews: [review()] });
    expectVerdict(result, INVALID_AUTHOR);
    assert.deepEqual(withoutListing(result.calls), []);
  });
}

test('unknown/fix without an Author-Engine declaration fails before reading reviews', async () => {
  const result = await evaluate({ branch: 'unknown/fix', reviews: [review()] });
  expectVerdict(result, MISSING_AUTHOR_DECLARATION);
  assert.deepEqual(withoutListing(result.calls), ['commits']);
  assert.ok(!result.calls.includes('reviews'));
});

for (const sha of ['0'.repeat(40), HEAD.slice(0, 39), `${HEAD}0`, `g${HEAD.slice(1)}`]) {
  test(`cursor/ rejects stale or malformed SHA ${sha}`, async () => {
    expectVerdict(await evaluate({ reviews: [review('qwen', { body: `REVIEW: PASS qwen ${sha}` })] }), NO_PASS);
  });
}

for (const association of ['CONTRIBUTOR', 'NONE', '']) {
  test(`cursor/ rejects a PASS from untrusted association ${JSON.stringify(association)}`, async () => {
    expectVerdict(await evaluate({ reviews: [review('qwen', { author_association: association })] }), NO_PASS);
  });
}

test('unknown reviewer engine cannot supply a PASS', async () => {
  expectVerdict(await evaluate({ reviews: [review('unknown')] }), NO_PASS);
});

test('removed deepseek engine cannot supply a PASS', async () => {
  expectVerdict(await evaluate({ reviews: [review('deepseek')] }), NO_PASS);
});

for (const name of ['ci', 'dependabot']) {
  test(`${name}/ treats a ${name} marker as an invalid reviewer engine`, async () => {
    expectVerdict(await evaluate({ branch: `${name}/fix`, reviews: [review(name)] }), NO_PASS);
  });

  test(`cursor/ does not accept a PASS from ${name}`, async () => {
    expectVerdict(await evaluate({ reviews: [review(name)] }), NO_PASS);
  });
}

test('ci and dependabot markers cannot block a valid non-author PASS', async () => {
  expectVerdict(await evaluate({
    reviews: [
      review('ci', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: BLOCKED ci ${HEAD}`,
      }),
      review('dependabot', {
        id: 2,
        submitted_at: '2026-11-18T12:30:00Z',
        body: `REVIEW: FAIL dependabot ${HEAD}`,
      }),
      review('qwen', {
        id: 3,
        submitted_at: '2026-11-18T13:00:00Z',
      }),
    ],
  }));
});

test('dismissed and unsubmitted reviews cannot supply a PASS', async () => {
  expectVerdict(await evaluate({ reviews: [review('qwen', { state: 'DISMISSED' })] }), NO_PASS);
  expectVerdict(await evaluate({ reviews: [review('qwen', { submitted_at: null })] }), NO_PASS);
});

test('PASS markers in comments are not read or counted', async () => {
  const result = await evaluate({ comments: [review()] });
  expectVerdict(result, NO_PASS);
  assert.deepEqual(withoutListing(result.calls), ['reviews']);
});

// Per-engine latest marker on the current head wins; earlier markers do not stick.
test('later marker on current head supersedes an earlier one from the same engine', async () => {
  expectVerdict(await evaluate({
    reviews: [
      review('qwen', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: BLOCKED qwen ${HEAD}`,
      }),
      review('qwen', {
        id: 2,
        submitted_at: '2026-11-18T13:00:00Z',
        body: `REVIEW: PASS qwen ${HEAD}`,
      }),
    ],
  }));
  expectVerdict(await evaluate({
    reviews: [
      review('qwen', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: PASS qwen ${HEAD}`,
      }),
      review('qwen', {
        id: 2,
        submitted_at: '2026-11-18T13:00:00Z',
        body: `REVIEW: BLOCKED qwen ${HEAD}`,
      }),
    ],
  }), blockedBy('qwen'));
  expectVerdict(await evaluate({
    reviews: [
      review('qwen', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: PASS qwen ${HEAD}`,
      }),
      review('qwen', {
        id: 2,
        submitted_at: '2026-11-18T13:00:00Z',
        body: `REVIEW: FAIL qwen ${HEAD}`,
      }),
    ],
  }), blockedBy('qwen'));
});

test('native CHANGES_REQUESTED blocks even when a valid PASS marker is present', async () => {
  expectVerdict(
    await evaluate({ reviews: [review('qwen', { state: 'CHANGES_REQUESTED' })] }),
    changesRequestedBy('trusted-reviewer'),
  );
});

test('a later APPROVED from the same user clears native CHANGES_REQUESTED', async () => {
  expectVerdict(await evaluate({
    reviews: [
      review('qwen', {
        id: 1,
        state: 'CHANGES_REQUESTED',
        submitted_at: '2026-11-18T12:00:00Z',
        body: '',
      }),
      review('qwen', {
        id: 2,
        state: 'APPROVED',
        submitted_at: '2026-11-18T13:00:00Z',
      }),
    ],
  }));
});

test('untrusted CHANGES_REQUESTED does not block a valid PASS', async () => {
  expectVerdict(await evaluate({
    reviews: [
      review('qwen', { id: 1 }),
      review('qwen', {
        id: 2,
        state: 'CHANGES_REQUESTED',
        author_association: 'CONTRIBUTOR',
        user: { login: 'outsider' },
        body: '',
      }),
    ],
  }));
});

test('a failed success status publication fails the job', async () => {
  const result = await evaluate({
    reviews: [review()],
    createCommitStatus: async () => {
      throw new Error('status API down');
    },
    allowWarnings: true,
    allowErrors: true,
    expectStatuses: 0,
  });
  assert.equal(result.status, undefined);
  assert.deepEqual(result.failures, ['status API down']);
  assert.ok(result.warnings.some((message) => message.includes('Failed to create commit status') && message.includes('status API down')));
  assert.deepEqual(result.errors, ['Unexpected error: status API down']);
});

// A fork pull request's token is read-only: a status write or a re-run returns 403.
const forbidden = async () => {
  throw new Error('Resource not accessible by integration');
};
const FORK = { full_name: 'contributor/example' };
const FORK_NO_RERUN = `Fork pull request: earlier runs on ${HEAD} are not re-run, because this run's token is read-only.`;

test('a fork PR passes on a valid PASS without writing a status or re-running', async () => {
  const result = await evaluate({
    headRepo: FORK,
    reviews: [review()],
    createCommitStatus: forbidden,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, []);
  assert.ok(result.infos.includes(FORK_NO_RERUN));
  assert.ok(!result.calls.includes('runs'), 'A fork run must not look for runs it cannot re-run');
});

test('a fork PR still fails without a PASS for its head', async () => {
  const result = await evaluate({ headRepo: FORK, createCommitStatus: forbidden, expectStatuses: 0 });
  assert.deepEqual(result.failures, [NO_PASS]);
});

test('a fork PR still fails on a BLOCKED marker', async () => {
  const result = await evaluate({
    headRepo: FORK,
    reviews: [review(), review('kimi', { id: 2, body: `REVIEW: BLOCKED kimi ${HEAD}` })],
    createCommitStatus: forbidden,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, [blockedBy('kimi')]);
});

test('a fork PR still ignores a stale-SHA PASS', async () => {
  const result = await evaluate({
    headRepo: FORK,
    reviews: [review('qwen', { body: `REVIEW: PASS qwen ${'0'.repeat(40)}` })],
    createCommitStatus: forbidden,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, [NO_PASS]);
});

test('a PR whose head repository is missing from the event is treated as a fork', async () => {
  const result = await evaluate({
    headRepo: null,
    reviews: [review()],
    createCommitStatus: forbidden,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, []);
  assert.ok(result.infos.includes(FORK_NO_RERUN));
});

test('fork detection ignores letter case in the repository name', async () => {
  expectVerdict(await evaluate({ headRepo: { full_name: 'Example/EXAMPLE' }, reviews: [review()] }));
});

const SHARED_HEAD = (numbers) => `Engine Review Pass failed: Pull requests ${numbers} have the same head SHA. `
  + 'A pull request cannot pass while another open pull request has its head SHA, unless both come from this repository. '
  + 'See "Pull requests from forks" in CONTRIBUTING.md.';
const SAME_REPO = { full_name: 'example/example' };
const openPull = (number, { sha = HEAD, repo = SAME_REPO, ...rest } = {}) => ({ number, head: { sha, repo }, ...rest });
const otherOpenPulls = (count) => Array.from({ length: count }, (_, i) => openPull(1000 + i, { sha: '1'.repeat(40) }));

test('a fork PR with a valid PASS fails while another open PR has its head SHA', async () => {
  const result = await evaluate({
    headRepo: FORK,
    reviews: [review()],
    openPulls: [
      openPull(12),
      openPull(1, { repo: FORK }),
      openPull(9, { sha: '1'.repeat(40) }),
      openPull(7, { repo: FORK, draft: true, base: { ref: 'dev' } }),
      openPull(12),
    ],
    createCommitStatus: forbidden,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, [SHARED_HEAD('#1, #7, #12')]);
  assert.ok(!result.infos.some((message) => message.startsWith('Engine Review Pass succeeded')));
});

test('a fork PR passes when no other open PR has its head SHA', async () => {
  const result = await evaluate({
    headRepo: FORK,
    reviews: [review()],
    openPulls: [openPull(1, { repo: FORK }), openPull(9, { sha: '1'.repeat(40), repo: FORK })],
    createCommitStatus: forbidden,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, []);
  // Drafts and pull requests into other base branches must stay in the listing.
  assert.deepEqual(result.params.openPulls, { owner: 'example', repo: 'example', state: 'open', per_page: 100 });
  assert.equal(result.calls.filter((call) => call === 'openPulls').length, 1);
});

test('a same-repo PR fails while an open PR from a fork has its head SHA', async () => {
  for (const repo of [FORK, null]) {
    const result = await evaluate({ reviews: [review()], openPulls: [openPull(1), openPull(7, { repo })] });
    expectVerdict(result, SHARED_HEAD('#1, #7'));
    assert.equal(result.status.description, 'Pull requests #1, #7 have the same head SHA');
  }
});

test('the shared head SHA check runs first, so any run names the pull requests', async () => {
  for (const branch of ['cursor', 'unknown/fix']) {
    const result = await evaluate({
      branch,
      headRepo: FORK,
      openPulls: [openPull(1, { repo: FORK }), openPull(7, { repo: FORK })],
      createCommitStatus: forbidden,
      expectStatuses: 0,
    });
    assert.deepEqual(result.calls, ['openPulls']);
    assert.deepEqual(result.failures, [SHARED_HEAD('#1, #7')]);
  }
});

test('the shared head SHA message names this pull request first', async () => {
  const result = await evaluate({
    number: 20,
    headRepo: FORK,
    reviews: [review()],
    openPulls: [openPull(20, { repo: FORK }), openPull(3, { repo: FORK })],
    createCommitStatus: forbidden,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, [SHARED_HEAD('#20, #3')]);
});

test('a same-repo PR still passes when only same-repo PRs share its head SHA', async () => {
  const result = await evaluate({
    reviews: [review()],
    openPulls: [openPull(1), openPull(7), openPull(8, { repo: { full_name: 'Example/Example' } })],
  });
  expectVerdict(result);
  assert.equal(result.params.openPulls?.state, 'open');
});

test('with 100 or more open PRs the listing is read twice and must match', async () => {
  const pulls = [...otherOpenPulls(100), openPull(7, { repo: FORK })];
  const result = await evaluate({ headRepo: FORK, reviews: [review()], openPulls: pulls, createCommitStatus: forbidden, expectStatuses: 0 });
  assert.deepEqual(result.failures, [SHARED_HEAD('#1, #7')]);
  assert.equal(result.calls.filter((call) => call === 'openPulls').length, 2);
});

test('a fork PR fails when the open PRs change between two listings', async () => {
  const pulls = otherOpenPulls(100);
  const result = await evaluate({
    headRepo: FORK,
    reviews: [review()],
    openPulls: pulls,
    openPullsLater: [...pulls.slice(1), openPull(7, { repo: FORK })],
    createCommitStatus: forbidden,
    allowErrors: true,
    expectStatuses: 0,
  });
  assert.deepEqual(result.failures, ['Open pull requests changed while they were listed. Re-run this job.']);
});

// The script must reach a verdict for every event and action the workflow
// listens to; an early return would leave a passing job with no verdict.
const LISTENED = ['pull_request', 'pull_request_review'].flatMap((eventName) => {
  const section = workflow.split(new RegExp(`^  ${eventName}:\\s*$`, 'm'))[1]?.split(/^  \S/m)[0];
  const types = section?.match(/^    types: \[([^\]]+)\]/m)?.[1].split(',').map((type) => type.trim());
  assert.ok(types?.length, `${eventName} must list its types`);
  return types.map((action) => [eventName, action]);
});
assert.equal(LISTENED.length, 9);
// Realistic event payloads, so an early return keyed on a review state, a label,
// a title or body edit, or a push also fails this test. Fields left out of these
// payloads are not covered.
const reviewPayload = (state) => ({ review: { state, user: { login: 'someone' }, body: '', author_association: 'NONE' } });
const PAYLOADS = {
  'pull_request synchronize': [{ before: '0'.repeat(40), after: HEAD }],
  'pull_request edited': [{ changes: { title: { from: 'old title' } } }, { changes: { body: { from: 'old body' } } }],
  'pull_request labeled': [{ label: { name: 'docs' } }],
  'pull_request unlabeled': [{ label: { name: 'docs' } }],
  'pull_request_review submitted': ['approved', 'commented', 'changes_requested'].map(reviewPayload),
  'pull_request_review edited': ['approved', 'commented'].map((state) => ({ ...reviewPayload(state), changes: { body: { from: '' } } })),
  'pull_request_review dismissed': [reviewPayload('dismissed')],
};
for (const [eventName, action] of LISTENED) {
  (PAYLOADS[`${eventName} ${action}`] ?? [{}]).forEach((payloadExtras, index) => {
    test(`${eventName} ${action} (payload ${index + 1}) reaches a verdict on a fork PR`, async () => {
      const common = { eventName, action, payloadExtras, headRepo: FORK, createCommitStatus: forbidden, expectStatuses: 0 };
      const passing = await evaluate({ ...common, reviews: [review()] });
      assert.ok(passing.infos.some((message) => message.startsWith('Engine Review Pass succeeded')));
      const failing = await evaluate(common);
      assert.deepEqual(failing.failures, [NO_PASS]);
      // A PASS review starts a pull_request_review run, so the shared head SHA
      // check must hold on every event, not only on opened.
      const shared = await evaluate({ ...common, reviews: [review()], openPulls: [openPull(1, { repo: FORK }), openPull(7, { repo: FORK })] });
      assert.deepEqual(shared.failures, [SHARED_HEAD('#1, #7')]);
    });
  });
}

for (const endpoint of ['reviews', 'openPulls']) {
  test(`a fork PR fails when reading ${endpoint} fails`, async () => {
    const result = await evaluate({
      headRepo: FORK,
      reviews: [review()],
      failingEndpoint: endpoint,
      createCommitStatus: forbidden,
      allowErrors: true,
      expectStatuses: 0,
    });
    assert.deepEqual(result.failures, ['API down']);
    assert.deepEqual(result.errors, ['Unexpected error: API down']);
  });
}

// GitHub counts only the newest run of a workflow on a commit toward a required
// check, and a job skipped by its if: reports success. A fork PR has no commit
// status to keep the check failing, so an event that skips the job, a skipped
// step, or a step allowed to fail would pass it without a review.
test('every event and action the workflow listens to runs the job', () => {
  // Keys may be quoted and may have a space before the colon.
  const key = (name) => `["']?${name}["']?\\s*:`;
  const on = workflow.split(new RegExp(`^${key('on')}\\s*$`, 'm'))[1]?.split(/^[^\s#]/m)[0];
  const events = [...(on ?? '').matchAll(/^  ["']?([A-Za-z_]+)["']?\s*:/gm)].map((m) => m[1]);
  assert.deepEqual(events, ['pull_request', 'pull_request_review']);
  const jobs = workflow.split(new RegExp(`^${key('jobs')}\\s*$`, 'm'))[1] ?? '';
  const jobNames = [...jobs.matchAll(/^  ["']?([\w-]+)["']?\s*:/gm)].map((m) => m[1]);
  assert.deepEqual(jobNames, ['engine-review-pass'], 'Another job could depend on or shadow this one');
  const jobIf = job.match(/^    if: (.*)$/m)?.[1];
  assert.equal(jobIf, events.map((event) => `github.event_name == '${event}'`).join(' || '));
  assert.equal(job.match(new RegExp(`^[\\s-]*${key('if')}`, 'gm'))?.length, 1, 'Only the job-level if: may appear in the job');
  assert.doesNotMatch(job, new RegExp(`^[\\s-]*${key('needs')}`, 'm'));
  assert.doesNotMatch(job, /continue-on-error/);
});

test('concurrency group includes the pull request head SHA', () => {
  assert.match(
    workflow,
    /group: \$\{\{ github\.workflow \}\}-engine-review-pass-\$\{\{ github\.event\.pull_request\.number \}\}-\$\{\{ github\.event\.pull_request\.head\.sha \}\}/,
  );
});

function commitWithTrailer(engine, { merge = false, extra = '' } = {}) {
  const message = extra || (engine
    ? `fix a bug\n\nAuthor-Engine: ${engine}\n`
    : 'fix a bug\n');
  return {
    parents: merge ? [{ sha: '1' }, { sha: '2' }] : [{ sha: '1' }],
    commit: { message },
  };
}

test('fix/ accepts a non-author PASS when a commit trailer declares the author engine', async () => {
  const result = await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude')],
    reviews: [review('grok')],
  });
  expectVerdict(result);
  assert.deepEqual(result.calls.filter((c) => c === 'reviews' || c === 'commits').sort(), ['commits', 'reviews']);
});

for (const source of ['trailer', 'body', 'label']) {
  const declaration = source === 'trailer'
    ? { commits: [commitWithTrailer('oz')] }
    : source === 'body'
      ? { body: 'Author-Engine: oz\n' }
      : { labels: [{ name: 'author-engine:oz' }] };

  test(`docs/ accepts truthful Oz ${source} metadata with independent review`, async () => {
    expectVerdict(await evaluate({
      branch: 'docs/pilot-operations-handbook',
      ...declaration,
      reviews: [review('claude')],
    }));
  });

  test(`docs/ rejects Oz self-PASS with ${source} metadata`, async () => {
    expectVerdict(await evaluate({
      branch: 'docs/pilot-operations-handbook',
      ...declaration,
      reviews: [review('oz')],
    }), NO_PASS);
  });
}

test('Oz can review a non-Oz author but cannot approve another Oz run', async () => {
  expectVerdict(await evaluate({ branch: 'claude/fix', reviews: [review('oz')] }));
  expectVerdict(await evaluate({ branch: 'oz/fix', reviews: [review('oz')] }), NO_PASS);
});

for (const sha of ['0'.repeat(40), HEAD.slice(0, 39), `${HEAD}0`, `g${HEAD.slice(1)}`]) {
  test(`oz/ rejects stale or malformed independent PASS SHA ${sha}`, async () => {
    expectVerdict(await evaluate({
      branch: 'oz/engine-review-identity',
      reviews: [review('claude', { body: `REVIEW: PASS claude ${sha}` })],
    }), NO_PASS);
  });
}

for (const association of ['CONTRIBUTOR', 'NONE', '']) {
  test(`oz/ rejects independent PASS from untrusted ${JSON.stringify(association)}`, async () => {
    expectVerdict(await evaluate({
      branch: 'oz/engine-review-identity',
      reviews: [review('claude', { author_association: association })],
    }), NO_PASS);
  });
}

test('Oz metadata must agree across trailer, body, and label', async () => {
  expectVerdict(await evaluate({
    branch: 'docs/pilot-operations-handbook',
    commits: [commitWithTrailer('oz')],
    body: 'Author-Engine: oz\n',
    labels: [{ name: 'author-engine:oz' }],
    reviews: [review('claude')],
  }));
  expectVerdict(await evaluate({
    branch: 'docs/pilot-operations-handbook',
    commits: [commitWithTrailer('oz')],
    body: 'Author-Engine: claude\n',
    reviews: [review('codex')],
  }), 'Author-Engine sources disagree (commit trailer=oz; PR body=claude). They must name the same engine set.');
});

test('Oz author remains blocked by independent FAIL or native changes requested', async () => {
  expectVerdict(await evaluate({
    branch: 'oz/engine-review-identity',
    reviews: [
      review('claude', { body: `REVIEW: FAIL claude ${HEAD}` }),
      review('codex', { id: 2 }),
    ],
  }), blockedBy('claude'));
  expectVerdict(await evaluate({
    branch: 'oz/engine-review-identity',
    reviews: [review('claude', { state: 'CHANGES_REQUESTED' })],
  }), changesRequestedBy('trusted-reviewer'));
});

test('Oz non-author review still must be a submitted review, not a comment', async () => {
  const result = await evaluate({
    branch: 'oz/engine-review-identity',
    comments: [review('claude')],
  });
  expectVerdict(result, NO_PASS);
  assert.deepEqual(withoutListing(result.calls), ['reviews']);
});

test('fix/ fails closed when the PR commit list is truncated', async () => {
  const result = await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude')],
    commitCount: 251,
    reviews: [review('grok')],
  });
  assert.equal(result.status.state, 'failure');
  assert.equal(result.failures.length, 1);
  assert.match(result.failures[0], /truncated.*retrieved 1 commits.*has 251.*250/);
  assert.equal(result.calls.includes('reviews'), false);
});

test('fix/ ignores a PASS from the trailer-declared author engine', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude')],
    reviews: [review('claude')],
  }), NO_PASS);
});

for (const prefix of ['feat', 'chore', 'docs', 'test', 'agent', 'metacode']) {
  test(`${prefix}/ accepts a non-author PASS with an Author-Engine trailer`, async () => {
    expectVerdict(await evaluate({
      branch: `${prefix}/topic`,
      commits: [commitWithTrailer('claude')],
      reviews: [review('grok')],
    }));
  });
}

test('fix/ accepts a non-author PASS from a standalone PR body Author-Engine line', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    body: 'Summary of the change.\n\nAuthor-Engine: claude\n',
    reviews: [review('grok')],
  }));
});

test('fix/ accepts a non-author PASS from an author-engine label', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    labels: [{ name: 'author-engine:claude' }],
    reviews: [review('grok')],
  }));
});

test('fix/ body and label declarations are case-insensitive', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    body: 'Author-Engine: ClAuDe\n',
    reviews: [review('GROK')],
  }));
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    labels: [{ name: 'Author-Engine:Claude' }],
    reviews: [review('grok')],
  }));
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    body: 'Author-Engine: ClAuDe\n',
    reviews: [review('CLAUDE')],
  }), NO_PASS);
});

test('fix/ ignores an Author-Engine mention that is not alone on its own line', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    body: 'Please set Author-Engine: claude in a later commit.\n',
    reviews: [review('grok')],
  }), MISSING_AUTHOR_DECLARATION);
});

test('fix/ ignores Author-Engine trailers on merge commits', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude', { merge: true })],
    reviews: [review('grok')],
  }), MISSING_AUTHOR_DECLARATION);
});

test('fix/ fails when trailer and body declare different engines', async () => {
  const msg = 'Author-Engine sources disagree (commit trailer=claude; PR body=grok). They must name the same engine set.';
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude')],
    body: 'Author-Engine: grok\n',
    reviews: [review('cursor')],
  }), msg);
});

test('fix/ fails when body and label declare different engines', async () => {
  const msg = 'Author-Engine sources disagree (PR body=claude; label=grok). They must name the same engine set.';
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    body: 'Author-Engine: claude\n',
    labels: [{ name: 'author-engine:grok' }],
    reviews: [review('cursor')],
  }), msg);
});

test('fix/ accepts agreeing trailer, body, and label declarations', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude')],
    body: 'Author-Engine: claude\n',
    labels: [{ name: 'author-engine:claude' }],
    reviews: [review('grok')],
  }));
});

test('fix/ with two different trailer engines ignores a PASS from either author', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude'), commitWithTrailer('cursor')],
    reviews: [review('claude')],
  }), NO_PASS);
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude'), commitWithTrailer('cursor')],
    reviews: [review('cursor')],
  }), NO_PASS);
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('claude'), commitWithTrailer('cursor')],
    reviews: [review('grok')],
  }));
});

test('fix/ rejects a declaration that is not an allowed reviewer engine', async () => {
  expectVerdict(await evaluate({
    branch: 'fix/uniform-404',
    commits: [commitWithTrailer('dependabot')],
    reviews: [review('grok')],
  }), "Invalid author engine 'dependabot' in the commit trailer declaration. Use an allowed reviewer engine such as claude or grok.");
});

test('an engine-prefixed branch still uses the prefix, not a conflicting body declaration', async () => {
  expectVerdict(await evaluate({
    branch: 'claude/sdk-billable-factory-none',
    body: 'Author-Engine: grok\n',
    reviews: [review('claude')],
  }), NO_PASS);
  expectVerdict(await evaluate({
    branch: 'claude/sdk-billable-factory-none',
    body: 'Author-Engine: grok\n',
    reviews: [review('cursor')],
  }));
});

test('ci/ and dependabot/ still do not require an Author-Engine declaration', async () => {
  expectVerdict(await evaluate({
    branch: 'ci/site-tests',
    reviews: [review('grok')],
  }));
  expectVerdict(await evaluate({
    branch: 'dependabot/github_actions/actions-1e6697da21',
    reviews: [review('claude')],
  }));
});

test('amw/ accepts a non-author PASS when a commit trailer declares the author engine', async () => {
  const result = await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    commits: [commitWithTrailer('claude')],
    reviews: [review('grok')],
  });
  expectVerdict(result);
  assert.deepEqual(result.calls.filter((c) => c === 'reviews' || c === 'commits').sort(), ['commits', 'reviews']);
});

test('amw/ accepts a non-author PASS from a standalone PR body Author-Engine line', async () => {
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    body: 'Summary of the change.\n\nAuthor-Engine: claude\n',
    reviews: [review('grok')],
  }));
});

test('amw/ accepts a non-author PASS from an author-engine label', async () => {
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    labels: [{ name: 'author-engine:claude' }],
    reviews: [review('grok')],
  }));
});

test('amw/ ignores a PASS from the trailer-declared author engine', async () => {
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    commits: [commitWithTrailer('claude')],
    reviews: [review('claude')],
  }), NO_PASS);
});

test('amw/ without an Author-Engine declaration fails before reading reviews', async () => {
  const result = await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    reviews: [review('grok')],
  });
  expectVerdict(result, MISSING_AUTHOR_DECLARATION);
  assert.deepEqual(withoutListing(result.calls), ['commits']);
  assert.ok(!result.calls.includes('reviews'));
});

test('amw/ fails when trailer and body declare different engines', async () => {
  const msg = 'Author-Engine sources disagree (commit trailer=claude; PR body=grok). They must name the same engine set.';
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    commits: [commitWithTrailer('claude')],
    body: 'Author-Engine: grok\n',
    reviews: [review('cursor')],
  }), msg);
});

test('amw/ fails when body and label declare different engines', async () => {
  const msg = 'Author-Engine sources disagree (PR body=claude; label=grok). They must name the same engine set.';
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    body: 'Author-Engine: claude\n',
    labels: [{ name: 'author-engine:grok' }],
    reviews: [review('cursor')],
  }), msg);
});

test('amw/ rejects a declaration that is not an allowed reviewer engine', async () => {
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    commits: [commitWithTrailer('dependabot')],
    reviews: [review('grok')],
  }), "Invalid author engine 'dependabot' in the commit trailer declaration. Use an allowed reviewer engine such as claude or grok.");
});

test('amw/ rejects a stale PASS SHA even when the Author-Engine declaration is valid', async () => {
  const stale = '0'.repeat(40);
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    commits: [commitWithTrailer('claude')],
    reviews: [review('grok', { body: `REVIEW: PASS grok ${stale}` })],
  }), NO_PASS);
});

test('amw/ rejects a PASS from an untrusted association', async () => {
  expectVerdict(await evaluate({
    branch: 'amw/ledger-upstream-status-lookup',
    commits: [commitWithTrailer('claude')],
    reviews: [review('grok', { author_association: 'NONE' })],
  }), NO_PASS);
});

test('pull_request edited, labeled, and unlabeled re-run the gate', () => {

  const types = workflow.match(/on:\s*\n  pull_request:\s*\n(?:\s*#[^\n]*\n)*\s*types:\s*\[([^\]]+)\]/);
  assert.ok(types, 'pull_request types must be present');
  const parsed = types[1].split(',').map((item) => item.trim());
  for (const required of ['edited', 'labeled', 'unlabeled']) {
    assert.ok(parsed.includes(required), `pull_request types must include ${required}`);
  }
});
