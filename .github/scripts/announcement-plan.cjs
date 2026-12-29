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

const screenLabels = {
  autoscaling: 'A Redis queue scaling policy with a daily window for higher demand',
  admission: 'Deployment requirements and a minimum available replica count during maintenance',
  recovery: 'Last control-plane backup and verified database and volume archives',
  policies: 'A PostgreSQL network rule for the storefront API with three nodes reporting the applied revision',
  routing: 'A private HTTPS endpoint with sticky sessions and a 15 percent traffic split to a canary API',
  gateway: 'API gateway controls for IP ranges, allowed origins, rate limits and headers',
  stateful: 'A stateful set with three healthy members, each on its own node and disk',
  volumes: 'Volume usage, an S3 snapshot destination and the option to expand the volume',
  clusters: 'PostgreSQL replication status, lag and a promotion action for a streaming replica',
  dependencies: 'Workload waiting for all database replicas to be healthy before deployment',
  init: 'Init container checking PostgreSQL readiness with a timeout and an abort policy',
  companion: 'Redis companion container with independent CPU, memory and replica settings',
  networks: 'Networks showing the inventory database on its staging network',
  attachment: 'Attach network with only the storefront API selected',
  upgrades: 'Control plane showing an upgrade paused while BumbleCD waits for healthy services',
  dashboard: 'Dashboard showing cluster health and resource counts',
  monitoring: 'Service monitoring with response times and per-replica resource usage',
  jobs: 'Scheduled job and its run history',
  catalog: 'Object storage templates in the resource catalog',
  servers: 'Registered servers and their readiness',
};

// Only publish reviewed prose or these curated descriptions. Never dump commits,
// installation commands, issue text or credentials into a public announcement.
const topics = [
  {
    title: /\bevent-driven scaling\b/i, file: /\/(?:guardrails|recovery)\.py$/,
    views: ['autoscaling', 'admission', 'recovery'],
    text: 'Scale workers from queue readings, protect replicas during maintenance and verify stored backups.',
  },
  {
    title: /\badvanced networking\b/i, file: /\/(?:firewall|traffic|traffic_api)\.py$/,
    views: ['policies', 'routing', 'gateway'],
    text: 'Set network policies, split private traffic between service versions and add rate limits to public routes.',
  },
  {
    title: /\bstateful\b/i, file: /\/(?:stateful|database_ha)\.py$/,
    views: ['stateful', 'volumes', 'clusters'],
    text: 'Give each replica a stable name and its own disk. Open Operations to take snapshots and inspect replication on connected database clusters.',
  },
  {
    title: /\bworkloads?\b/i, file: /\/(?:workloads\.py|workload_api\.py|workload\/)/,
    views: ['dependencies', 'init', 'companion'],
    text: 'Open Workload to wait for a healthy database, run migrations before deploying and start a companion container alongside your API.',
  },
  {
    title: /\b(?:networks?|networking|overlays?)\b/i, file: /\/(?:networking\.py|network_api\.py|networks\/)/,
    views: ['networks', 'attachment'],
    text: 'Share a private Swarm network with one service or a whole environment. If only your storefront API needs the inventory database, attach just the API. Your email worker stays off that network.',
  },
  {
    title: /\bupgrades?\b/i, file: /\/upgrades\.py$/,
    views: ['upgrades'],
    text: 'The Upgrade button stays visible and explains why it’s disabled. Check for updates in Control plane without losing unsaved settings.',
  },
  {
    title: /\b(?:announcement|announcements)\b/i, file: /\/announcement[-s.]/,
    views: ['dashboard'],
    text: 'Release updates now include a walkthrough with three 4K screenshots. Open the images to see where to find each feature.',
  },
  {
    title: /\b(?:monitoring|metrics|autoscaling)\b/i, file: /\/monitoring\//,
    views: ['monitoring'], text: 'Open Monitoring to compare response times and resource use across replicas.',
  },
  {
    title: /\b(?:jobs?|cron)\b/i, file: /\/jobs\//,
    views: ['jobs'], text: 'Schedule a job from your service and check its run history and output in one place.',
  },
  {
    title: /\b(?:catalog|object storage|templates?)\b/i, file: /\/catalog\//,
    views: ['catalog'], text: 'Browse storage templates under Add a resource and configure one in your environment.',
  },
  {
    title: /\b(?:servers?|nodes?|swap)\b/i, file: /\/servers\//,
    views: ['servers'], text: 'Open Servers to check which hosts are ready to run your services.',
  },
];

