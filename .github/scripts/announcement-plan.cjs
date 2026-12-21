const channels = ['linkedin', 'bluesky', 'mastodon', 'discord', 'telegram', 'discussions'];
const version = /^v\d+\.\d+\.\d+$/;

function destinations(config, requested, preview) {
  const enabled = preview ? channels : [...new Set(config.split(',').map(s => s.trim()).filter(Boolean))];
  if (!enabled.length || enabled.some(s => !channels.includes(s))) {
    throw new Error('Set ANNOUNCEMENT_CHANNELS to a comma-separated list of supported channels.');
  }
  if (requested === 'all') return enabled;
  if (!enabled.includes(requested)) throw new Error('That channel is not enabled.');
  return [requested];
}

// Release notes in release.yml contain installation instructions, not a changelog.
// Prefer a reviewed highlight in the testing -> main merge commit. The tag fixes that copy.
function copy(tag, message) {
  const explicit = message.match(/^Announcement: (.+)$/m)?.[1];
  const title = message.match(/^Release BumbleCD v[\d.]+ (with .+)$/mi)?.[1];
  const intro = 'BumbleCD ' + tag + ' is out.';
  const text = (explicit ? intro + ' ' + explicit : title ? intro.slice(0, -1) + ' ' + title : intro)
    .trim().replace(/([^.!?])$/, '$1.');
  if (text.length > 210 || /[@<>]|https?:\/\/|[\x00-\x1f]/i.test(text)) {
    if (explicit) throw new Error('Use a short plain-text Announcement without mentions or links.');
    return intro;
  }
  return text;
}

function screens(message) {
  const selected = message.match(/^Screenshots: (.+)$/m)?.[1] || 'dashboard,monitoring,jobs';
  const names = selected.split(',').map(s => s.trim());
  if (names.length !== 3 || new Set(names).size !== 3 ||
      names.some(n => !['dashboard', 'monitoring', 'jobs', 'catalog', 'servers'].includes(n))) {
    throw new Error('Pick three different release screenshots.');
  }
  return names.join(',');
}

function verifiedRun(run, repository, tag, sha) {
  return run?.event === 'push' && run.conclusion === 'success' &&
    run.head_repository?.full_name === repository && run.path === '.github/workflows/release.yml' &&
    run.head_branch === tag && run.head_sha === sha;
}

async function plan({ github, context, core, config }) {
  const { repo, payload, eventName } = context;
  const repository = repo.owner + '/' + repo.repo;
  const manual = eventName === 'workflow_dispatch';
  const preview = manual && payload.inputs.preview !== 'false';
  if (repository !== 'digglepress/bumble-cd' || context.ref !== 'refs/heads/main' ||
      (!manual && eventName !== 'workflow_run')) throw new Error('Unexpected announcement source.');
  const tag = manual ? payload.inputs.tag : payload.workflow_run.head_branch;
  if (!version.test(tag)) throw new Error('Expected a stable version tag.');
  const selected = destinations(config, manual ? payload.inputs.channel : 'all', preview);
  const api = github.rest;
  const { data: release } = await api.repos.getReleaseByTag({ ...repo, tag });
  if (release.tag_name !== tag || release.draft || release.prerelease || !release.published_at) {
    throw new Error('Only published stable releases can be announced.');
  }
  const { data: commit } = await api.repos.getCommit({ ...repo, ref: 'tags/' + tag });
  const { sha } = commit;
  if (!preview) {
    const runs = manual ? (await api.actions.listWorkflowRuns({
      ...repo, workflow_id: 'release.yml', event: 'push', head_sha: sha, per_page: 100,
    })).data.workflow_runs : [payload.workflow_run];
    if (!runs.some(run => verifiedRun(run, repository, tag, sha))) {
      throw new Error('No matching successful Release run for the tag and commit.');
    }
  }
  const message = commit.commit.message.replaceAll('\r', '');
  const text = copy(tag, message);
  const url = 'https://github.com/' + repository + '/releases/tag/' + tag;
  // A mistake in the PDF selection must not suppress the text destinations.
  let media = '';
  if (selected.includes('linkedin')) {
    try {
      media = screens(message);
    } catch (error) {
      core.warning(error.message);
    }
  }
  for (const [name, value] of Object.entries({
    channels: JSON.stringify(selected), tag, sha, preview: String(preview), text, url, media,
  })) core.setOutput(name, value);
  await core.summary.addHeading((preview ? 'Preview ' : 'Announce ') + tag)
    .addRaw(selected.join(', '), true).addCodeBlock(text + '\n\n' + url).write();
}

module.exports = { plan, verifiedRun, copy, screens, destinations };
