const assert = require('node:assert/strict');
const { test } = require('node:test');
const { plan, destinations, copy, screens, captionFor } = require('./announcement-plan.cjs');
const { announce } = require('./announce.cjs');
const { DeliveryError, publishers } = require('./announcement-publishers.cjs');

const repo = { owner: 'digglepress', repo: 'bumble-cd' };
const tag = 'v1.0.41';
const url = 'https://github.com/digglepress/bumble-cd/releases/tag/' + tag;

function fixture() {
  const run = {
    event: 'push', head_repository: { full_name: 'digglepress/bumble-cd' },
    path: '.github/workflows/release.yml', conclusion: 'success', head_sha: 'sha', head_branch: tag,
  };
  const context = { repo, ref: 'refs/heads/main', eventName: 'workflow_run', payload: { workflow_run: run } };
  const release = { tag_name: tag, draft: false, prerelease: false, published_at: '2026-12-21' };
  const results = {};
  const summary = { addHeading() { return this; }, addRaw() { return this; }, addCodeBlock() { return this; }, write() {} };
  const core = { setOutput: (key, value) => { results[key] = value; }, summary, notice() {} };
  const github = { rest: {
    repos: {
      getReleaseByTag: async () => ({ data: release }),
      getCommit: async ({ ref }) => {
        assert.equal(ref, 'tags/' + tag);
        return { data: { sha: 'sha', commit: { message: 'Merge PR #26\n\nRelease BumbleCD v1.0.41 with automatic swap' } } };
      },
    },
    actions: { listWorkflowRuns: async () => ({ data: { workflow_runs: [run] } }) },
  } };
  return { github, context, core, config: 'linkedin,discord', run, release, results };
}

test('automatic plan requires a trusted run for this published release', async () => {
  const f = fixture();
  await plan(f);
  assert.deepEqual(f.results, {
    social: '["linkedin","discord"]', channels: '["linkedin","discord"]', preview: 'false', tag, url, sha: 'sha',
    text: 'BumbleCD v1.0.41 is out with automatic swap.', media: 'servers,dashboard,monitoring',
  });
  for (const change of [
    { event: 'pull_request' }, { head_repository: { full_name: 'fork/bumble-cd' } },
    { path: '.github/workflows/ci.yml' }, { head_sha: 'other' }, { conclusion: 'cancelled' },
    { conclusion: 'failure' }, { head_branch: 'v1.0.41-rc1' },
  ]) {
    const bad = fixture();
    Object.assign(bad.run, change);
    await assert.rejects(plan(bad));
    assert.deepEqual(bad.results, {});
  }
  for (const change of [{ draft: true }, { prerelease: true }, { published_at: null }, { tag_name: 'v1.0.42' }]) {
    const bad = fixture();
    Object.assign(bad.release, change);
    await assert.rejects(plan(bad), /stable releases/);
  }
  const bad = fixture();
  bad.context.ref = 'refs/heads/development';
  await assert.rejects(plan(bad), /Unexpected/);
});

test('manual dry run is the default, live replay requires an enabled channel and a matching successful run', async () => {
  const f = fixture();
  f.context.eventName = 'workflow_dispatch';
  f.context.payload.inputs = { tag, channel: 'all' };
  f.config = '';
  f.run.conclusion = 'failure';
  await plan(f);
  assert.equal(f.results.preview, 'true');
  assert.deepEqual(JSON.parse(f.results.channels), Object.keys(publishers));
  f.context.payload.inputs = { tag, channel: 'discord', preview: 'false' };
  f.config = 'mastodon';
  await assert.rejects(plan(f), /not enabled/);
  f.config = 'mastodon,discord';
  await assert.rejects(plan(f), /successful Release/);
  f.run.conclusion = 'success';
  await plan(f);
  assert.equal(f.results.preview, 'false');
  assert.equal(f.results.channels, '["discord"]');
});

