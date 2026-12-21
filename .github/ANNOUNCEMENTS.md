# Release announcements

[Release announcements](workflows/announcements.yml) runs separately after the [Release workflow](workflows/release.yml) succeeds. It checks the source repository, workflow path, push event, stable tag, published GitHub release and exact commit. It runs from `main`. A failed post leaves the release and website deployment alone.

## Preview before enabling

1. After the workflow reaches `main`, open **Actions → Release announcements → Run workflow**. Choose `main`.
2. Enter a published stable tag, for example `v1.0.41`. Leave **Preview only** selected. Select **all** to preview every channel without credentials.
3. Read the caption and release link in the plan summary. Download the `linkedin-<tag>` artifact from the run. It contains one PDF with three 16:9 landscape pages, each with one light-mode screenshot. The artifact is available for 14 days.

Preview sends no posts and creates no delivery records. The screenshot job builds the tagged UI, uses a temporary Django database and fake Swarm and sets both the browser and BumbleCD to light mode. It frames each panel at 800 × 450 CSS pixels and captures it at 4× resolution. The job checks the rendered theme and rejects any screenshot that isn’t 3200 × 1800 pixels. It has no social credentials. Older releases must support the same browser fixtures and routes.

## Connect destinations

Use **Settings → Secrets and variables → Actions** in the BumbleCD repository. Put tokens and webhook URLs in **Secrets**. The remaining values go in **Variables**. Only set up channels you control.

| Destination | Secrets | Variables and setup |
| --- | --- | --- |
| `linkedin` | `LINKEDIN_TOKEN` | Set `LINKEDIN_AUTHOR` to the authorized `urn:li:person:…` or `urn:li:organization:…`. The app must support [document uploads](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/documents-api) and [posting](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/posts-api) with the appropriate member or organization permission. Override `LINKEDIN_VERSION` with a supported API version in YYYYMM format if needed. Renew the [access token](https://learn.microsoft.com/en-us/linkedin/shared/authentication/programmatic-refresh-tokens) when it expires. |
| `bluesky` | `BLUESKY_APP_PASSWORD` | Set `BLUESKY_IDENTIFIER` to the account handle on bsky.social. Create an [app password](https://bsky.app/settings/app-passwords) just for this job. |
| `mastodon` | `MASTODON_TOKEN` | Set `MASTODON_SERVER` to the HTTPS origin of the account’s server. Grant [write:statuses](https://docs.joinmastodon.org/methods/statuses/). Posts are public. |
| `discord` | `DISCORD_WEBHOOK` | Copy the [incoming webhook](https://docs.discord.com/developers/resources/webhook) URL from the destination channel. Mentions are disabled. |
| `telegram` | `TELEGRAM_BOT_TOKEN` | Set `TELEGRAM_CHAT_ID` to the numeric channel ID or public `@channelname`. Give the [bot](https://core.telegram.org/bots/api#sendmessage) permission to post in that channel. |
| `discussions` | Built-in GitHub token | Enable Discussions in repository settings. Use the `announcements` category or set `DISCUSSION_CATEGORY` to the slug of another category that permits the Actions bot to post. |

Finally set the repository variable **ANNOUNCEMENT_CHANNELS** to a comma-separated list of the configured destinations. For example, to enable all six, use

```text
linkedin,bluesky,mastodon,discord,telegram,discussions
```

An absent or empty variable disables all automatic posts. Removing a channel disables live sends to that channel. Only the selected publisher receives its social secret. Changing the list does not backfill past releases.

## Choose the caption and screenshots

When merging the release PR from `testing` to `main`, optionally include these two lines in the **merge commit message**. Check the final message in GitHub's merge dialog.

```text
Announcement: You can now schedule a database backup and check its last run from the same screen.
Screenshots: dashboard,monitoring,jobs
```

Use one plain-text sentence. The workflow adds the version and release link. Keep the caption including the version to 210 characters or fewer and omit mentions and URLs. Without a sentence it uses the highlight from a merge title like `Release BumbleCD v1.0.41 with automatic swap`, or simply announces the version. Installer commands and raw commit logs stay out of the post.

Choose three different screens in order from `dashboard`, `monitoring`, `jobs`, `servers` and `catalog`. The example shows the defaults. To cover a new feature, add a named view in [the capture test](../frontend/e2e/announcement.spec.ts) and the [planner](scripts/announcement-plan.cjs). Keep all data synthetic. LinkedIn gets a single PDF. Other channels get the caption and release link. Discussions also invites upgrade feedback.

## Retry a failed post

Each tag and channel has its own concurrency group and [check run](https://docs.github.com/en/rest/checks/runs) on the released commit. The **Release announcements** job log shows the outcome. The workflow retries short rate limits and temporary failures during preparation. Each channel runs independently.

* If the provider rejected a request, fix the credentials or permissions and rerun failed announcement jobs. Alternatively run the workflow on `main` with the same tag, choose the failed channel and clear **Preview only**. A live retry needs the original successful Release run to be visible in GitHub Actions.
* If the connection dropped during publication or the receipt is missing, check the destination first. If the post exists, leave it alone. Otherwise retry only that channel and select **I verified an uncertain post is absent**. This option cannot override a confirmed success.
* If the PDF build failed, the text publishers can still run. Retry LinkedIn after correcting the capture issue. Never move a tag or rebuild a release to retry an announcement.

Delivery tracking depends on GitHub retaining the check history. Verify old destinations manually before considering historical replays. GitHub Actions generally [suppresses new workflows triggered through the built-in token](https://docs.github.com/en/actions/concepts/security/github_token), so the trigger watches completion of Release instead of the release publication event.

## Local tests

From the repository root, run `node --test .github/scripts/git-flow.test.cjs .github/scripts/announcements.test.cjs`. Publisher tests use simulated API responses. The [frontend CI job](workflows/ci.yml) runs the media test in isolation after the regular browser suite.
