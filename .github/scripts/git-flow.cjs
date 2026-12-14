const { execFileSync } = require('node:child_process');

function resolveGit(ref) {
  return execFileSync('git', ['rev-parse', '--verify', ref], { encoding: 'utf8' }).trim();
}

async function mergedPullRequest(api, repo, base, sha) {
  const { data } = await api.repos.listPullRequestsAssociatedWithCommit({
    ...repo, commit_sha: sha, per_page: 100,
  });
  const pr = data.find(item => item.merged_at && item.merge_commit_sha === sha &&
    item.base.ref === base && item.base.repo.full_name === `${repo.owner}/${repo.repo}`);
  if (!pr) throw new Error(`Expected a merged pull request into ${base} for ${sha}.`);
  return pr;
}

async function requireSuccessfulPush(api, repo, branch, sha) {
  const { data } = await api.actions.listWorkflowRuns({
    ...repo, workflow_id: 'ci.yml', branch, head_sha: sha, event: 'push', per_page: 1,
  });
  const [run] = data.workflow_runs;
  if (run?.head_sha !== sha || run.head_branch !== branch || run.event !== 'push' ||
      run.status !== 'completed' || run.conclusion !== 'success') {
    throw new Error(`Wait for CI to pass on ${branch} at ${sha}, then rerun this check.`);
  }
}

async function verifyFlow({ github, context, git = resolveGit }) {
  const api = github.rest;
  const { repo, ref, eventName } = context;
  const pr = context.payload.pull_request;
  const release = eventName === 'push' && ref.startsWith('refs/tags/v');
  const base = release ? 'main' : pr?.base.ref ?? ref.replace(/^refs\/heads\//, '');
  const stage = { development: 'integration', testing: 'full', main: 'promotion' }[base];
  if (!stage || (eventName !== 'push' && eventName !== 'pull_request')) {
    throw new Error('Unexpected Git flow event or destination.');
  }

  // Resolve the checked-out commit, including when the release tag is annotated.
  const sha = git('HEAD');
  if (release) {
    const { data } = await api.repos.getBranch({ ...repo, branch: 'main' });
    if (data.commit.sha !== sha) throw new Error('Release tags must point to the current main commit.');
    await requireSuccessfulPush(api, repo, 'main', sha);
  }

  const { head } = pr ?? await mergedPullRequest(api, repo, base, sha);
  if (base === 'development') {
    if (!/^feature\/[^/]+$/.test(head.ref)) {
      throw new Error('Only feature/<implementation-title> branches can target development.');
    }
    return stage;
  }

  const source = base === 'testing' ? 'development' : 'testing';
  if (head.ref !== source || head.repo?.full_name !== `${repo.owner}/${repo.repo}`) {
    throw new Error(`Only this repository's ${source} branch can target ${base}.`);
  }
  await requireSuccessfulPush(api, repo, source, head.sha);
  if (base === 'main') {
    // Merge commits have new SHAs. Compare file trees to the exact tested revision.
    const { data } = await api.git.getCommit({ ...repo, commit_sha: head.sha });
    if (data.tree.sha !== git('HEAD^{tree}')) {
      throw new Error('The proposed main content differs from the tested tree. Send changes through testing again.');
    }
  }
  return stage;
}

module.exports = { verifyFlow };
