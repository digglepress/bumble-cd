# Waggle

Waggle is a self-hosted deployment platform for Docker Swarm. Use its web dashboard to deploy applications from Git repositories or existing container images, provision databases with persistent storage, and manage your own cluster. Waggle organizes services into projects and environments and gives you one place to configure domains, inspect deployment and runtime logs, and back up or restore databases.

## Installation guide

This guide covers self-hosting Waggle on a Linux Docker Swarm manager, upgrading an existing installation, running an air-gapped install, and starting the local three-node development lab.

For threat model and production hardening details, also read [SECURITY.md](SECURITY.md).

---

## 1. Prerequisites & System Requirements

### Hardware
- **Minimum (control plane only):** 1 vCPU, 1 GiB RAM, 10 GiB free disk space on `/`.
- **Recommended (with builds and workloads):** 2+ vCPU, 2–4 GiB RAM, 20+ GiB free disk space.

### Supported Operating Systems
The installer (`deploy/install.sh`) supports:
- **Debian / Ubuntu:** Ubuntu, Debian, Raspberry Pi OS, Pop!_OS, Linux Mint, Zorin (`apt-get`)
- **RHEL family:** Fedora, RHEL, CentOS, Rocky Linux, AlmaLinux, Oracle Linux, Amazon Linux 2023 (`dnf` / `yum`)
- **Arch family:** Arch Linux, Manjaro, EndeavourOS, CachyOS (`pacman`)
- **Others:** Alpine Linux (`apk`), SLES / openSUSE (`zypper`)

> [!WARNING]
> **Snap-packaged Docker is not supported.** If Docker was installed via `snap`, remove it (`sudo snap remove docker`) before running the installer. `install.sh` checks for snap Docker and aborts if present.

### Firewall & Ports
- **Control plane UI:** `127.0.0.1:8000` by default (accessed via SSH tunnel or a TLS reverse proxy such as Caddy).
- **Public web traffic (when using Caddy or Traefik):** `80/tcp`, `443/tcp`.
- **Docker Swarm (between manager and worker nodes only — restrict to your private network or node IPs):**
  - `2377/tcp` — Swarm cluster management
  - `7946/tcp` and `7946/udp` — node communication
  - `4789/udp` — VXLAN overlay networks (environment networks and `paas_proxy`)

---

## 2. One-Click Install (Linux Manager)

Run all commands below as `root` or a user with `sudo`.

### Standard Install (Localhost-Bound, SSH Tunnel Access)

```bash
curl -fsSL https://github.com/digglepress/waggle/releases/latest/download/install.sh | sudo bash
```

The installer verifies the release assets, prepares Docker Swarm, and starts Waggle and Caddy. It prompts for the dashboard hostname and offers the detected server public IPv4 address as the default. If a public address cannot be detected, it offers the manager address. On an existing install it offers the saved dashboard hostname. Use `--yes` to accept the default without a prompt.

On a fresh install, leave the database prompt blank to use the local SQLite database. To use an external PostgreSQL database, enter a URL such as `postgresql://waggle:password@db.example.org:5432/waggle?sslmode=require`. Use a dedicated database and an account that can run Django migrations. Percent-encode reserved characters in the credentials. With `--yes`, pass `WAGGLE_DATABASE_URL` in the installer's environment to select PostgreSQL. Existing installs keep their configured database. Switching databases requires a separate data migration. The background job queue stays in the local data volume.

For a public certificate, point a DNS name at the manager and allow inbound TCP ports 80 and 443. Caddy may serve IP addresses with a locally issued certificate, which requires clients to trust Caddy's local CA.

Open the HTTPS dashboard address printed by the installer. Waggle redirects to **Initial setup** until the first administrator is created. Enter the setup token printed by the installer and choose the username and password in the browser. `WAGGLE_WEB_SETUP=1` enables this flow.

Change the dashboard hostname, Docker port exposure, or web container memory under **Management → Control plane**. Applying settings briefly restarts the web container. Caddy remains the public HTTPS entrypoint, and the Docker port defaults to loopback. Direct port exposure is intended for networks protected by a firewall or external proxy. Set deployment timeouts, progress logging, and automatic rollback on the same page. These deployment policy changes take effect without restarting the control plane.

Set or clear a node’s combined Docker container memory limit under **Servers → server → Docker memory limit**. This uses a systemd slice on Linux hosts with Docker and cgroup v2. A remote node needs a pinned provisioning SSH key. Drain an existing remote node before setting its first limit if it has not been prepared for memory limits. Preparing it can restart Docker. For an existing manager, refresh the installer during a maintenance window so it can prepare Docker before you set the limit. The limit applies to Docker containers on the node, including the control plane on the manager. Lowering a limit reduces the memory available for all those containers.

---

## 3. Verifying Release Signatures (Optional / Recommended)

