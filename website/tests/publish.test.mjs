import test from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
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

// Exercise the production script without authenticating or contacting a registry.
function publish(username = '', token = '', namespace = '', fail = '') {
  const result = spawnSync('bash', ['-c', `
    docker() {
      echo "$*"
      if [[ "$1" == login ]]; then
        [[ "$(cat)" == "test-token" ]] || return 1
      fi
      [[ "$1" != "$FAIL" ]]
    }
    source deploy/push-dockerhub.sh
  `], {
    encoding: 'utf8',
    env: {
      ...process.env,
      IMAGE: 'ghcr.io/digglepress/bumblecd-website',
      GITHUB_RUN_ID: '123',
      DOCKERHUB_USERNAME: username,
      DOCKERHUB_TOKEN: token,
      DOCKERHUB_NAMESPACE: namespace,
      FAIL: fail,
    },
  })
  if (result.error) throw result.error
  assert.doesNotMatch(result.stdout + result.stderr, /test-token/)
  return result
}

test('Docker Hub reuses the tested image and publishes the run tag before latest', () => {
  for (const namespace of ['', 'digglepress']) {
    const target = 'docker.io/' + (namespace || 'publisher') + '/bumblecd-website'
    const result = publish('publisher', 'test-token', namespace)
    assert.equal(result.status, 0, result.stderr)
    assert.deepEqual(result.stdout.trim().split(/\r?\n/), [
      'tag ghcr.io/digglepress/bumblecd-website:123 ' + target + ':123',
      'tag ghcr.io/digglepress/bumblecd-website:123 ' + target + ':latest',
      'login docker.io --username publisher --password-stdin',
      'push ' + target + ':123',
      'push ' + target + ':latest',
    ])
  }
})

test('Docker Hub skips unconfigured accounts and fails closed on invalid setup or push errors', () => {
  const skipped = publish()
  assert.equal(skipped.status, 0)
  assert.match(skipped.stdout, /publishing is disabled/)
  for (const args of [['publisher'], ['', 'test-token'], ['publisher', 'test-token', 'other/registry']]) {
    const result = publish(...args)
    assert.notEqual(result.status, 0)
    assert.doesNotMatch(result.stdout, /^(tag|login|push) /m)
  }
  for (const failure of ['login', 'push']) {
    const result = publish('publisher', 'test-token', '', failure)
    assert.notEqual(result.status, 0)
    assert.doesNotMatch(result.stdout, /^push .*:latest/m)
  }
})
