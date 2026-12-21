# BumbleCD public website

This is the standalone landing page and documentation service. The dashboard image excludes this directory. The static site uses Docusaurus, React, TypeScript, branded Mantine components and a local Pagefind index. Readers do not need a dashboard account. The website container serves files on port 8080 without a database, host mounts or manager credentials.

## Develop and check

Use Node 24 and npm from this directory.

```bash
npm ci
npx playwright install chromium
npm start
```

Edit the MDX files in `docs/` and `cluster/` and restart the dev server to regenerate the guides. Component and stylesheet edits use hot reload. For the full search experience, build and serve the generated output.

```bash
npm run typecheck
npm run build
npm test
npm run test:e2e
npm run serve -- --host 127.0.0.1 --port 4178
```

Use `SITE_URL=https://docs.example.org` during a production build, replacing the example with the public origin. The website owns the root path. The landing page is at `/`, stable guides at `/docs/` and development guides at `/docs/preview/`. Press Ctrl K or Command K to search the current channel. The build checks internal links and anchors. Browser tests cover both layouts, version navigation, search, zoom, copy and automated accessibility checks.

## Edit and version guides

- Add the page slug to `content.json`. Give each file one leading `# Heading`. Use logical links such as `/docs/first-service/`. The generator adjusts them to the current channel. Use `{ref}` in source links for the selected Git ref.
- `scripts/prepare.mjs` generates ignored files under `.content/`. Keep documentation for upcoming cluster features in `cluster/`. The default stable version is v1.0.39, the last Waggle release. Its paths, commands, signer identity and full-page images are historical. Check any shared instructions against that tag before changing them.
- For later releases, CI sets `STABLE_TAG` and `STABLE_ROOT` to a published tag and a separate checkout of its exact commit. Navigation, guides and full-size screenshots come from that checkout. Preview uses the verified development tree. Locally, set `STABLE_TAG` to a newer tag and `STABLE_ROOT` to that checkout to rehearse a promotion. With only a newer tag set, both channels read the local tree.
- The React dashboard and website share `static/bumblecd.png`. Use the compact cloud and arrow at favicon sizes. Keep edits to the branded Mantine interface in `src/ui.tsx`.

### Refresh screenshots

Use a trusted local checkout with the Python dependencies installed. Build its React dashboard first. Install Playwright Chromium for the frontend. From the repository root with the virtual environment active, run the following.

```bash
(cd frontend && npm ci && npm run build && npx playwright install chromium)
node website/scripts/capture.mjs . preview
```

For the historical set, build the v1.0.39 checkout separately and pass its path followed by `v1.0.39`. Use `PYTHON` to select a different interpreter. The capture runner starts a loopback-only Django server with a fresh temporary database, a random demo login, a fake Swarm and sample data. It closes the server afterwards. Review all images for incorrect or private data before committing. Preview images also serve the repository README. Add them to MDX using `<Shot name="dashboard" alt="Description of this view" />`. Keep full-page PNGs in both themes.

## Run the static image

Build the website before the image. Its build context includes only the output directory and server configuration. The unprivileged Nginx Alpine Slim image serves full-resolution screenshots. When stable and preview screenshots match, the image stores one copy and preserves both URLs.

```bash
npm run build
docker build -t bumblecd-site .
docker run --rm -p 127.0.0.1:4180:8080 bumblecd-site
```

In another terminal, run `TEST_SITE_URL=http://127.0.0.1:4180 npm run test:e2e`. Check `/healthz`, a nested guide URL, a missing path (HTTP 404) and search.

## Publish to Docker Hub

The **Public website** workflow on `main` builds once after successful development checks or a release. It runs the browser tests against the container and verifies both source commits again. After publishing to GHCR, it pushes the same image to Docker Hub with the workflow run ID and `latest` tags.

1. Set the GitHub Actions repository variable `SITE_URL` to the public HTTPS origin to enable website publishing.
2. Create a `bumblecd-website` repository on Docker Hub. For an organization, set the Actions variable `DOCKERHUB_NAMESPACE` to its name. The default namespace is the login username.
3. Set the Actions secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`. Use a Docker Hub access token with permission to push to that repository.

Pull with `docker pull <namespace>/bumblecd-website:latest`. Use the run ID in place of `latest` to fetch a specific build. Leaving both secrets unset keeps GHCR publication working on its own. Supplying just one fails the Docker Hub step.

## Host the website in BumbleCD

The site publisher is opt-in. It requires the workflow on the repository's default branch, a real domain, a BumbleCD manager with the `publish_website` command and a dedicated Docker image service. Existing installations continue to run unchanged.

1. Set the repository Actions variable `SITE_URL` to the final HTTPS origin. Leave it unset to disable publication. Ensure Actions can write the website package in GHCR. The next successful development CI run or published release triggers the website workflow.
2. Inspect **Public website**. The workflow accepts only successful push runs from this repository. It verifies the current development commit and latest published release, rebuilds the two channels and runs tests against the image. A release can use its own checked tree for Preview while development CI is pending. It checks the source commits again before pushing the run ID and `live` tags. A PR or a main branch push alone cannot publish the website.
3. Use a public package or grant read access to both the manager's Docker client and the BumbleCD GHCR registry connection. In an environment select **Add a resource → Docker image**. Use `ghcr.io/digglepress/bumblecd-website:live`, port `8080`, one replica and health command `wget -qO- http://127.0.0.1:8080/healthz`. The published image targets Linux amd64. Enable automatic rollback under **Control plane**.
4. Point the website DNS to the manager and add the hostname under **Domains**. Verify the HTTPS address, a direct guide URL and the certificate. Record the numeric service ID from the dashboard URL.
5. Install the optional poller on the Linux manager. Run the following from this directory in a reviewed checkout. Replace `42` and the installation path. Reuse the actual directory, including `/opt/waggle` after a migration if applicable.

```bash
sudo install -m 0755 deploy/publish.sh /usr/local/sbin/bumblecd-website
sudo install -m 0644 deploy/bumblecd-website.{service,timer} /etc/systemd/system/
printf '%s\n' WEBSITE_SERVICE_ID=42 BUMBLECD_INSTALL_DIR=/opt/bumblecd | sudo tee /etc/bumblecd-website.conf
sudo systemctl daemon-reload
sudo systemctl enable --now bumblecd-website.timer
sudo systemctl start bumblecd-website.service
sudo journalctl -u bumblecd-website.service -n 30
```

The manager resolves the live image every five minutes. Only the opted-in GHCR service can receive the new digest. Deployments use the existing queue, audit log, health checks and rollback policy. The command skips a stopped service and will not repeatedly retry a failed digest. It pins the deployment snapshot and keeps the configured source on `:live`. The first poll creates a pinned revision even if you already deployed the floating tag. No API token is stored in GitHub.

## Recovery

Stop the timer with `sudo systemctl disable --now bumblecd-website.timer` before manual intervention. Inspect the deployment log. If necessary, roll back to a previous successful digest from deployment history. Alternatively deploy the matching run ID tag. Check the public landing page, installation guide and search. For a corrected image, restore the exact `:live` source and restart the timer after the next successful workflow. To revoke automation leave the timer off and unset the repository variable. Neither step deletes the service.
