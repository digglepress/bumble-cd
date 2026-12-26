const { readFile } = require('node:fs/promises');
const { setTimeout: pause } = require('node:timers/promises');

// Never surface provider bodies, request URLs (bot/webhook tokens), or fetch errors in Actions.
class DeliveryError extends Error {
  constructor(message, uncertain = false) {
    super(message);
    this.uncertain = uncertain;
  }
}

function required(env, name) {
  const value = env[name]?.trim();
  if (!value) throw new DeliveryError('Missing ' + name);
  return value;
}

// Retry rate limits and idempotent reads. A timeout after submitting a post may
// mean it was accepted. Surface that case for review instead of sending it twice.
async function request(url, { method = 'POST', headers, json, body, publish = false },
                       { fetch: send = fetch, wait = pause }) {
  const options = {
    method, redirect: 'error', headers: { ...headers },
    body: json ? JSON.stringify(json) : body,
  };
  if (json) options.headers['Content-Type'] = 'application/json';
  for (let attempt = 0; attempt < 3; attempt++) {
    let response;
    let data;
    try {
      response = await send(url, { ...options, signal: AbortSignal.timeout(30000) });
      if (response.ok && method !== 'PUT') {
        const text = await response.text();
        data = text ? JSON.parse(text) : null;
      }
    } catch {
      if (!publish && attempt < 2) {
        await wait(1000 * (attempt + 1));
        continue;
      }
      throw new DeliveryError('Network error or invalid response', publish);
    }
    if (response.ok) return { data, headers: response.headers };
    const code = response.status;
    if (attempt < 2 && (code === 429 || (!publish && code >= 500))) {
      const seconds = Number(response.headers.get('retry-after') || 2 ** (attempt + 1));
      if (seconds > 0 && seconds <= 30) {
        await wait(1000 * seconds);
        continue;
      }
    }
    throw new DeliveryError('Provider returned HTTP ' + code, publish && (code === 408 || code >= 500));
  }
}

function confirmed(id) {
  if (!id) throw new DeliveryError('Provider did not confirm publication', true);
}

