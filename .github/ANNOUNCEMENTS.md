# Release announcements

[Release announcements](workflows/announcements.yml) runs separately after the [Release workflow](workflows/release.yml) succeeds. It checks the source repository, workflow path, push event, stable tag, published GitHub release and exact commit. It runs from `main`. A failed post leaves the release and website deployment alone.

## Preview before enabling

1. After the workflow reaches `main`, open **Actions → Release announcements → Run workflow**. Choose `main`.
2. Enter a published stable tag, for example `v1.0.41`. Leave **Preview only** selected. Select **all** to preview every channel without credentials.
3. Check each channel’s caption, link and selected views in the plan summary. Download the `screenshots-<tag>` artifact. It contains three 16:9 light-mode PNGs and a three-page LinkedIn PDF. The artifact is available for 14 days.

Preview sends no posts and creates no delivery records. The screenshot job builds the tagged UI with a temporary Django database and a fake Swarm. It checks light mode in both the browser and BumbleCD. It captures panels at 960 × 540 with 4× resolution or desktop views at 1280 × 720 with 3× resolution. The job rejects any screenshot that isn’t 3840 × 2160 pixels. It has no social credentials. Older releases must support the same browser fixtures and routes.

## Connect destinations

Use **Settings → Secrets and variables → Actions** in the BumbleCD repository. Put tokens and webhook URLs in **Secrets**. The remaining values go in **Variables**. Only set up channels you control.