test('a networking promotion selects the walkthrough and excludes unrelated commit details', async () => {
  const f = fixture();
  f.config = 'discussions';
  f.github.rest.repos.getCommit = async () => ({
    data: { sha: 'sha', commit: { message: 'Merge pull request #34 from digglepress/testing\nPromote Swarm networking, control-plane upgrade improvements and README backlink to main' } },
  });
  await plan(f);
  assert.equal(f.results.media, 'networks,attachment,upgrades');
  assert.match(f.results.text, /email worker/);
  assert.match(f.results.text, /unsaved settings/);
  assert.doesNotMatch(f.results.text, /README|#34/);
  assert.equal(f.results.social, '[]');
  const short = captionFor('bluesky', f.results.text, url);
  assert.match(short, /Swarm network/);
  assert.match(short, /Upgrade button/);
  assert.ok(short.length <= 300);
  assert.equal(screens('Promote testing', [{ filename: 'apps/core/upgrades.py' }]), 'upgrades,dashboard,monitoring');
});

test('reviewed highlights override topics and installation instructions stay out of the copy', () => {
  const notes = "### What's new\n\n- **Connect networks** across projects.\n- Check updates.\n\n### Installation\ncurl -fsSL install.sh";
  assert.equal(copy(tag, 'Promote testing', notes),
    'BumbleCD v1.0.41 is out.\n\nConnect networks across projects.\n\nCheck updates.');
  assert.equal(copy(tag, 'Announcement: One change\nHighlight: Another change', notes),
    'BumbleCD v1.0.41 is out.\n\nOne change.\n\nAnother change.');
  assert.throws(() => copy(tag, 'Promote testing', '## Install\ncurl -fsSL'), /descriptive/);
  for (const channel of ['mastodon', 'bluesky']) {
    const short = captionFor(channel, 'Keep your settings. '.repeat(35), url);
    assert.ok(short.endsWith('settings.\n\n' + url));
    assert.ok(short.length <= (channel === 'bluesky' ? 300 : 500));
  }
});

test('invalid screenshots stop the plan and manual previews can replace the selection', async () => {
  const f = fixture();
  f.github.rest.repos.getCommit = async () => ({
    data: { sha: 'sha', commit: { message: 'Announcement: Try our new views\nScreenshots: jobs,dashboard,../private' } },
  });
  await assert.rejects(plan(f), /screenshots/);
  assert.deepEqual(f.results, {});
  f.context.eventName = 'workflow_dispatch';
  f.context.payload.inputs = { tag, channel: 'discord', screenshots: 'networks,attachment,upgrades' };
  await plan(f);
  assert.equal(f.results.preview, 'true');
  assert.equal(f.results.media, 'networks,attachment,upgrades');
});

test('rejects unknown destinations, invalid screenshot paths and unsafe manual copy', () => {
  assert.deepEqual(destinations('mastodon, discord, mastodon', 'all', false), ['mastodon', 'discord']);
  assert.throws(() => destinations('telegram,x', 'all', false));
  assert.throws(() => destinations('', 'all', false));
  assert.equal(copy(tag, 'private details\nAnnouncement: Save time on backups'), 'BumbleCD v1.0.41 is out.\n\nSave time on backups.');
  assert.throws(() => copy(tag, 'an unrelated commit'), /descriptive/);
  assert.throws(() => copy(tag, 'Announcement: Ping @everyone'));
  assert.throws(() => copy(tag, 'Announcement: ' + 'x'.repeat(501)));
  assert.equal(screens('Screenshots: servers, dashboard, jobs'), 'servers,dashboard,jobs');
  assert.throws(() => screens('Screenshots: '));
  assert.throws(() => screens('Screenshots: jobs,jobs,dashboard'));
  assert.throws(() => screens('Screenshots: jobs,dashboard,../private'));
});

function provider(responses) {
  const requests = [];
  const waits = [];
  return {
    tag, url, repo, caption: 'Café 🐝 ' + tag + '\n\n' + url, requests, waits,
    env: {
      SCREENS: 'networks,attachment,upgrades',
      SLACK_BOT_TOKEN: 'test', SLACK_CHANNEL_ID: 'C123',
      NTFY_TOPIC_URL: 'https://notify.example/updates', NTFY_TOKEN: 'private',
      BLUESKY_IDENTIFIER: 'demo.example', BLUESKY_APP_PASSWORD: 'test',
      LINKEDIN_AUTHOR: 'urn:li:person:123', LINKEDIN_TOKEN: 'test', MASTODON_TOKEN: 'test',
      MASTODON_SERVER: 'https://social.example', TELEGRAM_BOT_TOKEN: 'bot-secret',
      TELEGRAM_CHAT_ID: '@demo', DISCORD_WEBHOOK: 'https://discord.com/api/webhooks/123/secret',
    },
    wait: async ms => waits.push(ms),
    readFile: async path => path.endsWith('.pdf') ? Buffer.from('%PDF-1.3')
      : Buffer.from('89504e470d0a1a0a0000000d4948445200000f0000000870', 'hex'),
    fetch: async (uri, options) => {
      requests.push({ uri, ...options });
      const response = responses.shift();
      if (response instanceof Error) throw response;
      if (!response) throw new Error('unexpected request');
      return response;
    },
  };
}

test('LinkedIn registers, uploads and waits for one document before making one public post', async () => {
  const asset = { document: 'urn:li:document:asset', uploadUrl: 'https://www.linkedin.com/dms-uploads/demo' };
  const ctx = provider([
    Response.json({ value: asset }), new Response(''), Response.json({ status: 'PROCESSING' }),
    Response.json({ status: 'AVAILABLE' }), new Response('', { status: 201, headers: { 'x-restli-id': 'post-id' } }),
  ]);
  await publishers.linkedin(ctx);
  assert.equal(ctx.requests[1].method, 'PUT');
  assert.equal(ctx.requests[1].body.toString(), '%PDF-1.3');
  assert.equal(ctx.requests[2].method, 'GET');
  assert.equal(ctx.requests.length, 5);
  assert.equal(ctx.requests.at(-1).uri, 'https://api.linkedin.com/rest/posts');
  const body = JSON.parse(ctx.requests.at(-1).body);
  assert.equal(body.author, ctx.env.LINKEDIN_AUTHOR);
  assert.equal(body.content.media.id, asset.document);
  assert.equal(body.commentary, ctx.caption);
  assert.equal(body.visibility, 'PUBLIC');
  const invalid = provider([Response.json({ value: { ...asset, uploadUrl: 'https://bad.example/' } })]);
  await assert.rejects(publishers.linkedin(invalid), /Invalid LinkedIn upload/);
  assert.equal(invalid.requests.length, 1);
  const failed = provider([Response.json({ value: asset }), new Response(''), Response.json({ status: 'PROCESSING_FAILED' })]);
  await assert.rejects(publishers.linkedin(failed), /processing/);
  assert.equal(failed.requests.length, 3);
});

test('Bluesky embeds three images with alt text and uses UTF-8 offsets for the link', async () => {
  const ctx = provider([Response.json({ did: 'did:plc:test', accessJwt: 'access' }),
    ...[1, 2, 3].map(ref => Response.json({ blob: { ref } })), Response.json({ uri: 'at://post' })]);
  await publishers.bluesky(ctx);
  const { record } = JSON.parse(ctx.requests[4].body);
  assert.equal(ctx.requests[1].headers['Content-Type'], 'image/png');
  assert.deepEqual(record.embed.images.map(i => i.image.ref), [1, 2, 3]);
  assert.match(record.embed.images[1].alt, /storefront/);
  const { index } = record.facets[0];
  assert.equal(Buffer.from(record.text).subarray(index.byteStart, index.byteEnd).toString(), url);
  assert.equal(ctx.requests[1].headers.Authorization, 'Bearer access');
});

test('Mastodon waits for processing, respects rate limits and attaches all images', async () => {
  const ctx = provider([new Response('', { status: 429, headers: { 'retry-after': '2' } }),
    Response.json({ id: '1', url: null }, {status: 202}), new Response(null, { status: 206 }),
    ...['1', '2', '3'].map(id => Response.json({ id, url: 'https://example.org/' + id })),
    Response.json({ id: 'post', media_attachments: [{}, {}, {}] })]);
  await publishers.mastodon(ctx);
  assert.deepEqual(ctx.waits, [2000, 2000, 2000]);
  assert.equal(ctx.requests[2].method, 'GET');
  const post = ctx.requests.at(-1);
  assert.equal(post.headers['Idempotency-Key'], 'bumblecd-' + tag);
  assert.deepEqual(JSON.parse(post.body).media_ids, ['1', '2', '3']);
  ctx.env.MASTODON_SERVER = 'http://example.com';
  await assert.rejects(publishers.mastodon(ctx), /HTTPS/);
});

test('Discord sends three PNGs without mentions, Telegram sends one captioned album', async () => {
  const ctx = provider([Response.json({ id: 'message', attachments: [{}, {}, {}] }),
    Response.json({ ok: true, result: [1,2,3].map(message_id => ({ message_id })) })]);
  await publishers.discord(ctx);
  assert.match(ctx.requests[0].uri, /wait=true/);
  const data = JSON.parse(ctx.requests[0].body.get('payload_json'));
  assert.deepEqual(data.allowed_mentions.parse, []);
  assert.equal(data.content, ctx.caption);
  assert.equal(data.attachments.length, 3);
  for (const { id, filename } of data.attachments) {
    assert.equal(ctx.requests[0].body.get('files[' + id + ']').name, filename);
  }
  await publishers.telegram(ctx);
  assert.match(ctx.requests[1].uri, /sendMediaGroup$/);
  const form = ctx.requests[1].body;
  assert.equal(form.get('chat_id'), '@demo');
  const album = JSON.parse(form.get('media'));
  assert.deepEqual(album.map(item => item.caption), [ctx.caption, undefined, undefined]);
  for (const item of album) assert.equal(form.get(item.media.slice(9)).type, 'image/png');
});

test('invalid media prevents a send, incomplete publication receipts require manual review', async () => {
  const ctx = provider([Response.json({ id: 'partial', attachments: [] })]);
  await assert.rejects(publishers.discord({ ...ctx, readFile: async () => Buffer.from('broken') }), /3840/);
  assert.equal(ctx.requests.length, 0);
  await assert.rejects(publishers.discord(ctx), err => err.uncertain);
});

test('Slack uploads three images and shares them together with one channel message', async () => {
  const files = ['F1', 'F2', 'F3'].map(id => ({ id }));
  const ctx = provider([
    ...files.flatMap(({ id }) => [
      Response.json({ ok: true, file_id: id, upload_url: 'https://files.slack.com/upload/v1/' + id }),
      new Response('OK - 24'),
    ]),
    Response.json({ ok: true, files }),
  ]);
  await publishers.slack(ctx);
  assert.equal(ctx.requests.length, 7);
  assert.match(ctx.requests[0].body.get('alt_txt'), /inventory database/);
  for (const upload of [1, 3, 5]) {
    assert.equal(ctx.requests[upload].headers.Authorization, undefined);
    assert.equal(ctx.requests[upload].body.length, 24);
  }
  const final = ctx.requests.at(-1);
  assert.equal(final.uri, 'https://slack.com/api/files.completeUploadExternal');
  const body = JSON.parse(final.body);
  assert.equal(body.channel_id, 'C123');
  assert.equal(body.initial_comment, ctx.caption);
  assert.deepEqual(body.files.map(f => f.id), files.map(f => f.id));
});

test('Slack stops before sharing if upload authorization fails or the host is unexpected', async () => {
  for (const data of [{ ok: false }, { ok: true, file_id: 'F1', upload_url: 'https://example.org/upload/v1/test' }]) {
    const ctx = provider([Response.json(data)]);
    await assert.rejects(publishers.slack(ctx), err => err instanceof DeliveryError && !err.uncertain);
    assert.equal(ctx.requests.length, 1);
  }
});

test('ntfy sends the PDF with a Unicode caption, authenticates and checks the attachment receipt', async () => {
  const ctx = provider([Response.json({ event: 'message', id: '1', attachment: { url: 'https://notify.example/file/test.pdf' } })]);
  await publishers.ntfy(ctx);
  const [sent] = ctx.requests;
  assert.equal(new URL(sent.uri).searchParams.get('message'), ctx.caption);
  assert.equal(sent.headers['X-Click'], url);
  assert.equal(sent.headers.Authorization, 'Bearer private');
  assert.equal(sent.body.toString(), '%PDF-1.3');
  assert.equal(sent.headers['X-Filename'], 'BumbleCD-' + tag + '.pdf');
  assert.equal(sent.redirect, 'error');
});

test('ntfy rejects insecure topic URLs and treats missing confirmation as uncertain', async () => {
  const ctx = provider([Response.json({ id: '1', event: 'message' })]);
  for (const topic of ['http://example.org/updates', 'https://user:pw@example.org/news', 'https://example.org/news?email=test']) {
    ctx.env.NTFY_TOPIC_URL = topic;
    await assert.rejects(publishers.ntfy(ctx), /HTTPS ntfy/);
  }
  assert.equal(ctx.requests.length, 0);
  ctx.env.NTFY_TOPIC_URL = 'https://ntfy.example.org/updates';
  ctx.env.NTFY_TOKEN = '';
  await assert.rejects(publishers.ntfy(ctx), error => error.uncertain);
  assert.equal(ctx.requests[0].headers.Authorization, undefined);
  assert.equal(ctx.requests.length, 1);
});

test('r/selfhosted is a review draft only and never enters the automatic publisher list', () => {
  const { redditDraft } = require('./reddit-draft.cjs');
  const draft = redditDraft({ TAG: tag, TEXT: 'Share a private network.', RELEASE_URL: url });
  assert.match(draft, /New Project Megathread/);
  assert.match(draft, /Share a private network/);
  assert.match(draft, /AI tools/);
  assert.ok(draft.includes(url));
  assert.throws(() => destinations('reddit', 'all', false), /supported channels/);
  assert.deepEqual(destinations('slack,ntfy', 'all', false), ['slack', 'ntfy']);
  assert.throws(() => destinations('discord', 'slack', false), /not enabled/);
});

test('GitHub Discussions resolves the category and submits a single versioned discussion', async () => {
  const ctx = provider([]);
  const calls = [];
  const assets = [];
  const repos = {
    getReleaseByTag: async () => ({ data: { id: 12, assets } }),
    uploadReleaseAsset: async ({ name, data, release_id }) => {
      assert.equal(release_id, 12);
      const digest = 'sha256:' + require('node:crypto').createHash('sha256').update(data).digest('hex');
      const asset = { name, digest, state: 'uploaded' };
      assets.push(asset);
      return { data: asset };
    },
  };
  ctx.github = { rest: { repos }, graphql: async (query, variables) => {
    calls.push(variables);
    return query.startsWith('query') ? { repository: { id: 'repo', discussionCategory: { id: 'cat' } } }
      : { createDiscussion: { discussion: { id: 'posted' } } };
  } };
  await publishers.discussions(ctx);
  assert.equal(calls[0].slug, 'announcements');
  assert.equal(calls[1].input.categoryId, 'cat');
  assert.equal(calls[1].input.title, 'BumbleCD ' + tag);
  assert.ok(calls[1].input.body.includes(url));
  assert.equal(assets.length, 3);
  for (const asset of assets) assert.ok(calls[1].input.body.includes('/releases/download/' + tag + '/' + asset.name));
  await publishers.discussions(ctx);
  assert.equal(assets.length, 3);
  assets[0].digest = 'mismatch';
  await assert.rejects(publishers.discussions(ctx), /screenshot/);
  assert.equal(calls.length, 5);
});

test('never prints webhook or bot credentials, nor retries ambiguous sends', async () => {
  for (const response of [new Response('secret', { status: 502 }), new Error('bot-secret'), new Response('invalid')]) {
    const ctx = provider([response]);
    await assert.rejects(publishers.telegram(ctx), error => error.uncertain && !error.message.includes('secret'));
    assert.equal(ctx.requests.length, 1);
  }
  const ctx = provider([new Response('secret', { status: 401 })]);
  await assert.rejects(publishers.discord(ctx), error => !error.uncertain && !error.message.includes('secret'));
  ctx.env.LINKEDIN_TOKEN = '';
  await assert.rejects(publishers.linkedin(ctx), /Missing LINKEDIN_TOKEN/);
});

function ledger() {
  const f = fixture();
  f.env = { CHANNEL: 'discord', TAG: tag, RELEASE_SHA: 'sha', RELEASE_URL: url, TEXT: 'New release' };
  const receipts = [];
  f.github.rest.checks = {
    listForRef: async ({ ref, check_name }) => {
      assert.equal(ref, 'sha');
      const check_runs = receipts.filter(c => c.name === check_name);
      return { data: { check_runs, total_count: check_runs.length } };
    },
    create: async options => {
      const data = { ...options, id: receipts.length + 1, app: { slug: 'github-actions' } };
      receipts.push(data);
      return { data };
    },
    update: async options => Object.assign(receipts[options.check_run_id - 1], options),
  };
  f.count = 0;
  f.publish = async () => { f.count++; };
  return f;
}

test('a confirmed publication is skipped on all reruns and other channels stay independent', async () => {
  const f = ledger();
  await announce(f);
  f.env.CONFIRMED_ABSENT = 'true';
  await announce(f);
  assert.equal(f.count, 1);
  f.env.CHANNEL = 'telegram';
  await announce(f);
  assert.equal(f.count, 2);
});

test('rejections can be retried, an uncertain receipt needs explicit review', async () => {
  const f = ledger();
  const fail = uncertain => announce({ ...f, publish: async () => { throw new DeliveryError('rejected', uncertain); } });
  await assert.rejects(fail(false), /rejected/);
  await assert.rejects(fail(true), /Inspect/);
  await assert.rejects(announce(f), /uncertain/);
  assert.equal(f.count, 0);
  f.env.CONFIRMED_ABSENT = 'true';
  await announce(f);
  assert.equal(f.count, 1);
});

test('a lost receipt after publication blocks automatic re-posts', async () => {
  const f = ledger();
  f.github.rest.checks.update = async () => { throw new Error('lost receipt'); };
  await assert.rejects(announce(f), /lost receipt/);
  await assert.rejects(announce(f), /uncertain/);
  assert.equal(f.count, 1);
});
