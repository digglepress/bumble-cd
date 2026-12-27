const { captionFor } = require('./announcement-plan.cjs');
const { publishers, DeliveryError } = require('./announcement-publishers.cjs');

// The workflow serializes by tag and channel. A check on the *released* commit
// survives a rerun, a new dispatch and deployment of newer main commits.
async function announce({ github, context, core, env = process.env, publish }) {
  const { CHANNEL: channel, TAG: tag, RELEASE_SHA: sha, TEXT: text, RELEASE_URL: url } = env;
  if (!Object.hasOwn(publishers, channel)) throw new Error('Unsupported channel');
  const { repo } = context;
  const checks = github.rest.checks;
  const name = 'Announcement ' + tag + ' / ' + channel;
  const { data } = await checks.listForRef({ ...repo, ref: sha, check_name: name, filter: 'all', per_page: 100 });
  const previous = data.check_runs.filter(run => run.app?.slug === 'github-actions');
  if (previous.some(run => run.conclusion === 'success')) {
    core.notice('Already announced on ' + channel);
    return;
  }
  if (data.total_count > data.check_runs.length) throw new Error('Too many attempts to determine delivery safely.');
  const last = previous.sort((a, b) => b.id - a.id)[0];
  // A runner can die after the provider accepted the request but before updating the receipt.
  if (last && last.external_id !== 'rejected' && env.CONFIRMED_ABSENT !== 'true') {
    throw new Error('Delivery is uncertain. Check ' + channel + ' before retrying this destination manually.');
  }
  const { data: check } = await checks.create({
    ...repo, name, head_sha: sha, status: 'in_progress', external_id: 'sending',
  });
  const finish = (state, title) => checks.update({
    ...repo, check_run_id: check.id, status: 'completed',
    conclusion: state === 'sent' ? 'success' : 'neutral', external_id: state,
    output: { title, summary: name },
  });
  try {
    await (publish || publishers[channel])({ github, repo, env, tag, url, caption: captionFor(channel, text, url) });
  } catch (error) {
    const message = error instanceof DeliveryError ? error.message : 'Check credentials and channel configuration';
    const uncertain = error instanceof DeliveryError && error.uncertain;
    await finish(uncertain ? 'unknown' : 'rejected', message);
    throw new Error(channel + ': ' + message + (uncertain ? '. Inspect the destination before retrying.' : ''));
  }
  // Never turn a failed receipt write into a retryable provider rejection.
  await finish('sent', 'Announcement published');
  core.notice('Announced on ' + channel);
}

module.exports = { announce };
