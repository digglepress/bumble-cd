const assert = require('node:assert/strict');
const test = require('node:test');
const { verifyFlow } = require('./git-flow.cjs');

function fixture(source, target, event = 'pull_request') {
  const repo = { owner: 'example', repo: 'waggle' };
  const pr = {
    base: { ref: target, repo: { full_name: 'example/waggle' } },
    head: { ref: source, sha: 'source-commit', repo: { full_name: 'example/waggle' } },
    merged_at: event === 'pull_request' ? null : '2026-01-01T00:00:00Z',
    merge_commit_sha: 'merge-commit',
  };
  const context = {
    repo,
    eventName: event === 'tag' ? 'push' : event,
    ref: event === 'tag' ? 'refs/tags/v1.2.3' : 'refs/heads/' + target,
    payload: event === 'pull_request' ? { pull_request: pr } : {},
  };
  const checks = [];
  const api = {
    repos: {
      getBranch: async () => ({ data: { commit: { sha: 'merge-commit' } } }),
      listPullRequestsAssociatedWithCommit: async () => ({ data: [pr] }),
    },
    actions: {
      async listWorkflowRuns({ branch, head_sha, workflow_id, event }) {
        assert.equal(workflow_id, 'ci.yml');
        assert.equal(event, 'push');
        checks.push([branch, head_sha]);
        return { data: { workflow_runs: [
          { head_branch: branch, head_sha, event, status: 'completed', conclusion: 'success' },
        ] } };
      },
    },
    git: {
      async getCommit({ commit_sha }) {
        assert.equal(commit_sha, 'source-commit');
        return { data: { tree: { sha: 'tested-tree' } } };
      },
    },
  };
  const git = ref => ({ HEAD: 'merge-commit', 'HEAD^{tree}': 'tested-tree' })[ref];
  return { api, checks, pr, run: () => verifyFlow({ github: { rest: api }, context, git }) };
}

for (const event of ['pull_request', 'push']) {
  test(event + ' selects the pipeline for each allowed transition', async () => {
    const feature = fixture('feature/add-backups', 'development', event);
    assert.equal(await feature.run(), 'integration');
    assert.deepEqual(feature.checks, []);
    const testing = fixture('development', 'testing', event);
    assert.equal(await testing.run(), 'full');
    assert.deepEqual(testing.checks, [['development', 'source-commit']]);
    const main = fixture('testing', 'main', event);
    assert.equal(await main.run(), 'promotion');
    assert.deepEqual(main.checks, [['testing', 'source-commit']]);
  });

  test(event + ' rejects missing titles and shortcuts', async () => {
    for (const [source, target] of [
      ['feature/', 'development'], ['main', 'development'], ['feature/fix', 'testing'],
      ['feature/fix', 'main'], ['development', 'main'], ['testing', 'development'],
    ]) {
      await assert.rejects(fixture(source, target, event).run(), /Only/);
    }
  });
}

test('a fork cannot impersonate a promotion branch', async () => {
  for (const [source, target] of [['development', 'testing'], ['testing', 'main']]) {
    const { pr, run } = fixture(source, target);
    pr.head.repo.full_name = 'another/waggle';
    await assert.rejects(run(), /Only this repository/);
  }
});

test('a push needs an associated merged PR matching the exact tip and destination', async () => {
  for (const change of [{ merged_at: null }, { merge_commit_sha: 'old' }, { base: { ref: 'testing' } }]) {
    const { pr, run } = fixture('feature/work', 'development', 'push');
    Object.assign(pr, change);
    await assert.rejects(run(), /Expected a merged pull request/);
  }
});

test('only completed successful push CI for the precise source revision counts', async () => {
  for (const change of [
    null, { status: 'queued' }, { conclusion: 'cancelled' }, { conclusion: 'failure' },
    { conclusion: 'skipped' }, { head_sha: 'stale' }, { head_branch: 'development' },
    { event: 'pull_request' },
  ]) {
    const { api, run } = fixture('testing', 'main');
    const list = api.actions.listWorkflowRuns;
    api.actions.listWorkflowRuns = async args => {
      const { data } = await list(args);
      if (change) Object.assign(data.workflow_runs[0], change);
      else data.workflow_runs = [];
      return { data };
    };
    await assert.rejects(run(), /Wait for CI/);
  }
});

test('main must contain the same files as the tested commit', async () => {
  for (const event of ['pull_request', 'push', 'tag']) {
    const { api, run } = fixture('testing', 'main', event);
    api.git.getCommit = async () => ({ data: { tree: { sha: 'different-tree' } } });
    await assert.rejects(run(), /differs from the tested tree/);
  }
});

test('a release verifies the main tip, promotion PR and successful testing run', async () => {
  const { run, checks } = fixture('testing', 'main', 'tag');
  assert.equal(await run(), 'promotion');
  assert.deepEqual(checks, [['main', 'merge-commit'], ['testing', 'source-commit']]);
  await assert.rejects(fixture('development', 'main', 'tag').run(), /Only this repository/);
});

test('a tag off the current main tip cannot publish', async () => {
  const { api, run } = fixture('testing', 'main', 'tag');
  api.repos.getBranch = async () => ({ data: { commit: { sha: 'other-commit' } } });
  await assert.rejects(run(), /current main commit/);
});