| Destination | Secrets | Variables and setup |
| --- | --- | --- |
| `linkedin` | `LINKEDIN_TOKEN` | Set `LINKEDIN_AUTHOR` to the authorized `urn:li:person:…` or `urn:li:organization:…`. The app must support [document uploads](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/documents-api) and [posting](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/posts-api) with the appropriate member or organization permission. Override `LINKEDIN_VERSION` with a supported API version in YYYYMM format if needed. Renew the [access token](https://learn.microsoft.com/en-us/linkedin/shared/authentication/programmatic-refresh-tokens) when it expires. |
| `bluesky` | `BLUESKY_APP_PASSWORD` | Set `BLUESKY_IDENTIFIER` to the account handle on bsky.social. Create an [app password](https://bsky.app/settings/app-passwords) just for this job. |
| `mastodon` | `MASTODON_TOKEN` | Set `MASTODON_SERVER` to the HTTPS origin of the account’s server. Grant [write:statuses](https://docs.joinmastodon.org/methods/statuses/) and [write:media](https://docs.joinmastodon.org/methods/media/). Posts are public. |
| `discord` | `DISCORD_WEBHOOK` | Copy the [incoming webhook](https://docs.discord.com/developers/resources/webhook) URL from the destination channel. Mentions are disabled. |
| `telegram` | `TELEGRAM_BOT_TOKEN` | Set `TELEGRAM_CHAT_ID` to the numeric channel ID or public `@channelname`. Give the [bot](https://core.telegram.org/bots/api#sendmediagroup) permission to post photos in that channel. |
| `slack` | `SLACK_BOT_TOKEN` | Set `SLACK_CHANNEL_ID` to the intended channel ID. Give your Slack app [files:write](https://docs.slack.dev/reference/methods/files.completeUploadExternal/) and invite the bot to the channel. One message shares three PNG files with descriptions. |
| `ntfy` | `NTFY_TOPIC_URL`, optional `NTFY_TOKEN` | Use a dedicated HTTPS topic such as `https://notify.example.org/bumblecd`. Allow [file attachments](https://docs.ntfy.sh/publish/#attachments). Each notification includes a three-page PDF and opens the release when tapped. Use an authenticated topic for private audiences. |
| `discussions` | Built-in GitHub token | Enable Discussions in repository settings. Use the `announcements` category or set `DISCUSSION_CATEGORY` to the slug of another category that permits the Actions bot to post. |

Finally set the repository variable **ANNOUNCEMENT_CHANNELS** to a comma-separated list of the configured destinations. For example, to enable all eight, use

```text
linkedin,bluesky,mastodon,discord,telegram,discussions,slack,ntfy
```

An absent or empty variable disables all automatic posts. Removing a channel disables live sends to that channel. Only the selected publisher receives its social secret. Changing the list does not backfill past releases.

## Review the Reddit draft

The screenshot artifact also contains `reddit-selfhosted-draft.txt`. Review the project description, highlights and AI disclosure before sharing any update. The workflow never submits to Reddit. [Reddit requires explicit approval for external automation](https://support.reddithelp.com/hc/en-us/articles/42728983564564-Responsible-Builder-Policy). Check [r/selfhosted’s rules](https://www.reddit.com/r/selfhosted/wiki/rules/) before posting. Use the New Project Megathread for projects under three months old and avoid frequent promotional updates.

## Choose the caption and screenshots

When merging `testing` into `main`, include a practical example and the names of three relevant views in the merge commit message. Each optional `Highlight` starts a new paragraph. Put the main benefit in the first sentence of each paragraph so it survives on short-form channels.

```text
Announcement: Your API needs the inventory database. Your email worker doesn’t. Attach the inventory network to the API alone or connect the entire staging environment.
Highlight: The Upgrade button now explains why it’s disabled. Check for updates without losing unsaved settings.
Screenshots: networks,attachment,upgrades
```

The planner adds the version and release link. Use plain text without mentions or links. Each paragraph may contain up to 500 characters and the full text including the version may contain up to 850. Bluesky and Mastodon get shorter copy when necessary.

Without reviewed paragraphs, the planner looks for up to three bullet points under a `### What's new` heading in the published release. It can also use a release title like `Release BumbleCD v1.0.41 with automatic swap` or match known feature areas from the promotion message or changed paths. If there is no usable description, add the highlights to the GitHub release and run a preview before retrying. The workflow will not send a version-only announcement.

Choose three distinct names from `networks`, `attachment`, `upgrades`, `dashboard`, `monitoring`, `jobs`, `servers` and `catalog`. Without an explicit choice the planner prioritizes recognized topics, then fills empty slots with dashboard, monitoring and jobs. The manual workflow's screenshot override takes precedence. Add new views in [the capture test](../frontend/e2e/announcement.spec.ts), [the planner](scripts/announcement-plan.cjs) and [CI](workflows/ci.yml). Use only synthetic data and verify the actual PNGs before release.

LinkedIn gets one three-page document. Discord gets three attachments, Telegram gets one photo album, and Bluesky and Mastodon get three images with descriptions. The GitHub Discussions job alone can upload screenshots to the public release. It checks the file hashes, reuses identical uploads and embeds the images in the announcement. Preview runs never upload public assets.

## Retry a failed post

Each tag and channel has its own concurrency group and [check run](https://docs.github.com/en/rest/checks/runs) on the released commit. The **Release announcements** job log shows the outcome. The workflow retries short rate limits and temporary failures during preparation. Each channel runs independently.

* If the provider rejected a request, fix the credentials or permissions and rerun failed announcement jobs. Alternatively run the workflow on `main` with the same tag, choose the failed channel and clear **Preview only**. A live retry needs the original successful Release run to be visible in GitHub Actions.
* If the connection dropped during publication or the receipt is missing, check the destination first. If the post exists, leave it alone. Otherwise retry only that channel and select **I verified an uncertain post is absent**. This option cannot override a confirmed success.
* If media generation fails, no channel posts. Correct the capture issue or override the screen selection and retry. Never move a tag or rebuild a release to retry an announcement.

Delivery tracking depends on GitHub retaining the check history. Verify old destinations manually before considering historical replays. GitHub Actions generally [suppresses new workflows triggered through the built-in token](https://docs.github.com/en/actions/concepts/security/github_token), so the trigger watches completion of Release instead of the release publication event.

## Local tests

From the repository root, run `node --test .github/scripts/git-flow.test.cjs .github/scripts/announcements.test.cjs`. Publisher tests use simulated API responses. The [frontend CI job](workflows/ci.yml) runs the media test in isolation after the regular browser suite.
