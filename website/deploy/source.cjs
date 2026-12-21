// This file is loaded from the protected default branch, never from a PR artifact.
module.exports = async function checkedSource({ github, context, core }) {
  const repo = context.repo
  const api = github.rest
  const event = context.payload.workflow_run
  if (
    event.event !== 'push' ||
    event.conclusion !== 'success' ||
    event.head_repository?.full_name !== context.payload.repository.full_name
  )
    return
  const release = (await api.repos.getLatestRelease(repo)).data
  const tag = release.tag_name
  if (!/^v\d+\.\d+\.\d+$/.test(tag) || release.draft || release.prerelease) return
  const stable = (await api.repos.getCommit({ ...repo, ref: tag })).data.sha
  const development = (await api.repos.getCommit({ ...repo, ref: 'development' })).data.sha
  const passed = async (workflow_id, head_sha, branch) => {
    const { data } = await api.actions.listWorkflowRuns({
      ...repo,
      workflow_id,
      head_sha,
      event: 'push',
      per_page: 10,
      ...(branch ? { branch } : {}),
    })
    return data.workflow_runs.some(
      (run) =>
        run.conclusion === 'success' &&
        run.head_sha === head_sha &&
        run.head_repository?.full_name === context.payload.repository.full_name &&
        (!branch || run.head_branch === branch),
    )
  }
  if (event.name === 'CI') {
    if (event.head_branch !== 'development' || event.head_sha !== development) return
  } else if (event.name === 'Release') {
    if (event.head_sha !== stable) return
  } else return

  // v1.0.39 predates the website. Its archived captures live in the site tree.
  if (tag !== 'v1.0.39' && !(await passed('release.yml', stable))) return
  const checked = await passed('ci.yml', development, 'development')
  if (!checked && event.name === 'CI') return
  core.setOutput('tag', tag)
  core.setOutput('stable', stable)
  core.setOutput('source', checked ? development : stable)
}
