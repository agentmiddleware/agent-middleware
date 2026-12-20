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

function review(engine = 'deepseek', overrides = {}) {
  return {
    id: 1,
    node_id: `review-${overrides.id ?? 1}`,
    state: 'APPROVED',
    commit_id: HEAD,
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
  commits = [commitWithTrailer()],
  commitCount = commits.length,
  currentHead = HEAD,
  currentBranch = branch,
  body = '',
  currentBody = body,
  labels = [],
  createCommitStatus,
  reviewEdit = async () => ({ lastEditedAt: null }),
  allowWarnings = false,
  allowErrors = false,
  expectStatuses = 1,
} = {}) {
  const statuses = [];
  const failures = [];
  const calls = [];
  const warnings = [];
  const errors = [];
  const pr = { number: 1, head: { ref: branch, sha: HEAD }, body, labels, commits: commitCount };
  const context = {
    repo: { owner: 'example', repo: 'example' },
    payload: { pull_request: pr },
    runId: 1,
    workflow: 'PR Guards',
  };
  const github = {
    graphql: async (query, { id }) => {
      calls.push(`edit:${id}`);
      assert.match(query, /node\(id: \$id\).*on PullRequestReview.*lastEditedAt/s);
      return { node: await reviewEdit(id) };
    },
    rest: {
      repos: {
        createCommitStatus: createCommitStatus
          ?? (async (status) => { statuses.push(status); }),
      },
      pulls: {
        get: async () => ({ data: { ...pr, body: currentBody, head: { ref: currentBranch, sha: currentHead } } }),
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
  'deepseek', 'hermes', 'antigravity', 'visual-designer', 'product-designer', 'oz',
];
const branchPrefixes = [...reviewerEngines, 'ci', 'dependabot'];

for (const engine of branchPrefixes) {
  test(`${engine}/ accepts a current-head PASS from another allowed engine`, async () => {
    const reviewer = engine === 'deepseek' ? 'codex' : 'deepseek';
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

test('a trailer on a slashless branch cannot replace a missing branch prefix', async () => {
  const result = await evaluate({
    branch: 'topic',
    commits: [commitWithTrailer('codex')],
    reviews: [review('grok')],
  });
  expectVerdict(result, INVALID_AUTHOR);
  assert.deepEqual(result.calls, []);
});

test('a single-author follow-up can supply missing trailers in the current PR body', async () => {
  const commits = [commitWithTrailer('codex'), commitWithTrailer(null)];
  for (const branch of ['fix/topic', 'codex/topic']) {
    const opts = { branch, commits, reviews: [review('grok')] };
    const incomplete = await evaluate(opts);
    assert.match(incomplete.failures[0], /Declare all contributing engines/);
    assert.ok(!incomplete.calls.includes('reviews'));
    const updated = { ...opts, currentBody: 'Author-Engine: codex' };
    expectVerdict(await evaluate(updated));
    expectVerdict(await evaluate({ ...updated, reviews: [review('codex')] }), NO_PASS);
  }
});

test('a later trailer alone cannot repair a missing trailer on the first commit', async () => {
  const commits = [commitWithTrailer(null), commitWithTrailer('codex')];
  for (const branch of ['fix/topic', 'codex/topic']) {
    const opts = { branch, commits, reviews: [review('grok')] };
    const incomplete = await evaluate(opts);
    assert.match(incomplete.failures[0], /Declare all contributing engines/);
    assert.ok(!incomplete.calls.includes('reviews'));
    expectVerdict(await evaluate({ ...opts, currentBody: 'Author-Engine: codex' }));
    expectVerdict(await evaluate({ ...opts, labels: [{ name: 'author-engine:codex' }] }));
  }
});

test('unknown/fix without an Author-Engine declaration fails before reading reviews', async () => {
  const result = await evaluate({ branch: 'unknown/fix', reviews: [review()] });
  expectVerdict(result, MISSING_AUTHOR_DECLARATION);
  assert.deepEqual(result.calls, ['commits']);
  assert.ok(!result.calls.includes('reviews'));
});

for (const sha of ['0'.repeat(40), HEAD.slice(0, 39), `${HEAD}0`, `g${HEAD.slice(1)}`]) {
  test(`cursor/ rejects stale or malformed SHA ${sha}`, async () => {
    expectVerdict(await evaluate({ reviews: [review('deepseek', { body: `REVIEW: PASS deepseek ${sha}` })] }), NO_PASS);
  });
}

for (const association of ['CONTRIBUTOR', 'NONE', '']) {
  test(`cursor/ rejects a PASS from untrusted association ${JSON.stringify(association)}`, async () => {
    expectVerdict(await evaluate({ reviews: [review('deepseek', { author_association: association })] }), NO_PASS);
  });
}

test('unknown reviewer engine cannot supply a PASS', async () => {
  expectVerdict(await evaluate({ reviews: [review('unknown')] }), NO_PASS);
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
      review('deepseek', {
        id: 3,
        submitted_at: '2026-11-18T13:00:00Z',
      }),
    ],
  }));
});

test('dismissed and unsubmitted reviews cannot supply a PASS', async () => {
  expectVerdict(await evaluate({ reviews: [review('deepseek', { state: 'DISMISSED' })] }), NO_PASS);
  expectVerdict(await evaluate({ reviews: [review('deepseek', { submitted_at: null })] }), NO_PASS);
});

test('PASS markers in comments are not read or counted', async () => {
  const result = await evaluate({ comments: [review()] });
  expectVerdict(result, NO_PASS);
  assert.deepEqual(result.calls, ['commits', 'reviews']);
});

// Per-engine latest marker on the current head wins; earlier markers do not stick.
test('later marker on current head supersedes an earlier one from the same engine', async () => {
  expectVerdict(await evaluate({
    reviews: [
      review('deepseek', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: BLOCKED deepseek ${HEAD}`,
      }),
      review('deepseek', {
        id: 2,
        submitted_at: '2026-11-18T13:00:00Z',
        body: `REVIEW: PASS deepseek ${HEAD}`,
      }),
    ],
  }));
  expectVerdict(await evaluate({
    reviews: [
      review('deepseek', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: PASS deepseek ${HEAD}`,
      }),
      review('deepseek', {
        id: 2,
        submitted_at: '2026-11-18T13:00:00Z',
        body: `REVIEW: BLOCKED deepseek ${HEAD}`,
      }),
    ],
  }), blockedBy('deepseek'));
  expectVerdict(await evaluate({
    reviews: [
      review('deepseek', {
        id: 1,
        submitted_at: '2026-11-18T12:00:00Z',
        body: `REVIEW: PASS deepseek ${HEAD}`,
      }),
      review('deepseek', {
        id: 2,
        submitted_at: '2026-11-18T13:00:00Z',
        body: `REVIEW: FAIL deepseek ${HEAD}`,
      }),
    ],
  }), blockedBy('deepseek'));
});

test('native CHANGES_REQUESTED blocks even when a valid PASS marker is present', async () => {
  expectVerdict(
    await evaluate({ reviews: [review('deepseek', { state: 'CHANGES_REQUESTED' })] }),
    changesRequestedBy('trusted-reviewer'),
  );
});

test('a later APPROVED from the same user clears native CHANGES_REQUESTED', async () => {
  expectVerdict(await evaluate({
    reviews: [
      review('deepseek', {
        id: 1,
        state: 'CHANGES_REQUESTED',
        submitted_at: '2026-11-18T12:00:00Z',
        body: '',
      }),
      review('deepseek', {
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
      review('deepseek', { id: 1 }),
      review('deepseek', {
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
    sha: HEAD,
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
  assert.deepEqual(result.calls, ['commits', 'reviews']);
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

for (const [source, metadata] of Object.entries({
  trailer: { commits: [commitWithTrailer('CoDeX')] },
  body: { body: 'Author-Engine: codex\n' },
  label: { labels: [{ name: 'author-engine:codex' }] },
})) {
  test(`claude/ excludes both the prefix and the ${source} author`, async () => {
    const opts = { branch: 'claude/corrections', ...metadata };
    for (const author of ['CLAUDE', 'codex']) {
      expectVerdict(await evaluate({ ...opts, reviews: [review(author)] }), NO_PASS);
    }
    expectVerdict(await evaluate({ ...opts, reviews: [review('cursor')] }));
  });
}

test('multiple contributors require an independent review on the current head', async () => {
  const opts = {
    branch: 'claude/corrections',
    commits: [commitWithTrailer('codex'), commitWithTrailer('grok')],
    body: 'Author-Engine: grok\nAuthor-Engine: codex\nAuthor-Engine: claude\n',
  };
  const stale = review('cursor', { body: `REVIEW: PASS cursor ${'0'.repeat(40)}` });
  expectVerdict(await evaluate({
    ...opts, reviews: [review('claude'), review('codex'), review('grok'), stale],
  }), NO_PASS);
  expectVerdict(await evaluate({ ...opts, reviews: [review('cursor')] }));
  expectVerdict(await evaluate({
    ...opts, reviews: [review('cursor'), review('grok', { body: `REVIEW: BLOCKED grok ${HEAD}` })],
  }), blockedBy('grok'));
});

test('an undeclared follow-up needs a PR-wide author list even on an engine branch', async () => {
  const commits = [commitWithTrailer(null), commitWithTrailer(null)];
  const opts = { branch: 'claude/corrections', commits, reviews: [review('codex')] };
  for (const first of [null, 'codex']) {
    const result = await evaluate({ ...opts, commits: [commitWithTrailer(first), commits[1]] });
    assert.equal(result.status.state, 'failure');
    assert.match(result.failures[0], /Declare all contributing engines/);
    assert.ok(!result.calls.includes('reviews'));
  }
  const body = 'Author-Engine: claude\nAuthor-Engine: codex\n';
  expectVerdict(await evaluate({ ...opts, body }), NO_PASS);
  expectVerdict(await evaluate({ ...opts, body, reviews: [review('grok')] }));
  expectVerdict(await evaluate({
    ...opts, labels: [{ name: 'author-engine:codex' }], reviews: [review('grok')],
  }));
  expectVerdict(await evaluate({
    ...opts, commits: [commits[0], commitWithTrailer(null, { merge: true })],
  }));
});

test('the latest PR body can add a co-author after the original event', async () => {
  expectVerdict(await evaluate({
    branch: 'claude/topic', currentBody: 'Author-Engine: codex', reviews: [review('codex')],
  }), NO_PASS);
});

test('a review attached to another commit cannot approve by editing its marker', async () => {
  for (const commit_id of ['0'.repeat(40), null]) {
    expectVerdict(await evaluate({
      branch: 'claude/topic', reviews: [review('codex', { commit_id })],
    }), NO_PASS);
  }
});

test('editing a review rebound to the current commit cannot renew its PASS', async () => {
  const rebound = review('codex', { commit_id: HEAD });
  const reviewEdit = async (id) => id === rebound.node_id
    ? { lastEditedAt: '2026-11-18T13:00:00Z' }
    : { lastEditedAt: null };
  expectVerdict(await evaluate({ reviews: [rebound], reviewEdit }), NO_PASS);
  const fresh = review('codex', { id: 2, submitted_at: '2026-11-18T13:01:00Z' });
  expectVerdict(await evaluate({ reviews: [rebound, fresh], reviewEdit }));
});

test('an edited PASS cannot clear a blocking marker from the same engine', async () => {
  for (const verdict of ['BLOCKED', 'FAIL']) {
    const result = await evaluate({
      reviews: [
        review('codex', { body: `REVIEW: ${verdict} codex ${HEAD}` }),
        review('codex', { id: 2, submitted_at: '2026-11-18T12:01:00Z' }),
      ],
      reviewEdit: async () => ({ lastEditedAt: '2026-11-18T13:00:00Z' }),
    });
    expectVerdict(result, blockedBy('codex'));
    assert.deepEqual(result.calls, ['commits', 'reviews', 'edit:review-2']);
  }
});

test('PASS needs a review node and explicit edit metadata', async () => {
  expectVerdict(await evaluate({ reviews: [review('codex', { node_id: null })] }), NO_PASS);
  for (const node of [null, {}]) {
    expectVerdict(await evaluate({ reviews: [review()], reviewEdit: async () => node }), NO_PASS);
  }
});

test('an error looking up review edits fails the check', async () => {
  const result = await evaluate({
    reviews: [review()],
    reviewEdit: async () => { throw new Error('review metadata unavailable'); },
    allowErrors: true,
  });
  expectVerdict(result, 'review metadata unavailable');
});

test('a temporary metadata outage cannot admit a PASS or poison a later rerun', async () => {
  const reviews = [review('grok')];
  const unavailable = await evaluate({
    reviews,
    reviewEdit: async () => { throw new Error('HTTP 503'); },
    allowErrors: true,
  });
  expectVerdict(unavailable, 'HTTP 503');
  assert.equal(unavailable.statuses.length, 1);
  const fresh = await evaluate({ reviews });
  expectVerdict(fresh);
  assert.ok(fresh.calls.includes('edit:review-1'));
  const edited = await evaluate({
    reviews, reviewEdit: async () => ({ lastEditedAt: '2026-11-18T13:00:00Z' }),
  });
  expectVerdict(edited, NO_PASS);
});

test('a PR-wide author list must include every contributor from partial trailers', async () => {
  const opts = {
    branch: 'claude/topic',
    commits: [commitWithTrailer(null), commitWithTrailer('codex')],
    reviews: [review('grok')],
  };
  const partial = await evaluate({ ...opts, body: 'Author-Engine: cursor' });
  assert.equal(partial.status.state, 'failure');
  assert.match(partial.failures[0], /sources disagree/);
  const body = 'Author-Engine: codex\nAuthor-Engine: cursor';
  expectVerdict(await evaluate({ ...opts, body }));
  expectVerdict(await evaluate({ ...opts, body, reviews: [review('codex')] }), NO_PASS);
  expectVerdict(await evaluate({ ...opts, body, reviews: [review('cursor')] }), NO_PASS);
  const conventional = await evaluate({ ...opts, branch: 'fix/topic', body });
  assert.match(conventional.failures[0], /sources disagree/);
});

test('engine branch rejects conflicting metadata before reading reviews', async () => {
  const result = await evaluate({
    branch: 'claude/topic', commits: [commitWithTrailer('codex')],
    labels: [{ name: 'author-engine:cursor' }], reviews: [review('grok')],
  });
  assert.equal(result.status.state, 'failure');
  assert.match(result.failures[0], /sources disagree/);
  assert.ok(!result.calls.includes('reviews'));
});

test('engine branch rejects unknown engines and malformed declarations', async () => {
  for (const declaration of [
    { body: 'Author-Engine: unknown' },
    { body: 'Author-Engine: codex, grok' },
    { body: 'Author-Engine:' },
    { labels: [{ name: 'author-engine:codex,grok' }] },
    { commits: [commitWithTrailer('codex and grok')] },
  ]) {
    const result = await evaluate({ ...declaration, reviews: [review('grok')] });
    assert.equal(result.status.state, 'failure');
    assert.ok(!result.calls.includes('reviews'));
  }
});

for (const [scenario, metadata] of [
  ['a different live branch at the same SHA', { currentBranch: 'codex/fix' }],
  ['an empty commit list and zero count', { commits: [] }],
]) {
  test(`the gate rejects ${scenario} before reading reviews`, async () => {
    const result = await evaluate({ ...metadata, reviews: [review('codex')] });
    assert.equal(result.status.state, 'failure');
    assert.ok(!result.calls.includes('reviews'));
  });
}

test('a contributor after the first 100 commits remains an author after a merge', async () => {
  const commits = Array.from({ length: 101 }, (_, i) => ({
    ...commitWithTrailer(i === 100 ? 'codex' : 'claude'),
    sha: i.toString(16).padStart(40, '0'),
  }));
  commits.push(commitWithTrailer('grok', { merge: true }));
  const options = { branch: 'claude/topic', commits };
  expectVerdict(await evaluate({ ...options, reviews: [review('codex')] }), NO_PASS);
  expectVerdict(await evaluate({ ...options, reviews: [review('grok')] }));
});

test('a co-author cannot clear a blocking review with a self-approval', async () => {
  expectVerdict(await evaluate({
    commits: [commitWithTrailer('codex')],
    reviews: [
      review('codex', { body: `REVIEW: BLOCKED codex ${HEAD}` }),
      review('codex', { id: 2 }),
      review('grok', { id: 3 }),
    ],
  }), blockedBy('codex'));
});

test('a truncated commit list or moved head cannot establish independence', async () => {
  for (const metadata of [
    { commitCount: 251 },
    { currentHead: '0'.repeat(40) },
    { commits: [{ ...commitWithTrailer('grok'), sha: '0'.repeat(40) }] },
  ]) {
    const result = await evaluate({ ...metadata, reviews: [review('codex')] });
    assert.equal(result.status.state, 'failure');
    assert.ok(!result.calls.includes('reviews'));
  }
});

for (const prefix of ['ci', 'dependabot']) {
  test(`${prefix}/ excludes declared contributors from approving their own work`, async () => {
    expectVerdict(await evaluate({
      branch: `${prefix}/fix`, commits: [commitWithTrailer('codex')], reviews: [review('codex')],
    }), NO_PASS);
  });
}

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

test('the review job retains read access for commit and review metadata', () => {
  const permissions = job.match(/^    permissions:\s*\n((?:      [^\n]+\n)+)/m);
  assert.ok(permissions, 'the job must declare its GitHub token permissions');
  assert.match(permissions[1], /^      pull-requests: read$/m);
  assert.match(permissions[1], /^      contents: read$/m);
});

test('pull_request edited, labeled, and unlabeled re-run the gate', () => {

  const types = workflow.match(/on:\s*\n  pull_request:\s*\n(?:\s*#[^\n]*\n)*\s*types:\s*\[([^\]]+)\]/);
  assert.ok(types, 'pull_request types must be present');
  const parsed = types[1].split(',').map((item) => item.trim());
  for (const required of ['edited', 'labeled', 'unlabeled']) {
    assert.ok(parsed.includes(required), `pull_request types must include ${required}`);
  }
});
