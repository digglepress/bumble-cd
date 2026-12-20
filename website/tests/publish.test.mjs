import test from 'node:test'
import assert from 'node:assert/strict'
import checkedSource from '../deploy/source.cjs'

async function resolve(overrides = {}, ci = 'success', release = 'success') {
  const repository = { full_name: 'digglepress/bumble-cd' }
  const run = {
    event: 'push',
    name: 'CI',
    conclusion: 'success',
    head_branch: 'development',
    head_sha: 'dev',
    head_repository: repository,
    ...overrides,
  }
  const context = { repo: {}, payload: { workflow_run: run, repository } }
  const output = {}
  const core = {
    setOutput: (key, value) => {
      output[key] = value
    },
  }
  const github = {
    rest: {
      repos: {
        getLatestRelease: () => ({ data: { tag_name: 'v1.0.40' } }),
        getCommit: ({ ref }) => ({ data: { sha: ref === 'development' ? 'dev' : 'tagged' } }),
      },
      actions: {
        listWorkflowRuns: ({ workflow_id, head_sha, branch }) => ({
          data: {
            workflow_runs: [
              {
                head_repository: repository,
                head_sha,
                head_branch: branch,
                conclusion: workflow_id === 'ci.yml' ? ci : release,
              },
            ],
          },
        }),
      },
    },
  }
  await checkedSource({ github, context, core })
  return output
}

test('only checked development and published release tips can update the website', async () => {
  const match = { source: 'dev', stable: 'tagged', tag: 'v1.0.40' }
  assert.deepEqual(await resolve(), match)
  const release = { name: 'Release', head_sha: 'tagged', head_branch: 'v1.0.40' }
  assert.deepEqual(await resolve(release), match)
  assert.deepEqual(await resolve(release, 'failure'), { ...match, source: 'tagged' })
  assert.deepEqual(await resolve({}, 'failure'), {})
  assert.deepEqual(await resolve({}, 'success', 'failure'), {})
  for (const invalid of [
    { head_sha: 'stale' },
    { event: 'pull_request' },
    { head_branch: 'main' },
    { name: 'Release', head_sha: 'old' },
    { head_repository: { full_name: 'fork' } },
    { conclusion: 'cancelled' },
  ]) {
    assert.deepEqual(await resolve(invalid), {})
  }
})
