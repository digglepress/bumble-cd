const { writeFileSync } = require('node:fs');
const { join } = require('node:path');

function redditDraft({ TAG, TEXT, RELEASE_URL }) {
  return [
    'Review before posting to r/selfhosted',
    'Check https://www.reddit.com/r/selfhosted/wiki/rules/ and recent promotion history. Use the current New Project Megathread for projects under three months old. For older projects, share meaningful updates sparingly. Review the AI disclosure and the screenshots before submitting.',
    'Suggested title',
    'BumbleCD ' + TAG + ' — self-hosted deployment management for Docker Swarm',
    'Post or megathread comment',
    'I work on BumbleCD, an open-source dashboard for deploying and managing services on your own Docker Swarm cluster. You can deploy from Git or a container image, route domains, and schedule database backups without maintaining separate tools for each task.',
    TEXT,
    'Source and installation guide\nhttps://github.com/digglepress/bumble-cd',
    'Release notes\n' + RELEASE_URL,
    'I use AI tools for parts of the code and to help draft this update.',
  ].join('\n\n') + '\n';
}

if (require.main === module) {
  writeFileSync(join(process.env.ANNOUNCEMENT_DIR, 'reddit-selfhosted-draft.txt'), redditDraft(process.env));
}

module.exports = { redditDraft };