async function linkedin(ctx) {
  const { env, tag, caption, wait = pause } = ctx;
  const author = required(env, 'LINKEDIN_AUTHOR');
  if (!/^urn:li:(person|organization):[\w-]+$/.test(author)) throw new DeliveryError('Invalid LinkedIn author URN');
  const auth = { Authorization: 'Bearer ' + required(env, 'LINKEDIN_TOKEN') };
  const headers = { ...auth, 'LinkedIn-Version': env.LINKEDIN_VERSION || '202611', 'X-Restli-Protocol-Version': '2.0.0' };
  const pdf = await (ctx.readFile || readFile)('media/BumbleCD.pdf');
  if (pdf.length > 100000000 || pdf.subarray(0, 5).toString() !== '%PDF-') throw new DeliveryError('Invalid release PDF');
  const api = 'https://api.linkedin.com/rest/';
  const init = await request(api + 'documents?action=initializeUpload', {
    headers, json: { initializeUploadRequest: { owner: author } },
  }, ctx);
  const { document, uploadUrl } = init.data.value;
  const target = new URL(uploadUrl);
  if (target.protocol !== 'https:' || !target.hostname.endsWith('.linkedin.com') ||
      !/^urn:li:document:[\w-]+$/.test(document)) throw new DeliveryError('Invalid LinkedIn upload response');
  await request(uploadUrl, { method: 'PUT', headers: { ...auth, 'Content-Type': 'application/pdf' }, body: pdf }, ctx);
  for (let i = 0; i < 20; i++) {
    const { data } = await request(api + 'documents/' + encodeURIComponent(document), { method: 'GET', headers }, ctx);
    if (data.status === 'AVAILABLE') {
      const result = await request(api + 'posts', { headers, publish: true, json: {
        author, commentary: caption.replace(/[\\|{}@[\]()<>#*_~]/g, '\\$&'), visibility: 'PUBLIC',
        distribution: { feedDistribution: 'MAIN_FEED', targetEntities: [], thirdPartyDistributionChannels: [] },
        content: { media: { title: 'BumbleCD ' + tag, id: document } },
        lifecycleState: 'PUBLISHED', isReshareDisabledByAuthor: false,
      } }, ctx);
      confirmed(result.headers.get('x-restli-id'));
      return;
    }
    if (data.status === 'PROCESSING_FAILED') break;
    await wait(3000);
  }
  throw new DeliveryError('LinkedIn did not finish processing the PDF');
}

async function bluesky(ctx) {
  const { env, caption, url } = ctx;
  const base = 'https://bsky.social/xrpc/';
  const { data } = await request(base + 'com.atproto.server.createSession', { json: {
    identifier: required(env, 'BLUESKY_IDENTIFIER'), password: required(env, 'BLUESKY_APP_PASSWORD'),
  } }, ctx);
  if (!data?.accessJwt || !data.did) throw new DeliveryError('Bluesky login failed');
  const type = 'app.bsky.feed.post';
  const result = await request(base + 'com.atproto.repo.createRecord', {
    headers: { Authorization: 'Bearer ' + data.accessJwt }, publish: true,
    json: { repo: data.did, collection: type, record: {
      $type: type, text: caption, createdAt: new Date().toISOString(),
      facets: [{
        index: { byteStart: Buffer.byteLength(caption.slice(0, -url.length)), byteEnd: Buffer.byteLength(caption) },
        features: [{ $type: 'app.bsky.richtext.facet#link', uri: url }],
      }],
    } },
  }, ctx);
  confirmed(result.data?.uri);
}

async function mastodon(ctx) {
  const instance = new URL(required(ctx.env, 'MASTODON_SERVER'));
  if (instance.protocol !== 'https:' || instance.pathname !== '/' || instance.username || instance.password) {
    throw new DeliveryError('MASTODON_SERVER must be an HTTPS origin');
  }
  const result = await request(instance.origin + '/api/v1/statuses', {
    headers: { Authorization: 'Bearer ' + required(ctx.env, 'MASTODON_TOKEN'), 'Idempotency-Key': 'bumblecd-' + ctx.tag },
    json: { status: ctx.caption, visibility: 'public' }, publish: true,
  }, ctx);
  confirmed(result.data?.id);
}

async function discord(ctx) {
  const webhook = new URL(required(ctx.env, 'DISCORD_WEBHOOK'));
  if (webhook.origin !== 'https://discord.com' || !/^\/api\/webhooks\/\d+\/[\w.-]+$/.test(webhook.pathname)) {
    throw new DeliveryError('Invalid Discord webhook');
  }
  webhook.searchParams.set('wait', 'true');
  const result = await request(webhook.href, {
    json: { content: ctx.caption, allowed_mentions: { parse: [] } }, publish: true,
  }, ctx);
  confirmed(result.data?.id);
}

async function telegram(ctx) {
  const token = required(ctx.env, 'TELEGRAM_BOT_TOKEN');
  const result = await request('https://api.telegram.org/bot' + token + '/sendMessage', {
    json: { chat_id: required(ctx.env, 'TELEGRAM_CHAT_ID'), text: ctx.caption }, publish: true,
  }, ctx);
  confirmed(result.data?.ok && result.data.result?.message_id);
}

async function discussions(ctx) {
  const { github, repo, env, tag, caption } = ctx;
  const { repository } = await github.graphql(
    'query($owner:String!, $repo:String!, $slug:String!) { repository(owner:$owner,name:$repo) { id discussionCategory(slug:$slug) { id } } }',
    { owner: repo.owner, repo: repo.repo, slug: env.DISCUSSION_CATEGORY || 'announcements' },
  );
  if (!repository?.discussionCategory) throw new DeliveryError('Enable GitHub Discussions and check DISCUSSION_CATEGORY');
  let result;
  try {
    result = await github.graphql(
      'mutation($input:CreateDiscussionInput!) { createDiscussion(input:$input) { discussion { id } } }',
      { input: {
        repositoryId: repository.id, categoryId: repository.discussionCategory.id,
        title: 'BumbleCD ' + tag, body: caption + '\n\nHow did the upgrade go for you?',
      } },
    );
  } catch (error) {
    if (error.errors?.some(e => e.type === 'FORBIDDEN')) throw new DeliveryError('Check Discussions write access');
    throw new DeliveryError('GitHub did not confirm the discussion', true);
  }
  confirmed(result?.createDiscussion?.discussion?.id);
}

module.exports = { DeliveryError, publishers: { linkedin, bluesky, mastodon, discord, telegram, discussions } };