function plain(value, limit) {
  const text = value.trim().replace(/([^.!?])$/, '$1.');
  if (!text || text.length > limit || /[@<>]|https?:|www\.|[\x00-\x1f\x7f]|\]\(/i.test(text)) {
    throw new Error('Use a short plain-text announcement without mentions or links.');
  }
  return text;
}

function highlights(body) {
  const section = body?.split(/^#{2,3} What['’]s new\s*$/im)[1]?.split(/^#|^\x60\x60\x60/m)[0];
  return (section || '').split('\n').filter(line => /^[-*] /.test(line)).slice(0, 3)
    .map(line => line.slice(2).replaceAll('**', '').replaceAll('\x60', ''))
    .filter(line => !/https?:|[@<>]|\]\(/i.test(line));
}

function selectTopics(message, files) {
  const subjects = message.split('\n').filter(line => !/^Merge pull request|^Screenshots:/i.test(line)).join(' ');
  const named = topics.filter(topic => topic.title.test(subjects));
  return named.length ? named : topics.filter(topic => files.some(f => topic.file.test(f.filename)));
}

function copy(tag, message, body = '', files = []) {
  const reviewed = [...message.matchAll(/^(?:Announcement|Highlight): (.+)$/gm)].map(m => m[1]);
  const notes = highlights(body);
  const title = message.match(/^Release BumbleCD v[\d.]+ with (.+)$/mi)?.[1];
  const intro = 'BumbleCD ' + tag + ' is out';
  if (!reviewed.length && !notes.length && title) return plain(intro + ' with ' + title, 780);
  let paragraphs = reviewed.length ? reviewed : notes;
  if (!paragraphs.length) paragraphs = selectTopics(message, files).map(topic => topic.text);
  if (!paragraphs.length) {
    throw new Error("Add a descriptive Announcement trailer or a What's new section to the release and retry.");
  }
  const text = [intro + '.', ...paragraphs.map(line => plain(line, 500))].join('\n\n');
  if (text.length > 850) throw new Error('Keep the announcement under 850 characters.');
  return text;
}

// Leave room for the release link. Use complete sentences on shorter channels.
function captionFor(channel, text, url) {
  const limit = { bluesky: 300, mastodon: 500 }[channel] || 1024;
  const budget = limit - url.length - 2;
  if (text.length > budget) {
    const summary = text.split('\n\n').map(p => p.split(/(?<=[.!?])\s+/)[0]).join('\n\n');
    if (summary.length <= budget && summary.length > 60) {
      text = summary;
    } else {
      const prefix = text.slice(0, budget - 1);
      const end = Math.max(prefix.lastIndexOf('. '), prefix.lastIndexOf('.\n'), prefix.lastIndexOf('? '));
      const space = prefix.lastIndexOf(' ');
      const cut = space > 60 ? prefix.slice(0, space) : prefix.replace(/[\uD800-\uDBFF]$/, '');
      text = end > 60 ? prefix.slice(0, end + 1) : cut.trimEnd() + '…';
    }
  }
  return text + '\n\n' + url;
}

function screens(message, files = []) {
  const explicit = message.match(/^Screenshots:[ \t]*(.*)$/m)?.[1];
  const matched = selectTopics(message, files);
  const views = matched.length > 2 ? matched.map(t => t.views[0]) : matched.flatMap(t => t.views);
  const defaults = [...views, 'dashboard', 'monitoring', 'jobs'];
  const names = explicit !== undefined
    ? explicit.split(',').map(s => s.trim())
    : [...new Set(defaults)].slice(0, 3);
  if (names.length !== 3 || new Set(names).size !== 3 || names.some(n => !Object.hasOwn(screenLabels, n))) {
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
  const text = copy(tag, message, release.body, commit.files);
  const override = manual && payload.inputs.screenshots?.trim();
  const selection = override ? 'Screenshots: ' + override : [message, ...highlights(release.body)].join('\n');
  const media = screens(selection, commit.files);
  const url = 'https://github.com/' + repository + '/releases/tag/' + tag;
  for (const [name, value] of Object.entries({
    social: JSON.stringify(selected.filter(c => c !== 'discussions')),
    channels: JSON.stringify(selected), tag, sha, preview: String(preview), text, url, media,
  })) core.setOutput(name, value);
  core.summary.addHeading((preview ? 'Preview ' : 'Announce ') + tag)
    .addRaw('Screenshots: ' + media, true);
  for (const channel of selected) core.summary.addHeading(channel, 3).addCodeBlock(captionFor(channel, text, url));
  await core.summary.write();
}

module.exports = { plan, verifiedRun, copy, screens, destinations, captionFor, screenLabels };
