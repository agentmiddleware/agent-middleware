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
  baseSha = 'e'.repeat(40),
  compareCommits,
  createCommitStatus,
  allowWarnings = false,
  allowErrors = false,
  expectStatuses = 1,
} = {}) {
  const statuses = [];
  const failures = [];
  const calls = [];
  const warnings = [];
  const errors = [];
  const pr = { number: 1, head: { ref: branch, sha: HEAD }, base: { ref: 'main', sha: baseSha }, body, labels, commits: commitCount };
  const context = {
    repo: { owner: 'example', repo: 'example' },
    payload: { pull_request: pr },
    runId: 1,
    workflow: 'PR Guards',
  };
  const github = {
    rest: {
      repos: {
        createCommitStatus: createCommitStatus
          ?? (async (status) => { statuses.push(status); }),
        compareCommits,
      },
      pulls: {
        get: async () => ({ data: pr }),
        listReviews: 'reviews',
        listReviewComments: 'reviewComments',
        listCommits: 'commits',
      },
      issues: { listComments: 'issueComments' },
      actions: { listWorkflowRunsForRepo: 'runs' },
    },
    paginate: async (endpoint) => {
      calls.push(endpoint);
      if (endpoint === 'reviews') return reviews;
      if (endpoint === 'issueComments' || endpoint === 'reviewComments') return comments;
      if (endpoint === 'commits') return commits;
      assert.equal(endpoint, 'runs', 'Unexpected GitHub endpoint');
      return [];
    },
  };
  const core = {
    info: () => {},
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
  return { status: statuses[0], statuses, failures, calls, warnings, errors };
}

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
    assert.deepEqual(result.calls, []);
  });
}

test('unknown/fix without an Author-Engine declaration fails before reading reviews', async () => {
  const result = await evaluate({ branch: 'unknown/fix', reviews: [review()] });
  expectVerdict(result, MISSING_AUTHOR_DECLARATION);
  assert.deepEqual(result.calls, ['commits']);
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
  assert.deepEqual(result.calls, ['reviews']);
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
  assert.deepEqual(result.calls, ['reviews']);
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
  assert.deepEqual(result.calls, ['commits']);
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

// --- Diff-fingerprint marker survival (base-only updates) ---

const OLD_HEAD = '1'.repeat(40);
const BASE_TIP = 'b'.repeat(40);
const MERGE_BASE = 'a'.repeat(40);
const PR_FILES = [
  { filename: 'src/a.js', patch: '@@ -1 +1 @@\n-old\n+new' },
  { filename: 'src/b.js', patch: '@@ -1 +1 @@\n-x\n+y' },
];

// Fake compareCommits graph for a PR whose marker was recorded at OLD_HEAD.
// OLD_HEAD is an ancestor of HEAD exactly when oldStatus is 'ahead'.
function compareMock({ oldFiles = PR_FILES, headFiles = PR_FILES, oldStatus = 'ahead', failOn = null } = {}) {
  return async ({ base, head }) => {
    const key = `${base}...${head}`;
    if (key === failOn) {
      throw new Error('compare API down');
    }
    if (base === OLD_HEAD && head === HEAD) return { data: { status: oldStatus, files: [] } };
    if (base === BASE_TIP && (head === OLD_HEAD || head === HEAD)) {
      return { data: { status: 'diverged', merge_base_commit: { sha: MERGE_BASE }, files: [] } };
    }
    if (base === MERGE_BASE && head === OLD_HEAD) return { data: { status: 'ahead', files: oldFiles } };
    if (base === MERGE_BASE && head === HEAD) return { data: { status: 'ahead', files: headFiles } };
    throw new Error(`unexpected compare ${key}`);
  };
}

const survival = (overrides = {}) => ({
  baseSha: BASE_TIP,
  compareCommits: compareMock(),
  ...overrides,
});

test('a PASS survives a base-only merge commit when the PR diff is unchanged', async () => {
  expectVerdict(await evaluate(survival({
    reviews: [review('deepseek', { body: `REVIEW: PASS deepseek ${OLD_HEAD}` })],
  })));
});

test('a BLOCKED marker also survives a base-only update', async () => {
  expectVerdict(await evaluate(survival({
    reviews: [review('deepseek', { body: `REVIEW: BLOCKED deepseek ${OLD_HEAD}` })],
  })), blockedBy('deepseek'));
});

test('a later current-head PASS supersedes a surviving earlier BLOCKED from the same engine', async () => {
  expectVerdict(await evaluate(survival({
    reviews: [
      review('deepseek', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: BLOCKED deepseek ${OLD_HEAD}`,
      }),
      review('deepseek', {
        id: 2,
        submitted_at: '2026-11-18T13:00:00Z',
      }),
    ],
  })));
});

test('a PASS does not survive an added commit that changes the PR diff', async () => {
  expectVerdict(await evaluate(survival({
    compareCommits: compareMock({
      headFiles: [...PR_FILES, { filename: 'src/c.js', patch: '@@ -0,0 +1 @@\n+z' }],
    }),
    reviews: [review('deepseek', { body: `REVIEW: PASS deepseek ${OLD_HEAD}` })],
  })), NO_PASS);
});

// GitHub omits `patch` for binary files and very large diffs. The fingerprint
// must still change when the blob SHA changes, or an old PASS would stick.
test('a PASS does not survive a no-patch file whose content SHA changed', async () => {
  expectVerdict(await evaluate(survival({
    compareCommits: compareMock({
      oldFiles: [
        ...PR_FILES,
        {
          filename: 'assets/logo.png',
          status: 'modified',
          sha: 'c'.repeat(40),
        },
      ],
      headFiles: [
        ...PR_FILES,
        {
          filename: 'assets/logo.png',
          status: 'modified',
          sha: 'd'.repeat(40),
        },
      ],
    }),
    reviews: [review('deepseek', { body: `REVIEW: PASS deepseek ${OLD_HEAD}` })],
  })), NO_PASS);
});

test('a PASS does not survive an amended commit (marker SHA is not an ancestor)', async () => {
  expectVerdict(await evaluate(survival({
    compareCommits: compareMock({ oldStatus: 'diverged' }),
    reviews: [review('deepseek', { body: `REVIEW: PASS deepseek ${OLD_HEAD}` })],
  })), NO_PASS);
});

test('a PASS does not survive a diff-changing rebase (marker SHA is not an ancestor)', async () => {
  expectVerdict(await evaluate(survival({
    compareCommits: compareMock({ oldStatus: 'behind' }),
    reviews: [review('deepseek', { body: `REVIEW: PASS deepseek ${OLD_HEAD}` })],
  })), NO_PASS);
});

test('a PASS at an earlier SHA still cannot come from the author engine', async () => {
  expectVerdict(await evaluate(survival({
    reviews: [review('cursor', { body: `REVIEW: PASS cursor ${OLD_HEAD}` })],
  })), NO_PASS);
});

test('marker survival fails closed when the compare API errors', async () => {
  expectVerdict(await evaluate(survival({
    compareCommits: compareMock({ failOn: `${OLD_HEAD}...${HEAD}` }),
    reviews: [review('deepseek', { body: `REVIEW: PASS deepseek ${OLD_HEAD}` })],
  })), NO_PASS);
});