Release images are signed with [Sigstore cosign](https://docs.sigstore.dev/). To verify an image manually:

```bash
cosign verify \
  --certificate-identity https://github.com/digglepress/waggle/.github/workflows/release.yml@refs/tags/v0.2.0 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ghcr.io/digglepress/waggle@sha256:REPLACE_WITH_DIGEST
```

To make `install.sh` and `upgrade.sh` enforce signature verification automatically, install `cosign` on the manager and set `WAGGLE_REQUIRE_SIGNATURE=1` (and `WAGGLE_COSIGN_IDENTITY` if invoking manually).

---

## 4. Source Checkout & Air-Gapped Installs

### From a Git Checkout (Builds Locally)

```bash
git clone https://github.com/digglepress/waggle.git /opt/waggle
cd /opt/waggle
sudo bash deploy/install.sh
```

Or via `--source` and `--ref` over HTTPS:

```bash
curl -fsSL https://raw.githubusercontent.com/digglepress/waggle/v0.2.0/deploy/install.sh \
  | sudo bash -s -- --source https://github.com/digglepress/waggle.git --ref v0.2.0
```

### Air-Gapped / Offline Manager

On a connected host:

```bash
docker pull ghcr.io/digglepress/waggle@sha256:REPLACE_WITH_DIGEST
docker save -o waggle-image.tar ghcr.io/digglepress/waggle@sha256:REPLACE_WITH_DIGEST
sha256sum waggle-image.tar > waggle-image.tar.sha256
```

Transfer `waggle-image.tar`, `waggle-image.tar.sha256`, and the repository (or `waggle-deploy.tar.gz`) to the manager, then run:

```bash
sudo bash deploy/install.sh \
  --image ghcr.io/digglepress/waggle@sha256:REPLACE_WITH_DIGEST \
  --offline ./waggle-image.tar
```

---

## 5. Local 3-Node Development Lab

To test Waggle locally without a Linux VPS (uses three nested privileged Docker-in-Docker containers: one 1 GiB manager + two workers):

- **Linux / macOS:**

  ```bash
  bash deploy/lab.sh
  ```

- **Windows (PowerShell with Docker Desktop in Linux-container mode):**

  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File deploy/lab.ps1
  ```

Open <http://127.0.0.1:8088/login/> as `admin` and retrieve the generated password with:

```bash
docker exec waggle-lab-manager cat /var/lib/waggle-lab/admin-password
```

### Run the live Swarm tests

Use a separate lab name and an unused loopback port. From the repository
root, run the following in Bash or Git Bash with a local Linux Docker engine.

~~~bash
export WAGGLE_LAB_NAME=waggle-qa WAGGLE_LAB_PORT=8088
export WAGGLE_LAB_DIND_IMAGE=docker:28.5.2-dind
bash deploy/lab.sh
cd frontend
npm ci
npx playwright install chromium
npm run test:lab
~~~

To narrow a diagnostic run, use `npm run test:lab -- --storage-only` for
PostgreSQL backups and restores, optionally followed by `garage` or `silo`.
Use `npm run test:lab -- --replica-failure` for a two-worker placement and
recovery test. Use `npm run test:lab -- --ops-only` for a retained volume
round trip, a multi-service Stack, shared file, staged traffic split and
promotion, and a global workload. CI runs the complete workflow.

The test checks the lab labels, Docker image, node count and loopback binding
before signing in with the generated lab administrator. It loads the test
images into the nested engines and runs Traefik on the manager's internal
loopback interface. Requests use HTTP Host headers for two test domains and
an unknown hostname. They require no public DNS or certificates.

Each run creates a project, deploys two web replicas, exercises domain updates,
restarts and stops the service, and deploys PostgreSQL on a worker. It checks
the terminal and file browser, exercises the PostgreSQL manager and restores
backups from both Garage and SILO after moving the local archives aside.
Each restore uses a new database and verifies that the original is unchanged. The lab temporarily activates the
manager so the web, worker and proxy containers can join the private overlays.
The test verifies short DNS names, isolation between environments, placement
labels, resource reservations, per-replica recovery and readiness routing.
It restores the manager's original availability on exit. A successful run leaves the
three nodes, dashboard, test records, backups and volumes available for
inspection, with the test services scaled to zero. Repeat runs consume disk
space. Use this workflow only on a dedicated local test lab.

---

### Test the resource managers and service templates

With the Python dependencies installed and a local Linux Docker engine, run
the following from the repository root. The tests use disposable containers,
random loopback ports and temporary networks. The service checks download
several large images on a cold Docker cache.

~~~bash
WAGGLE_ENGINE_TESTS=1 WAGGLE_TEMPLATE_TESTS=1 python manage.py test tests.test_resource_engines
~~~

## 6. Post-Install Checklist

### 1. Back up `/opt/waggle/deploy/.env`
`deploy/.env` contains `WAGGLE_SECRET_KEY` (and `WAGGLE_SECRET_KEYS`), which encrypts stored SSH private keys, Git credentials, and service environment variables. Back it up outside the server.

### 2. Enable Automated Database Backups
Run an on-demand database backup:

```bash
sudo bash /opt/waggle/deploy/backup.sh
```

SQLite backups are snapshots. PostgreSQL backups are custom-format archives for `pg_restore`. The bundled `pg_dump` must be at least as new as your PostgreSQL server for manual backups and the automatic pre-upgrade backup to succeed.

Or enable the systemd timer (adjust paths in [waggle-backup.service](deploy/waggle-backup.service) if your install directory differs from `/opt/waggle`):

```bash
sudo install -m 0644 /opt/waggle/deploy/waggle-backup.service /opt/waggle/deploy/waggle-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now waggle-backup.timer
```

### 3. Add Worker Nodes
1. Ensure each worker is reachable over SSH with a key in `authorized_keys` and passwordless `sudo`.
2. In Waggle, open **SSH keys → Add key** and paste the private key.
3. Open **Servers → Add server**, enter the node address, SSH user, and role (`worker`).

### 4. Deploy Application Edge Routing (Traefik)
The installer starts Traefik on a loopback port and configures Caddy to serve application domains. Point each application's DNS at the manager, add its hostname in the service's **Domains** tab, and deploy. Traefik discovers the route from Swarm labels and Caddy obtains a certificate on the first HTTPS request. Public TCP ports 80 and 443 must reach Caddy.

For an existing Caddy installation, rerun the current release installer and accept the saved dashboard hostname to enable this integration. Redeploy service routes that previously used Traefik's TLS entrypoint so they use the HTTP entrypoint behind Caddy.

For installations that use Traefik as the public edge:

```bash
# HTTP only:
docker stack deploy -c /opt/waggle/deploy/edge.yml waggle-edge

# Or with Let's Encrypt ACME TLS:
export WAGGLE_ACME_EMAIL=operator@example.org
docker stack deploy -c /opt/waggle/deploy/edge.yml -c /opt/waggle/deploy/edge-acme.yml waggle-edge
```

Then set `WAGGLE_ROUTE_TLS=1` and `WAGGLE_TRAEFIK_CERT_RESOLVER=letsencrypt` in `/opt/waggle/deploy/.env` and recreate the control plane (`docker compose --env-file /opt/waggle/deploy/.env -f /opt/waggle/deploy/docker-compose.yml up -d --no-build`).

> [!NOTE]
> If Caddy is already listening on ports `80`/`443` on the same manager host, set `WAGGLE_EDGE_HTTP_PORT` / `WAGGLE_EDGE_HTTPS_PORT` to alternate ports for Traefik or proxy app domains through Caddy.

---

## 7. Upgrading & Automatic Rollback

Owners can open **Management → Control plane** and choose **Upgrade** when a newer, published image is available. The Linux installer enables the systemd upgrade service on supported hosts. Upgrades run on the manager and continue while the web container restarts.

If you installed Waggle before this feature shipped, run the release installer once with your existing install options, including your domain and proxy options. This refreshes the deployment bundle and enables the host service for later one-click upgrades. The image-only command below does not refresh an older Compose file or install the service.

For a CLI upgrade to the latest release:

```bash
sudo bash /opt/waggle/deploy/upgrade.sh --latest
```

Or upgrade to a specific tag or pinned image digest:

```bash
sudo bash /opt/waggle/deploy/upgrade.sh --version v0.2.0
sudo bash /opt/waggle/deploy/upgrade.sh --image ghcr.io/digglepress/waggle@sha256:REPLACE_WITH_DIGEST
```

`upgrade.sh` pulls the new images with retries, backs up the configured database and `.env`, merges defaults, and recreates `web` and `worker`. If startup or readiness fails, it rolls back to the previous image and environment. The database backup is retained for recovery. For the results of a browser-triggered upgrade, run `sudo journalctl -u waggle-upgrade.service -n 80` on the manager.

---

## 8. CLI Flags & Environment Reference

### Install and manage a resource

Open **Projects → your environment → Add a resource**. Filter by category or
search for a template. **Configure** keeps the project and environment you
selected. Review the storage node before choosing **Install and deploy**.
A named volume stays on that node, and stateful resources run one replica.

- For a service using an external database, choose a compatible database in
  the same environment and enter an existing account with access to the
  selected logical database. Waggle checks the connection before deployment.
  Removing the service leaves its external database intact.
- Set a domain to enable **Open service**. Only the S3 API can be published
  for an object store. The storage manager uses the private Swarm network.
- Owners can use **Manage → Member access** to assign a managed resource.
  Other members need both assignment and the relevant role permissions.
  Review the credential permission before granting terminal or file access.
- Existing databases keep their credentials, volumes, and backup history.
  The migration does not redeploy them. For Redis, Valkey and KeyDB, enabling
  persistent access rules for an older installation requires a confirmed
  redeployment under **Manage → Users**. Dragonfly omits the ACL editor.
- In **Manage → Buckets**, choose **Use for Waggle backups** to register
  bucket-specific credentials in **Integrations → S3 connections**. Select
  the connection under **Backups** for a PostgreSQL, MySQL or MariaDB database,
  or under **Control plane** for Waggle. Enter a logical database name to
  manage its own destination, schedule and restore history. Leaving it blank
  selects the original database and its existing backups.
- Keep a copy of important backups outside the cluster. A bucket on the same
  node as the database shares its storage failure risk.

### Reuse a service with Stacks

1. On a service overview, select **Save as Stack**. Choose sections, lock
   fixed parameters and specify defaults or required inputs. Assign members
   and save the first version. Environment values are excluded by default.
   Only retain a value if every member of the Stack can read it.
2. Open **Platform → Stacks → Create services**, or choose a Stack under
   **Add a resource** to preselect the current environment. Pick a version
   and add up to 25 services. Each can target a different project and
   environment. Enter new hostnames and supply secrets for each service.
3. Review **Generate plan**. Named volumes start empty and are scoped to each
   service. Bind mounts can share host data and require confirmation. Managed
   resources get fresh credentials. For an external database, select an
   accessible compatible database in the destination environment and enter
   the credentials for an existing account.
4. Choose **Apply plan** within 15 minutes. Waggle saves the batch atomically
   and queues each deployment separately. Clear **Deploy after creation** before
   planning to save configurations only. Retry a failed deployment from the run
   page. If the version, Git commit or target changes, generate a fresh plan.

Stack access requires a member assignment and the matching role permissions,
including permissions for the underlying service operations. Owners have full
access. Editing or restoring a Stack creates a version. Existing services keep
their configuration when the Stack changes or is deleted. Removing the source
service also leaves saved versions intact. Stacks run entirely inside Waggle.

### Integrations

Open **Operate → Integrations** to manage Git accounts, container registries, and S3 backup destinations.

Under **Git integrations**, an owner can open **OAuth client settings** and register the displayed callback URL with GitHub, GitLab, or Bitbucket Cloud. Enter the client ID and secret, then select **Save and connect** to authorize the first account. To connect another account, choose **Add GitHub**, **Add GitLab**, or **Add Bitbucket**.

GitHub OAuth apps request the `repo` scope for private repositories, which also grants write access on GitHub. GitLab requests `read_api` and `read_repository`. On Bitbucket, enable **Account: Read** and **Repositories: Read** on the consumer. Use a provider account with access limited to the repositories your Waggle operators should deploy.

Client secrets, access tokens, and refresh tokens are encrypted in the database. In **Connected accounts**, **Disconnect** clears that account's saved tokens from Waggle. Reconnect the same provider account to restore access for services that reference it. Existing environment-configured clients still work until an owner saves credentials for that provider on the page.

Under **Container registries**, choose **Add registry** and enter the host, credentials, and image namespace as needed. In **New service → Git provider**, pick a connected account, a repository, a branch, and a **Build registry**. Each deploy resolves the branch to an immutable commit, pushes to the saved registry, and gives Swarm the credentials it needs to pull.

Under **S3 connections**, choose **Add S3 connection** to register a bucket. Leave the endpoint blank for Amazon S3. You can then select the connection in a database's **Backups** tab or in **Control plane** for Waggle's own backups.

Open **Docker settings** when creating or editing a service. Git services build from the repository root using `Dockerfile` by default. Set **Build directory** to build from a subdirectory, or **Dockerfile path** to use a different file relative to that directory. Both Git and registry services can override the command, entrypoint, container working directory, user, and init setting. Command and entrypoint accept quoted arguments or a JSON array. To run shell syntax explicitly, use an array such as `["sh", "-c", "echo ready && exec ./app"]`.

Set the service’s initial health check in the **Health checks** section during creation. After saving, use the service’s **Health checks** tab. Deploy the service to apply changes.

Add mounts in the **Volumes** section during creation or the service’s **Volumes** tab afterward. Named volumes retain their service-scoped names and can use a Docker volume driver. Bind mount paths must exist on every eligible Swarm node. Temporary memory mounts can have a size limit. Removing a mount edits the service configuration and leaves stored data intact.

Set runtime environment variables and attach existing Swarm secrets during creation or from **Environment Variables**. Waggle stores variable values encrypted. Swarm secrets are mounted as files in `/run/secrets`. Deploy the service after changing either setting.

### Environment networking

New environments use a dedicated, attachable Swarm overlay. Waggle creates it
on first deployment. For example, an API can use `postgres:5432` in both
Staging and Production and each resolves to the database in its own environment.
Copy the address from the environment resource list. Waggle adds `.internal`
to reserved names such as `web`, `worker` and names beginning with `waggle-`.
Existing canonical service names continue to work within the environment.

The Waggle manager's web and worker containers join private overlays for
management, probes and backups. The installer-managed Traefik container joins
an overlay when a service needs routing. Public domains still use the edge.
Services sharing an overlay can reach each other's listening ports. Use
separate environments for workloads that need separate networks.

Existing environments keep the shared network and their services keep running
after migration. To move one, first refresh the installer-managed Compose
files and containers for web, worker and the edge. The manager must accept
overlay attachments. A custom global Swarm proxy does not support automatic
private network attachment. Keep that environment shared until the standard
Compose edge is available. Review cross-environment dependencies and schedule
downtime. Stop the environment's services, open **Network & quotas**, change
the mode, confirm and save. Redeploy dependencies before their consumers.
The change leaves existing volumes and backup history in place.

### Scheduling and quotas

Under **Servers → server → Placement labels**, enter labels such as
`region=lagos, zone=a, storage=ssd`. Label changes take effect in Swarm
immediately and can reschedule running tasks. Waggle preserves system labels.

Under **Service configuration → Scheduling**, set CPU and memory reservations
per replica. A reservation tells Swarm how much capacity a replica needs.
The Docker limits cap its consumption. A reservation cannot exceed that limit.
Choose eligible node roles, require matching labels, spread replicas across
a label such as `zone`, or cap replicas per node. Spreading is a preference.
A hard cap needs enough eligible nodes and uses stop-first rolling updates.
Managed resources remain pinned to their storage node. Redeploy to apply edits.

Use **Network & quotas** to cap service count, CPU in millicores, memory
in MiB and named volume count. Leave a field blank for unlimited allocation.
Zero prevents new allocation of that resource. A CPU or memory quota requires
a matching limit on every service. Waggle multiplies limits by replica count
and charges the largest saved, queued or running allocation per service.
A smaller draft only frees running capacity after rollout or stop. Saved
services count even when stopped. Stack plans and applies check the entire
batch. The volume quota counts named mounts in service configurations.
Disk bytes, bind mounts and volumes retained after removal are outside this quota.

Owners have access by default. Grant **Manage environment policies** or
**Manage node labels** and the relevant project or server view permission
to delegate these settings.

### One-off and scheduled jobs

Open **Jobs** on a Git or Docker image service. Choose **New job**, enter a
unique name, a timeout in seconds and a shell command, then save it. Leave
the schedule empty to run it manually. Use **Run now** to start a run, or
enter a five-field cron schedule in UTC. For example, `0 6 * * 1-5` runs at
06:00 UTC from Monday through Friday. The fields are minute, hour, day of
month, month and day of week. Use numeric values, lists, ranges and steps
such as `*/15 * * * *`. Use 0 or 7 for Sunday. When both day fields are
restricted, either match triggers a run.

* A job starts one Swarm task with `/bin/sh -c`. The image must include
  a shell. It uses the running image reference and the last successful
  deployment's environment, user, working directory, placement, resource
  limits and network. It has no service mounts, public routes, discovery
  aliases or published ports. Draft changes take effect after deployment.
  A job can still modify databases and other resources reachable with the
  deployed credentials.
* Saving or resuming a schedule activates it from the next matching UTC minute.
  Pause stops future scheduled runs. Manual runs are still available.
  The worker skips overlapping runs, stopped services, deployments in
  progress and runs that exceed quotas. Each active job counts as one service
  and one replica's CPU and memory until cleanup. Missed minutes are not
  replayed when the worker comes back. Queued runs expire after five minutes.
* The worker checks progress about every five seconds. The timeout covers
  startup and execution, and is enforced while the worker and Swarm manager
  are reachable. Cancellation and timeout remove the job. Neither reverses
  earlier changes. Waggle does not automatically retry a failed command.
  Check its effects before rerunning it. Finish or cancel all active jobs
  before deleting their parent service.
* **Run history** shows active runs and up to 50 recent results. Finished
  runs are retained for 14 days, including after deleting a job definition.
  **View output** shows the submitted command and up to the last 200 log
  lines (32,768 characters). Commands and output are encrypted in Waggle's
  database. Avoid embedding or printing secrets. They can appear in Docker
  metadata and logs or be read by authorized operators.
* Staff need **View services**, **Use service terminal** and **Manage jobs**.
  Scheduled runs use the last editor or the operator who resumed the schedule.
  The controller checks access again during execution. Revoking access
  stops future dispatch and requests cleanup of active jobs.

Run `npm run test:lab -- --jobs-only` in `frontend/` against a disposable
three-node lab to check job output, failure, cancellation, scheduling and
cleanup while the serving task stays in place.

### Monitoring and replica scaling

Open **Monitoring** in the sidebar to check CPU, memory, root filesystem use,
node availability and unreserved scheduling capacity. A service's **Monitoring**
tab shows CPU and memory by replica, traffic through the edge, network rates
and recent health, replica and scaling events. Choose the last 15 minutes,
hour or six hours. The worker samples about every 30 seconds and prunes
samples older than six hours hourly. Missing readings appear as gaps.

* The worker reads host CPU and memory from Linux and root disk use from
  the filesystem visible to the collector. Containers sharing a kernel or disk
  may report the same host totals. Network rates cover measured Waggle
  containers. CPU for a service is in millicores (1,000 m is one core).
* Remote sampling uses the same pinned SSH access as probes. Refresh the
  restricted SSH guard on lab workers. No monitoring agent is required.
* For HTTP statistics, refresh the installer-managed Traefik Compose
  configuration. The worker reads the [Traefik service metrics](https://doc.traefik.io/traefik/reference/install-configuration/observability/metrics/)
  on loopback inside the edge container. No metrics port is published.
  Request rate, mean response time and the share of HTTP 5xx responses
  are computed from successive samples. Idle routes have no response time.
* Cluster monitoring requires server view access. Service monitoring uses
  service view access and the same managed resource assignments as the overview.

**Scaling** is available on stateless Git and Docker image services with no
mounts. Use automatic recovery and a running deployment. Owners can delegate
the **Manage scaling** permission separately. Existing services remain manual.

1. Set CPU and/or memory limits in the service configuration and deploy them.
2. In **Scaling**, choose **Automatic**, set minimum and maximum replicas
   and enter a target percentage for at least one deployed limit.
3. Save the policy. Review the current target, readings and scaling history.
   For example, a 70% CPU target on a 500 m limit means 350 m per replica.

Waggle uses the higher demand from CPU and memory. It compares average
usage per replica with the selected targets and ignores fluctuations within
10%. The default increase is at most two replicas per change, with at least
30 seconds between changes. Downscaling removes one replica after five
minutes of sustained lower demand by default. Explicit bounds take priority.
Quotas are checked before reserving capacity. A decrease frees the previous
allocation only after Swarm confirms convergence.

Scaling waits for a healthy, converged deployment and recent readings from
every running replica. Recovery pauses, stopped services, incompatible
deployments and missing metrics suspend automatic scaling. To turn it off,
select **Manual** and save a replica count. This changes the running target.
The next deployment starts from its saved replica count. An enabled automatic
policy resumes once that deployment is healthy and fresh readings arrive.
Stack definitions and deployment snapshots are unchanged.

Run `npm run test:lab -- --scaling-only` in `frontend/` against a disposable
three-node lab to exercise monitoring, scale-up, routing and stabilization.

### Service recovery and advanced health checks

The Waggle worker checks the cluster every 15 seconds. It compares each service
with its **last successful deployment**. Editing a service or a Stack leaves the
running configuration alone until you deploy. Docker Swarm continues to schedule
tasks and replace crashed containers.

Choose a **Recovery policy** on the service overview. Owners can delegate this
setting with the `services.reconcile` permission. Resource assignments still apply.

| Policy | Behaviour |
| --- | --- |
| Automatic | Restore replica counts, CPU and memory limits, configured reservations and Waggle routing labels. Report changed placement for operator review. Replace a replica after repeated startup or liveness failures. Default for new services. |
| Monitor only | Report drift and probe results without modifying the Swarm service. Default for services present at upgrade. |
| Paused | Suspend drift recovery. Configured probes still protect routed traffic. |

Waggle respects stopped services, zero replicas, maintenance and active rollouts.
It recreates a missing service only when the applied image is pinned by digest,
there are no mounts or managed resources, and all nodes are available. Unexpected
ownership, image or revision changes require review. Automatic repairs back off
for 30, 60 and 120 seconds. After three unsuccessful attempts, resolve the cause
and use **Retry recovery**. Errors go to the configured notification webhook.

The service overview shows recent events and probe states. **Cluster → Cluster
events** also shows node changes and manager connectivity. Events are retained
for 14 days. A deployment left queued for five minutes can be requeued. Waggle
marks an interrupted running job failed only after its worker lock is free.

Each advanced check supports **HTTP**, **HTTPS**, **TCP** or **Command**, with
its own delay, interval, timeout and consecutive pass/fail thresholds.

| Check | Effect |
| --- | --- |
| Startup | Gates traffic and the other probes until the task starts successfully. Runs once per task until it passes. |
| Readiness | Removes unready replicas from Waggle's public routes, then adds them back when ready. Private Swarm DNS clients bypass this filter. |
| Liveness | In Automatic mode requests replacement of the failed replica only. |

Startup or liveness takes over from the Docker image or custom health check.
Readiness alone leaves Docker health checks in place. Deployments wait for all
configured checks and follow the control plane's automatic rollback setting.
Allow enough convergence time for startup and consecutive successes.

Network checks target the replica on the proxy overlay. HTTP status 200–399
passes. The optional Host is used for the HTTP header and HTTPS certificate
verification. Commands run inside the replica and need `/bin/sh` and `timeout`.
Remote commands and replacement require a worker with pinned SSH access.
Use commands without embedded credentials.

**Upgrades.** Apply the updated worker and Traefik Compose definitions before
enabling startup or readiness on a routed service. Both must share the
`waggle-routes` volume on the same manager, mounted read-only for Traefik at
`/etc/traefik/dynamic`. The worker uses `WAGGLE_READINESS_DIR=/run/waggle-routes`.
The standard installer configures this. A multi-manager edge needs a shared
directory across all ingress nodes. If the worker is offline, Traefik retains
its last published targets. Refresh any separately installed restricted SSH
guard from `apps/deployments/terminal-guard.sh` to support probes.

### Global workloads and deployment order

Choose **Global workload** before the first deployment to run one task on each
eligible Swarm node. Placement rules still apply. Global workloads cannot use a
per-node replica cap or a fixed CPU or memory quota for the environment. Stopping
one removes its Swarm service and keeps the Waggle configuration. Deploy to
resume. **Recreate on deploy** stops all old replicas before starting new ones.
Expect downtime when using this option.

### Operations for Owners

Open **Operations** in the sidebar. These tools are restricted to Owners in
both the dashboard and `/api/ui/v1/operations/`. Apply the database migrations
and restart the web and worker processes together on upgrade. Existing services
start in monitor-only mode and keep their current networks until explicitly
changed.

#### Shared values

Create a configuration value or secret at installation, project or environment
scope. Bind it explicitly to a Git or Docker image service using an environment
key or a file path under `/run/secrets/`. Prefer a file for credentials. Processes
with access to the container can read its environment and mounted files. Grant
service editing, jobs and terminal access accordingly.

Values and deployment snapshots are encrypted in Waggle's database. Each
deployment pins a version. Rotation or restoration creates a new version.
Choose whether to deploy affected services immediately. Removing a reference
takes effect on the next deployment. Earlier deployment snapshots and Swarm
secret versions can still be needed for rollback. Revoke retired credentials
at the issuing system.

#### Volumes

Create a retained volume on a ready node. Attach it at an unused absolute
path on a stopped, single-replica application, then deploy. Waggle pins the
service to the volume's node and verifies the volume identity before deployment.
Removing the application preserves the retained volume. Volumes managed by
database templates keep their existing backup and restore workflow.

Use **Measure usage** for disk usage. Stop writers before snapshot, detach or migration.
Snapshots are compressed file archives in `WAGGLE_DATA_DIR/volume-archives`.
Protect this directory as application data, budget space for copies and back
it up separately. Restore verifies the archive checksum and creates a fresh
volume. A move copies the data to the selected node, keeps the original under
a separate name and requires a fresh deployment. Detach additional volumes
before moving. Remote nodes require a pinned administrative SSH connection.
The helper runs `alpine:3.22` on the selected node.

The default driver is `local`. Operators can allow installed Docker volume
plugins with `WAGGLE_VOLUME_DRIVERS` (comma separated) or define profiles
through `WAGGLE_VOLUME_PROFILES`. For example, the following NFS profile
requires storage that provisions a distinct export directory for each
generated volume name. Configure the same profiles on all managers.

~~~dotenv
WAGGLE_VOLUME_PROFILES='{"team-nfs":{"driver":"local","options":{"type":"nfs","o":"addr=192.0.2.12,rw","device":":/team/{volume}"}}}'
~~~

#### Stack plans and Git sync

Under **Stack plans**, select one environment, paste a manifest and generate
a plan. Check the target, operations, images, replica counts and domains
before applying. This workflow coexists with reusable single-service Stacks.

~~~yaml
apiVersion: waggle.io/v1
kind: Stack
metadata:
  name: storefront
services:
  web:
    image: nginx:alpine
    replicas: 2
    port: 80
    resources: {cpu: 250m, memory: 64Mi}
    health:
      readiness: {path: /}
    autoscaling: {minReplicas: 1, maxReplicas: 4, targetCPU: 70}
    environment:
      REGION: "east"
  worker:
    image: alpine:3.22
    command: ["sleep", "86400"]
~~~

Swarm images require a matching registry connection. Set `registry` to its
numeric ID when more than one connection matches. Use `domains` for a list
of hostnames. Managed databases use a template and a ready Swarm node ID,
for example `cache: {template: redis, node: "your-node-id"}`. Database
credentials are generated on installation. The node and engine stay fixed.
Grant shared values separately. Keep credentials out of Git.

A manifest supports 1–25 services and up to 64 KiB of YAML. Duplicate keys,
tags, aliases, anchors and expression interpolation are rejected. Stack names
are unique per environment. Waggle rejects adoption of unrelated services
and retains services omitted from an update. Plans expire after 24 hours.
Only the latest plan can be approved. Swarm deployments are queued after the
configuration transaction commits. Follow each deployment link for results.

For Git sync, put `waggle.yaml` at the repository root. Connect the branch,
environment and matching Stack name. The controller checks the branch every
minute and verifies the commit again at approval. Approval is required by
default. Enabling automatic deployment gives writers on the selected branch
control over these workloads. Disconnecting leaves deployed services in place.

#### Staged deployments

Save the new configuration of a running, stateless Git or image service.
Keep its port, network and root domains unchanged. Use replicated mode without
mounts, automatic scaling or command probes. Reserve enough capacity for both
versions. Use the Compose edge with the private metrics endpoint and file
provider enabled.

Start a candidate with zero public traffic. Waggle checks the revision using
the configured probes or a TCP probe on the service port. Promote directly
for blue-green deployment or choose 5%, 10%, 25%, 50% or 100% for a canary.
Promotion is manual. While staging, a failed health check, loss of required
traffic metrics or a 5xx rate at or above the threshold (default 5% after
at least 10 requests) withdraws the candidate. **Abort** also returns traffic
to the stable service. Promotion temporarily directs traffic to the candidate
while the primary service rolls out. Review the deployment log if it fails.

#### Optional high-availability configuration

The default remains one control plane with SQLite and a local queue.
[deploy/ha.yml](deploy/ha.yml) is an opt-in Compose overlay for operators who
already have a redundant Swarm manager group, PostgreSQL, persistent Redis,
a shared filesystem, and a load balancer with managed TLS. It does not
provision these dependencies or migrate an existing SQLite database.

1. Back up the database, data directory and secret key. Provision the external
   Docker volume `waggle-ha-data` on each manager backed by the same writable
   filesystem with coherent reads and atomic rename. Keep `waggle-routes`
   local to each manager. Use the same application version and secret key.
2. Configure `WAGGLE_DATABASE_URL` for PostgreSQL, `WAGGLE_REDIS_URL` for the
   shared broker and `WAGGLE_SHARED_DATA=1` on every manager. The overlay sets
   `WAGGLE_HA=1`. Use a session-preserving PostgreSQL connection for advisory
   locks. Run migrations and collect static files once on the primary before
   bringing up replicas. Keep the HA overlay enabled for upgrades. The single-host
   upgrade agent does not manage this topology. From the deploy directory with the release image
   available, run the first command on one manager and the second on each.

~~~bash
docker compose -f docker-compose.yml -f ha.yml run --rm --no-deps -e WAGGLE_SKIP_MIGRATE=0 web true
docker compose -f docker-compose.yml -f ha.yml up -d --no-build
~~~

3. Start the Compose edge on each manager, check `/readyz`, and verify an
   application route on every ingress before sending traffic. Every worker
   maintains local overlay membership and mirrors shared routes to its local
   Traefik volume. A PostgreSQL session lock elects one controller. Standbys
   retry every ten seconds. Worker tasks share the Redis queue. Test leader
   handover and database, broker, filesystem and ingress failure in staging.
   HTTP metrics currently cover the elected controller's local edge. Use a
   single active ingress for traffic-based decisions until metrics from all
   ingress nodes are aggregated.

#### Optional Kubernetes target

Set `WAGGLE_KUBE_API` to an HTTPS Kubernetes API endpoint and
`WAGGLE_KUBE_NAMESPACE` to a dedicated, existing namespace. Mount the
service account token and CA certificate read-only at `WAGGLE_KUBE_TOKEN_FILE`
and `WAGGLE_KUBE_CA_FILE`. The account needs get, create and patch for
Secrets, Services and Deployments in that namespace. Configure pull access
and namespace quotas on the cluster.

Select **Kubernetes** when generating a new Stack plan. This initial target
supports internal image services, resource limits, probes and environment
variables. It performs server-side dry runs, checks ownership and updates
objects with a resource version precondition. Apply reports API acceptance.
Check pod readiness in the target cluster. Kubernetes writes are sequential,
so review any partial result before retrying. Removed entries are retained.
Git sync, managed databases, volume management, public routes, autoscaling
and service lifecycle controls remain Swarm features.

To exercise the Kubernetes API locally, run
`WAGGLE_TEST_K3S=1 python manage.py test tests.test_kubernetes_live` with a
local Docker engine. This starts a disposable agentless K3s container, tests
creation and updates with a namespace-scoped account and removes the container.
It does not use your kubeconfig or start application pods.

### `deploy/install.sh` Flags

| Flag | Description |
| --- | --- |
| `--version TAG` | Installs a specific GitHub release tag (e.g. `v0.2.0`) instead of `latest`. |
| `--repo OWNER/REPO` | GitHub repository for release downloads (default `digglepress/waggle`). |
| `--image REF` | Digest-pinned container image (`repo@sha256:...`). |
| `--offline TARBALL` | Loads image from an offline `.tar` archive (requires `--image`). |
| `--source URL` | Clones a trusted HTTPS Git repository instead of downloading a release bundle. |
| `--ref REF` | Git tag or branch to clone (requires `--source`). |

### Key Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `WAGGLE_INSTALL_DIR` | `/opt/waggle` | Target directory for piped/source installs |
| `WAGGLE_REPO` | `digglepress/waggle` | GitHub repository for release assets |
| `WAGGLE_HTTP_PORT` | `127.0.0.1:8000` | Published host address/port for the control plane |
| `WAGGLE_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated allowed HTTP `Host` headers (`*` is rejected in prod) |
| `WAGGLE_SECURE_COOKIES` | `1` for installer-managed Caddy | Sets `Secure` on session and CSRF cookies |
| `WAGGLE_WEB_SETUP` | `1` | Enable `/setup/` while zero users exist |
| `WAGGLE_SWARM_ADVERTISE_ADDR` | auto-detected default route | IP address advertised to joining Swarm workers |
| `WAGGLE_DOCKER_POOL_BASE` | unset | Optional Docker `default-address-pools` CIDR base |
| `WAGGLE_DOCKER_POOL_SIZE` | `24` | Optional Docker `default-address-pools` prefix length (`16`–`28`) |
| `WAGGLE_FORCE_DOCKER_RESTART` | `0` | Set `1` to apply `daemon.json` changes even while containers run |
| `WAGGLE_SWARM_FIREWALL_CIDRS` | Private IPv4 ranges | Space-separated IPv4 CIDRs allowed to reach Swarm ports on the manager and added nodes |

The installer allows inbound TCP 80 and 443 in supported host firewalls and checks the HTTPS readiness endpoint. Point the domain at the manager and allow those ports in the cloud firewall. For node joins, allow TCP 2377, TCP/UDP 7946, and UDP 4789 between Swarm hosts in the cloud firewall.
| `WAGGLE_REQUIRE_SIGNATURE` | `0` | Set `1` to require `cosign` verification during install/upgrade |

---

## 9. Troubleshooting

- **Installer fails mid-run:** Check the timestamped log file under `/opt/waggle/logs/install-*.log` (the last 20 lines are printed automatically on failure).
- **Control plane logs:**
  ```bash
  docker compose --env-file /opt/waggle/deploy/.env -f /opt/waggle/deploy/docker-compose.yml logs -f web worker
  ```
- **Health / readiness check:**
  ```bash
  curl -fsS -H 'Host: localhost' -H 'X-Forwarded-Proto: https' http://127.0.0.1:8000/readyz
  ```
- **`DisallowedHost` error when opening by IP or hostname:** Add the exact hostname or IP to `WAGGLE_ALLOWED_HOSTS` in `/opt/waggle/deploy/.env` and recreate the containers:
  ```bash
  docker compose --env-file /opt/waggle/deploy/.env -f /opt/waggle/deploy/docker-compose.yml up -d --no-build
  ```
- **Local Swarm node missing from Servers UI:** Re-run cluster reconciliation:
  ```bash
  docker compose --env-file /opt/waggle/deploy/.env -f /opt/waggle/deploy/docker-compose.yml exec -T web python manage.py sync_cluster
  ```

### React dashboard

Release images include the React dashboard and use it by default. For local
development, run `npm ci` and `npm run build` in `frontend/` before starting
Django. Django serves the Vite bundle through staticfiles. React is the only
supported dashboard and management UI; the old Django page
templates are no longer shipped. Keep the compiled Vite bundle available when
starting Django.

React covers database backups, runtime
variables and volumes, Git and registry integrations, server onboarding,
terminal and file access, deployment history, health checks, logs, service
creation and configuration, domain routing, and administrative screens.
React Router defines the page hierarchy in `frontend/src/app/router.tsx`.
Django serves the initial HTML and provides session and resource metadata
at the same URL for subsequent navigation. Direct links and reloads use the
same access checks. Use React Router links, navigation and search parameters
for internal destinations. React renders setup, sign-in and password changes.
Django handles sessions, CSRF checks, OAuth callbacks, streams and downloads.

Feature code imports branded components from `@/ui`, keeps Zod contracts near
the relevant feature or shared API client, and uses Zustand for shared UI
preferences. Browser API requests use the Django session and masked CSRF token.
Automation continues to use bearer tokens on `/api/v1/`.

Use `npm run lint`, `npm test`, and `npm run build` for frontend checks.
Run `npx playwright install chromium` and `npm run test:e2e` with the Django
virtual environment active for browser tests. They use the fake orchestrator
and two temporary databases, one for initial setup and one for an existing
workspace. Set `WAGGLE_BROWSER_CHANNEL=chrome` to use an
installed Chrome browser. Run `npm run test:coverage` for component and unit
coverage. From the repository root, run `python manage.py test tests` after
building the frontend for Django and API tests. The live Swarm tests above
run separately from these isolated suites.
