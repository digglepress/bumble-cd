const assert = require('node:assert/strict');
const { test } = require('node:test');
const { plan, destinations, copy, screens } = require('./announcement-plan.cjs');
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
    channels: '["linkedin","discord"]', preview: 'false', tag, url, sha: 'sha',
    text: 'BumbleCD v1.0.41 is out with automatic swap.', media: 'dashboard,monitoring,jobs',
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

test('invalid screenshots fail closed for LinkedIn without losing text destinations', async () => {
  const f = fixture();
  const warnings = [];
  f.core.warning = warning => warnings.push(warning);
  f.github.rest.repos.getCommit = async () => ({
    data: { sha: 'sha', commit: { message: 'Screenshots: jobs,dashboard,../private' } },
  });
  await plan(f);
  assert.equal(warnings.length, 1);
  assert.equal(f.results.media, '');
  assert.equal(f.results.channels, '["linkedin","discord"]');
});

test('rejects unknown destinations, invalid screenshot paths and unsafe manual copy', () => {
  assert.deepEqual(destinations('mastodon, discord, mastodon', 'all', false), ['mastodon', 'discord']);
  assert.throws(() => destinations('telegram,x', 'all', false));
  assert.throws(() => destinations('', 'all', false));
  assert.equal(copy(tag, 'private details\nAnnouncement: Save time on backups'), 'BumbleCD v1.0.41 is out. Save time on backups.');
  assert.equal(copy(tag, 'an unrelated commit'), 'BumbleCD v1.0.41 is out.');
  assert.throws(() => copy(tag, 'Announcement: Ping @everyone'));
  assert.throws(() => copy(tag, 'Announcement: ' + 'x'.repeat(212)));
  assert.equal(screens('Screenshots: servers, dashboard, jobs'), 'servers,dashboard,jobs');
  assert.throws(() => screens('Screenshots: jobs,jobs,dashboard'));
  assert.throws(() => screens('Screenshots: jobs,dashboard,../private'));
});

function provider(responses) {
  const requests = [];
  const waits = [];
  return {
    tag, url, repo, caption: 'Café 🐝 ' + tag + '\n\n' + url, requests, waits,
    env: {
      BLUESKY_IDENTIFIER: 'demo.example', BLUESKY_APP_PASSWORD: 'test',
      LINKEDIN_AUTHOR: 'urn:li:person:123', LINKEDIN_TOKEN: 'test', MASTODON_TOKEN: 'test',
      MASTODON_SERVER: 'https://social.example', TELEGRAM_BOT_TOKEN: 'bot-secret',
      TELEGRAM_CHAT_ID: '@demo', DISCORD_WEBHOOK: 'https://discord.com/api/webhooks/123/secret',
    },
    wait: async ms => waits.push(ms),
    readFile: async () => Buffer.from('%PDF-1.3'),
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

test('Bluesky uses UTF-8 offsets for the release link', async () => {
  const ctx = provider([Response.json({ did: 'did:plc:test', accessJwt: 'access' }), Response.json({ uri: 'at://post' })]);
  await publishers.bluesky(ctx);
  const { record } = JSON.parse(ctx.requests[1].body);
  const { index } = record.facets[0];
  assert.equal(Buffer.from(record.text).subarray(index.byteStart, index.byteEnd).toString(), url);
  assert.equal(ctx.requests[1].headers.Authorization, 'Bearer access');
});

test('Mastodon sets the tag idempotency key and respects rate limits', async () => {
  const ctx = provider([new Response('', { status: 429, headers: { 'retry-after': '2' } }), Response.json({ id: '1' })]);
  await publishers.mastodon(ctx);
  assert.deepEqual(ctx.waits, [2000]);
  assert.equal(ctx.requests[1].headers['Idempotency-Key'], 'bumblecd-' + tag);
  assert.equal(JSON.parse(ctx.requests[1].body).status, ctx.caption);
  ctx.env.MASTODON_SERVER = 'http://example.com';
  await assert.rejects(publishers.mastodon(ctx), /HTTPS/);
});

test('Discord requests a receipt and disables mentions, Telegram sends plain text to the configured channel', async () => {
  const ctx = provider([Response.json({ id: 'message' }), Response.json({ ok: true, result: { message_id: 123 } })]);
  await publishers.discord(ctx);
  assert.match(ctx.requests[0].uri, /wait=true/);
  assert.deepEqual(JSON.parse(ctx.requests[0].body).allowed_mentions.parse, []);
  await publishers.telegram(ctx);
  assert.deepEqual(JSON.parse(ctx.requests[1].body), { chat_id: '@demo', text: ctx.caption });
});

test('GitHub Discussions resolves the category and submits a single versioned discussion', async () => {
  const ctx = provider([]);
  const calls = [];
  ctx.github = { graphql: async (query, variables) => {
    calls.push(variables);
    return query.startsWith('query') ? { repository: { id: 'repo', discussionCategory: { id: 'cat' } } }
      : { createDiscussion: { discussion: { id: 'posted' } } };
  } };
  await publishers.discussions(ctx);
  assert.equal(calls[0].slug, 'announcements');
  assert.equal(calls[1].input.categoryId, 'cat');
  assert.equal(calls[1].input.title, 'BumbleCD ' + tag);
  assert.ok(calls[1].input.body.includes(url));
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
