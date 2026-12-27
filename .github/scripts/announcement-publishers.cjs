const { createHash } = require('node:crypto');
const { screenLabels } = require('./announcement-plan.cjs');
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
async function request(url, { method = 'POST', headers, json, body, publish = false, parse = true },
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
      if (response.ok && parse && method !== 'PUT') {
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

async function releasePdf(ctx) {
  const pdf = await (ctx.readFile || readFile)('media/BumbleCD.pdf');
  if (pdf.length > 100000000 || pdf.subarray(0, 5).toString() !== '%PDF-') throw new DeliveryError('Invalid release PDF');
  return pdf;
}

async function linkedin(ctx) {
  const { env, tag, caption, wait = pause } = ctx;
  const author = required(env, 'LINKEDIN_AUTHOR');
  if (!/^urn:li:(person|organization):[\w-]+$/.test(author)) throw new DeliveryError('Invalid LinkedIn author URN');
  const auth = { Authorization: 'Bearer ' + required(env, 'LINKEDIN_TOKEN') };
  const headers = { ...auth, 'LinkedIn-Version': env.LINKEDIN_VERSION || '202611', 'X-Restli-Protocol-Version': '2.0.0' };
  const pdf = await releasePdf(ctx);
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

async function screenshots(ctx) {
  const names = required(ctx.env, 'SCREENS').split(',');
  if (names.length !== 3 || new Set(names).size !== 3 || names.some(n => !Object.hasOwn(screenLabels, n))) {
    throw new DeliveryError('Invalid screenshot selection');
  }
  return Promise.all(names.map(async (name, i) => {
    const bytes = await (ctx.readFile || readFile)('media/' + (i + 1) + '.png');
    if (bytes.length < 24 || bytes.subarray(0, 8).toString('hex') !== '89504e470d0a1a0a' ||
        bytes.readUInt32BE(16) !== 3840 || bytes.readUInt32BE(20) !== 2160) {
      throw new DeliveryError('Expected a 3840 by 2160 release screenshot');
    }
    return { bytes, name, alt: screenLabels[name], file: new Blob([bytes], { type: 'image/png' }) };
  }));
}

async function bluesky(ctx) {
  const { env, caption, url } = ctx;
  const images = await screenshots(ctx);
  const base = 'https://bsky.social/xrpc/';
  const { data } = await request(base + 'com.atproto.server.createSession', { json: {
    identifier: required(env, 'BLUESKY_IDENTIFIER'), password: required(env, 'BLUESKY_APP_PASSWORD'),
  } }, ctx);
  if (!data?.accessJwt || !data.did || data.active === false) throw new DeliveryError('Bluesky login failed or inactive account');
  const headers = { Authorization: 'Bearer ' + data.accessJwt };
  const embed = { $type: 'app.bsky.embed.images', images: [] };
  for (const { bytes, alt } of images) {
    if (bytes.length > 1000000) throw new DeliveryError('Bluesky screenshot exceeds 1 MB');
    const upload = await request(base + 'com.atproto.repo.uploadBlob', {
      headers: { ...headers, 'Content-Type': 'image/png' }, body: bytes,
    }, ctx);
    if (!upload.data?.blob?.ref) throw new DeliveryError('Bluesky image upload failed');
    embed.images.push({ image: upload.data.blob, alt, aspectRatio: { width: 3840, height: 2160 } });
  }
  const type = 'app.bsky.feed.post';
  const result = await request(base + 'com.atproto.repo.createRecord', {
    headers, publish: true, json: { repo: data.did, collection: type, record: {
      $type: type, text: caption, createdAt: new Date().toISOString(), embed,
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
  const headers = { Authorization: 'Bearer ' + required(ctx.env, 'MASTODON_TOKEN') };
  const ids = [];
  for (const { file, name, alt } of await screenshots(ctx)) {
    const body = new FormData();
    body.append('file', file, name + '.png');
    body.append('description', alt);
    let { data } = await request(instance.origin + '/api/v2/media', { headers, body }, ctx);
    const id = data?.id;
    if (!id) throw new DeliveryError('Mastodon image upload failed');
    for (let attempt = 0; !data?.url && attempt < 15; attempt++) {
      await (ctx.wait || pause)(2000);
      ({ data } = await request(instance.origin + '/api/v1/media/' + encodeURIComponent(id),
        { method: 'GET', headers }, ctx));
    }
    if (!data?.url) throw new DeliveryError('Mastodon did not finish processing screenshots');
    ids.push(id);
  }
  const result = await request(instance.origin + '/api/v1/statuses', {
    headers: { ...headers, 'Idempotency-Key': 'bumblecd-' + ctx.tag },
    json: { status: ctx.caption, visibility: 'public', media_ids: ids }, publish: true,
  }, ctx);
  confirmed(result.data?.id && result.data.media_attachments?.length === ids.length);
}

async function discord(ctx) {
  const webhook = new URL(required(ctx.env, 'DISCORD_WEBHOOK'));
  if (webhook.origin !== 'https://discord.com' || !/^\/api\/webhooks\/\d+\/[\w.-]+$/.test(webhook.pathname)) {
    throw new DeliveryError('Invalid Discord webhook');
  }
  webhook.searchParams.set('wait', 'true');
  const body = new FormData();
  const attachments = (await screenshots(ctx)).map(({ file, name, alt }, id) => {
    const filename = name + '.png';
    body.append('files[' + id + ']', file, filename);
    return { id, filename, description: alt };
  });
  body.append('payload_json', JSON.stringify({ content: ctx.caption, allowed_mentions: { parse: [] }, attachments }));
  const result = await request(webhook.href, { body, publish: true }, ctx);
  confirmed(result.data?.id && result.data.attachments?.length === attachments.length);
}

async function telegram(ctx) {
  const token = required(ctx.env, 'TELEGRAM_BOT_TOKEN');
  const body = new FormData();
  body.append('chat_id', required(ctx.env, 'TELEGRAM_CHAT_ID'));
  const media = (await screenshots(ctx)).map(({ file, name }, i) => {
    body.append(name, file, name + '.png');
    return { type: 'photo', media: 'attach://' + name, caption: i === 0 ? ctx.caption : undefined };
  });
  body.append('media', JSON.stringify(media));
  const result = await request('https://api.telegram.org/bot' + token + '/sendMediaGroup', { body, publish: true }, ctx);
  const sent = result.data?.result;
  confirmed(result.data?.ok && Array.isArray(sent) && sent.length === media.length && sent.every(m => m.message_id));
}

// GitHub Discussions needs durable public URLs. Reuse identical screenshots on
// retries, never replace existing release assets or link to expiring CI artifacts.
async function discussionImages(ctx) {
  const { repo, tag, github } = ctx;
  const { data: release } = await github.rest.repos.getReleaseByTag({ ...repo, tag });
  const links = [];
  for (const { bytes, name, alt } of await screenshots(ctx)) {
    const hash = createHash('sha256').update(bytes).digest('hex');
    const filename = 'screenshot-' + name + '-' + hash.slice(0, 16) + '.png';
    let asset = release.assets.find(a => a.name === filename);
    if (!asset) {
      ({ data: asset } = await github.rest.repos.uploadReleaseAsset({
        ...repo, release_id: release.id, name: filename, data: bytes,
        headers: { 'content-type': 'image/png', 'content-length': bytes.length },
      }));
    }
    if (asset.state !== 'uploaded' || asset.digest !== 'sha256:' + hash) {
      throw new DeliveryError('GitHub did not confirm the release screenshot');
    }
    links.push('![' + alt + '](https://github.com/' + repo.owner + '/' + repo.repo +
      '/releases/download/' + tag + '/' + filename + ')');
  }
  return links.join('\n\n');
}

async function discussions(ctx) {
  const { github, repo, env, tag, caption } = ctx;
  const { repository } = await github.graphql(
    'query($owner:String!, $repo:String!, $slug:String!) { repository(owner:$owner,name:$repo) { id discussionCategory(slug:$slug) { id } } }',
    { owner: repo.owner, repo: repo.repo, slug: env.DISCUSSION_CATEGORY || 'announcements' },
  );
  if (!repository?.discussionCategory) throw new DeliveryError('Enable GitHub Discussions and check DISCUSSION_CATEGORY');
  const images = await discussionImages(ctx);
  let result;
  try {
    result = await github.graphql(
      'mutation($input:CreateDiscussionInput!) { createDiscussion(input:$input) { discussion { id } } }',
      { input: {
        repositoryId: repository.id, categoryId: repository.discussionCategory.id,
        title: 'BumbleCD ' + tag, body: caption + '\n\n' + images + '\n\nHow did the upgrade go for you?',
      } },
    );
  } catch (error) {
    if (error.errors?.some(e => e.type === 'FORBIDDEN')) throw new DeliveryError('Check Discussions write access');
    throw new DeliveryError('GitHub did not confirm the discussion', true);
  }
  confirmed(result?.createDiscussion?.discussion?.id);
}

async function slack(ctx) {
  const channel = required(ctx.env, 'SLACK_CHANNEL_ID');
  const headers = { Authorization: 'Bearer ' + required(ctx.env, 'SLACK_BOT_TOKEN') };
  const files = [];
  for (const { name, bytes, alt } of await screenshots(ctx)) {
    const { data } = await request('https://slack.com/api/files.getUploadURLExternal', {
      headers, body: new URLSearchParams({ filename: name + '.png', length: String(bytes.length), alt_txt: alt }),
    }, ctx);
    if (!data?.ok || !data.file_id || !data.upload_url) throw new DeliveryError('Slack did not authorize the upload');
    const upload = new URL(data.upload_url);
    if (upload.origin !== 'https://files.slack.com' || !upload.pathname.startsWith('/upload/')) {
      throw new DeliveryError('Unexpected Slack upload destination');
    }
    await request(upload.href, { headers: { 'Content-Type': 'application/octet-stream' }, body: bytes, parse: false }, ctx);
    files.push({ id: data.file_id, title: alt });
  }
  const { data } = await request('https://slack.com/api/files.completeUploadExternal', {
    headers, publish: true, json: { files, channel_id: channel, initial_comment: ctx.caption },
  }, ctx);
  if (data?.ok === false) throw new DeliveryError('Slack rejected the announcement');
  confirmed(data?.ok && files.every(file => data.files?.some(sent => sent.id === file.id)));
}

async function ntfy(ctx) {
  const topic = new URL(required(ctx.env, 'NTFY_TOPIC_URL'));
  if (topic.protocol !== 'https:' || topic.username || topic.password || topic.search || topic.hash ||
      !/^\/[A-Za-z0-9_-]{1,64}$/.test(topic.pathname)) {
    throw new DeliveryError('Use an HTTPS ntfy topic URL without credentials or query parameters');
  }
  // The PDF occupies the request body. Pass Unicode text as a UTF-8 query parameter.
  topic.searchParams.set('message', ctx.caption);
  const headers = {
    'Content-Type': 'application/pdf',
    'X-Filename': 'BumbleCD-' + ctx.tag + '.pdf',
    'X-Title': 'BumbleCD ' + ctx.tag,
    'X-Click': ctx.url,
  };
  if (ctx.env.NTFY_TOKEN) headers.Authorization = 'Bearer ' + ctx.env.NTFY_TOKEN;
  const { data } = await request(topic.href, { headers, body: await releasePdf(ctx), publish: true }, ctx);
  confirmed(data?.id && data.event === 'message' && data.attachment?.url);
}

module.exports = {
  DeliveryError,
  publishers: { linkedin, bluesky, mastodon, discord, telegram, discussions, slack, ntfy },
};
