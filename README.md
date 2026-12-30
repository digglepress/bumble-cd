# BumbleCD

BumbleCD is a self-hosted deployment platform for Docker Swarm. Deploy a Git repository or container image, give it an HTTPS domain, and manage its databases, storage and backups from one dashboard. Start with a single Linux server and add workers as your workloads grow.

**Get started** · [Install BumbleCD](#install-bumblecd) · [Deploy your first service](#deploy-your-first-service) · [Try the local lab](#three-node-swarm-lab) · [Website and documentation](website/README.md)

**Deploy** · [Git and Docker](#applications) · [Domains](#domains-and-https) · [Databases and storage](#databases-and-object-storage) · [Preconfigured services](#preconfigured-services) · [Stacks](#stacks)

**Operate** · [Backups and restores](#backups-and-restores) · [Team and servers](#administration) · [Upgrades](#control-plane-and-upgrades) · [Cluster operations](#cluster-operations) · [Troubleshooting](#troubleshooting)

**Reference** · [Installer settings](#installation-reference) · [Automation API](#automation-api) · [Local development](#local-development) · [Release history](CHANGELOG.md)

This guide follows the current branch. The v1.0.39 release and earlier versions use the Waggle name. The BumbleCD installer, paths and image names below apply starting with the first rebranded release. The [release installer](https://github.com/digglepress/bumble-cd/releases/latest) installs the latest published version. Features added since v1.0.39 are marked in [Cluster operations](#cluster-operations).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/screenshots/dashboard-dark.png">
  <img src=".github/screenshots/dashboard-light.png" alt="BumbleCD dashboard showing three ready nodes, four running services, recent projects and deployment history">
</picture>

*Screenshots use sample data from a local development build. The v0.2.0 badge is the default for untagged builds.*

## Install BumbleCD

### Prepare the manager

Use a Linux server with root or sudo access. A fresh Ubuntu or Debian host is the simplest starting point. The installer can prepare Docker and initialize Swarm, or use a host that is already a Swarm manager. It rejects Snap Docker and a host joined as a worker.

| Capacity | CPU | RAM | Free disk |
| --- | --- | --- | --- |
| Control plane only | 1 vCPU | 1 GiB | 10 GiB |
| Starting point for builds and workloads | 2+ vCPU | 2–4 GiB | 20+ GiB |

Budget separately for application memory, image layers, database growth and backups. A 1 GiB manager can offload workloads to other nodes.

On a 1 GiB manager, the installer creates a private 1 GiB `/swapfile`, activates it immediately and adds it to `/etc/fstab` for future boots. It recognizes 896–1024 MiB of reported RAM to allow for memory reserved by Linux. It leaves existing swap and boot entries alone. If the root filesystem has less than 2 GiB free or swap setup fails, the installer warns and continues. Run `swapon --show` to check active swap.

1. Point a DNS name such as `bumblecd.example.org` at the manager's public IP. Reserve a different hostname for each application.
2. Check both the cloud firewall and the host firewall. Keep SSH restricted to trusted administrators and the provisioning manager.
3. On an existing server, back up Docker and Caddy settings first. The installer can update Docker settings, host firewall rules and `/etc/caddy/Caddyfile`. Allow a maintenance window if Docker needs to restart.

| Traffic | Ports | Who needs access |
| --- | --- | --- |
| Dashboard and application HTTPS, certificate issuance | TCP 80 and 443 | Web clients and certificate authorities |
| Swarm management | TCP 2377 | Swarm nodes to managers |
| Node discovery and overlay traffic | TCP and UDP 7946, UDP 4789 | Swarm nodes on a trusted network only |
| Dashboard and application proxy upstreams | TCP 8000 and 18080 | Loopback on the manager by default |

BumbleCD is for a trusted team. The control plane has access to the manager's Docker socket. Treat that access as root on the host. Read the [threat model](SECURITY.md#threat-model) before inviting operators.

### Install the latest release

Run this on the manager in an interactive terminal.

```bash
curl -fsSL https://github.com/digglepress/bumble-cd/releases/latest/download/install.sh | sudo bash
```

The installer downloads the release bundle and digest-pinned image, prepares Swarm, and starts the dashboard, background worker and application proxy. The standard installation lives in `/opt/bumblecd`.

| Prompt | What to enter |
| --- | --- |
| Dashboard hostname or IPv4 address | Enter `bumblecd.example.org` without a scheme, port or path. Press Enter to accept the detected public IPv4 or manager address. A DNS name is preferable for publicly trusted HTTPS. |
| External PostgreSQL URL | Press Enter for local SQLite. For external storage, use a dedicated database and an account that can run migrations, e.g. `postgresql://bumblecd:password@db.example.org:5432/bumblecd?sslmode=require`. Percent-encode reserved characters in credentials. |

Open the printed HTTPS address. At **Initial setup** (`/setup/`), enter the setup token from the terminal and create the first **Owner**. The setup page closes once the account exists. If HTTPS is pending, check DNS and the [edge checks](#troubleshooting) before entering credentials. An IP address may use a certificate issued by Caddy's local CA.

**Keep a recovery copy of `/opt/bumblecd/deploy/.env` outside the server.** It contains the key used to decrypt saved credentials and environment variables. A database backup alone cannot recover them.

### How the pieces fit together

| Term | What it means |
| --- | --- |
| Project | A group of related services. New projects start with Production, Staging and Testing. |
| Environment | A deployment target within a project. A service name must be unique within its environment. |
| Service | A saved configuration for an application, database, object store or preconfigured service. |
| Deployment | One attempt to apply a service configuration. Its log shows the build, image pull and rollout. |
| Replica | One running copy of a service. Swarm schedules replicas on eligible nodes. |
| Stack | A versioned template you can use to create independent services. |

The manager runs Django and the React dashboard in `web`. The `worker` processes deployments and scheduled work. Swarm runs your workloads. Caddy terminates HTTPS, sends dashboard requests to `web` and sends application requests to Traefik. Traefik routes requests to the selected service.

## Deploy your first service

This example runs a public Nginx image. You need one ready, active Swarm node. A single active manager is enough for this example.

1. Open **Integrations → Container registries → Add registry**. Name it **Docker Hub**, set the host to `docker.io` and leave both credentials blank for public pulls. Reuse an existing connection if you already have one.
2. Select **New project**, name it `Storefront`, then open **Staging → Add a resource**.
3. Under **Applications**, choose **Docker image → Configure**. Enter the following settings.

   | Field | Value |
   | --- | --- |
   | Service name | `storefront-web` |
   | Source connection | Docker Hub |
   | Image reference | `nginx:alpine` |
   | Port | `80` |
   | Replicas | `1` |

4. Choose **Save service**, then **Deploy this service**. Open **All deployments** and wait for **Deployed**. Check the service overview for one running replica. Saving a regular application stores its configuration. Deploying starts the workload.
5. To publish it, point `shop.example.org` at the manager, substituting a hostname you control. Open **Domains**, add that hostname and wait for the resulting deployment. Open the HTTPS link. You should see the Nginx welcome page.

The port is where the application listens **inside the container**. You do not have to publish that port on the host. Leave **Domains** empty for a private service.

Open **Staging** to check which services are reachable from the web. In this example, two hostnames route to `storefront-web`. PostgreSQL and Redis are only reachable on the private network.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/screenshots/environment-dark.png">
  <img src=".github/screenshots/environment-light.png" alt="Storefront staging environment showing the two web routes, private database addresses and running replica counts">
</picture>

## Applications

### Deploy from Git

1. As an Owner, go to **Integrations → Git integrations → OAuth client settings**. Register the displayed callback URL with the provider. Enter the client ID and secret, then choose **Save and connect**.
2. Under **Container registries**, configure a registry the builder can push to and the nodes can pull from. Supply a writable image namespace if required. An anonymous Docker Hub connection works for the first example but cannot push a build.
3. In your environment, choose **Add a resource → Git repository**. Choose **Source connection**, then **Repository**, then **Git branch**. The lists load in sequence. Choose **Load more** at the end of a list for the next page.
4. Keep **Revision** at `HEAD` to follow the selected branch. BumbleCD resolves the commit when you deploy. Select the **Build registry**, enter the container port and review **Docker settings**. Save and deploy.

Git builds use the repository root and `Dockerfile` by default. **Build directory** is relative to the repository root. **Dockerfile path** is relative to that directory. For a monorepo, try `services/api` and `Dockerfile.prod`. Use **Submodule connections** for additional private HTTPS Git hosts.

<details>
<summary>Provider scopes and connection management</summary>

| Provider | Access |
| --- | --- |
| GitHub | OAuth `repo` includes write access to private repositories. Limit the connected account to the repositories operators need. |
| GitLab | `read_api` and `read_repository` |
| Bitbucket Cloud | Enable account read and repository read on the consumer. |

BumbleCD encrypts client secrets and account tokens in the database. **Disconnect** clears the selected account's tokens. Reconnect the same provider account to restore access for services that reference it. Existing environment-configured OAuth clients work until an Owner saves client settings for that provider.

</details>

### Configure a service

| Where | What to set |
| --- | --- |
| **Configuration** | Image or repository, internal port, replicas, tags, CPU in millicores and memory in MiB. 1,000 millicores equal one CPU core. |
| **Docker settings** | Build target, command, entrypoint, working directory, user and init process. Commands accept quoted arguments or a JSON array such as `["node", "server.js"]`. |
| **Environment variables** | Add a name and value, paste several `NAME=value` lines, or switch to the **.env editor**. Review interpolation, multiline, build and runtime settings, especially after bulk edits. Values are masked in the list and encrypted in storage. |
| **Volumes** | Mount a service-scoped named volume, a host path or temporary memory. A bind path must exist on every eligible node. Local volumes stay on their node. Removing a mount leaves stored data in place. |
| **Health checks** | Set a command that exits with code 0 when healthy. Set the interval, timeout, grace period and retries to match startup behaviour. See [advanced checks](#service-recovery-and-advanced-health-checks) for per-replica probes. |

Save and deploy configuration edits to apply them. A build-time change needs a new build. Keep credentials out of image layers, commands and logs.

### Domains and HTTPS

Use **Domains** to add, edit or remove up to 20 hostnames on a service. Each change queues a deployment. For `example.org` and `www.example.org`, create both DNS records and add both hostnames. Caddy requests certificates for registered names on demand. You do not need a separate Caddy entry per service.

Enter just the hostname. Set **Container port** to override the service port, or set **Path prefix** to a path such as `/api` to restrict routing. Wildcards, query strings and fragments are unsupported. Compare saved domains with **Live Swarm Routes** after the rollout. For object storage, only publish the S3 endpoint.

### Inspect, update and recover a deployment

- **All deployments** shows build and rollout logs. **Runtime logs** shows output from running containers. **Containers**, **Terminal** and **Files** help inspect a particular replica.
- **Restart replicas** replaces running tasks. **Deploy fresh revision** applies the saved configuration. **Rebuild without cache** rebuilds a Git service without the build cache. **Stop service** keeps the saved service.
- To undo a bad rollout, open deployment history and select an earlier successful deployment for rollback. Check the replica count and test its route. A rollback cannot undo database migrations, writes to volumes or changes in external systems.
- Review the confirmation before deleting a service. Selecting volume cleanup can permanently remove its data. Back up stateful services first.

## Resource catalog

Open **Projects → project → environment → Add a resource**. Search by name or filter by category. **Configure** keeps the current environment selected. For a template, review the image, storage node, application settings, limits and health checks before selecting **Install and deploy**.

### Databases and object storage

Choose a ready, active node with space for the data. Managed templates use a persistent volume and run a single replica pinned to that node. Copy the **Private address** from the service overview for connections inside the environment. A database running in a different container cannot be reached at `localhost`.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/screenshots/database-catalog-dark.png">
  <img src=".github/screenshots/database-catalog-light.png" alt="Add a resource with the database, service and object storage catalogs">
</picture>

| Template | In **Manage** |
| --- | --- |
| PostgreSQL, MySQL, MariaDB | Create logical databases, inspect tables, browse and edit rows, manage accounts and grants. Use **Backups** for logical backups. |
| Redis, Valkey, KeyDB, Dragonfly | Search keys, inspect values and set expiration. For older Redis, Valkey or KeyDB installations, persistent access rules require a confirmed redeployment in **Users**. Dragonfly omits the ACL editor. |
| MongoDB | Manage collections, JSON documents, indexes and users. |
| ClickHouse | Inspect tables and records, manage supported mutations and review query activity. |
| SILO, Garage | Create buckets, upload and download objects, edit text files, manage access keys and set bucket permissions. Administration stays on the private network. |

Actions depend on the engine and your permissions. For example, to store files in Garage, open **Manage → Buckets**, create a bucket, then choose **Object browser** to upload a file and download it again. Give applications their own bucket-scoped access keys.

### Preconfigured services

| Service | Embedded option | Compatible existing database |
| --- | --- | --- |
| Uptime Kuma | SQLite | MariaDB |
| n8n | SQLite | PostgreSQL |
| Grafana | SQLite | PostgreSQL or MySQL |
| Gitea | SQLite | PostgreSQL, MySQL or MariaDB |
| WordPress | None | MySQL or MariaDB |

For WordPress, install MySQL or MariaDB in the same environment first. In its manager, prepare a logical database and an account with access to it. Return to **Add a resource → Services → WordPress**, select that database instance and supply the logical database name and credentials. BumbleCD validates the connection. Installing or removing the service leaves the external database in place.

Add a domain to use **Open service** and complete the application's own onboarding. The application login is separate from your BumbleCD account.

## Stacks

Use a Stack when several services should start from the same configuration but need separate names, branches, domains or limits. For example, save `storefront-web` once and use it to create a three-replica production service and a one-replica test service.

1. **Define.** Open the service overview and select **Save as Stack**. Choose the sections to capture, lock fixed fields, and specify defaults and required inputs. Environment values are excluded by default. Keep secrets as required inputs. Assign members and save the version.
2. **Configure.** Open **Stacks → Create services** or select a Stack under **Add a resource**. Choose a version and add up to 25 services across projects and environments. Give each a unique name in its environment and new hostnames. Fill in the values for each instance.
3. **Plan.** Clear **Deploy after creation** if you only want to save configurations. Select **Generate plan** and review warnings and conflicts. Named volumes start empty. Bind mounts can share host data and require confirmation. Managed resources receive fresh credentials. External databases require an accessible instance in the target environment and an existing account.
4. **Apply.** Choose **Apply plan** within 15 minutes. BumbleCD saves the service records together and queues each deployment separately. Retry a failed deployment from the run page. If the reviewed version, Git commit or target changes, generate a fresh plan.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/screenshots/stack-plan-dark.png">
  <img src=".github/screenshots/stack-plan-light.png" alt="Storefront Stack plan for two independent services">
</picture>

Editing a Stack or restoring an old version creates a new version. Existing services remain independent. Deleting a Stack preserves those services. Deleting the original service preserves the Stack. No Terraform installation is required.

## Backups and restores

There are three separate things to protect. A backup of BumbleCD's database contains dashboard configuration and history. Application databases and files on volumes need their own backups.

### Set a backup destination

- **External bucket.** Open **Integrations → S3 connections → Add S3 connection**. Set the bucket, region, credentials and optional prefix. Leave the endpoint blank for Amazon S3. Supply the provider endpoint for other S3-compatible storage.
- **Managed bucket.** In SILO or Garage, open **Manage → Buckets → Use for BumbleCD backups**. BumbleCD creates restricted credentials and registers a private S3 connection. Select it in the relevant backup schedule.

Keep an independent copy outside the cluster. A database and a backup bucket on the same disk can fail together.

### Back up and restore an application database

Logical backups support PostgreSQL, MySQL and MariaDB.

1. Open the database's **Backups** tab. Leave **Logical database** blank for the original database, or enter its name and choose **View backups** for a separate schedule and history.
2. Choose a destination and **Manual only**, **Hourly**, **Daily** or **Weekly**. Select **Save schedule**, then **Back up now** to test it. Check the **Backup ledger** for success.
3. On a completed backup, choose **Restore**. Enter a fresh database name such as `shop_restore` and choose **Restore backup**. BumbleCD can fetch a missing local archive from the configured S3 destination.
4. Check the restored data and account permissions before switching application connections. The original database stays in place. Update the application's connection settings and redeploy when ready.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/screenshots/database-backups-dark.png">
  <img src=".github/screenshots/database-backups-light.png" alt="Daily S3 backup schedule for orders-db and three completed backups with Download and Restore actions">
</picture>

### Back up the control plane

Schedule BumbleCD's own database backups in **Control plane**. For a separate, on-demand host backup on a standard installation, run the following on the manager.

```bash
sudo bash /opt/bumblecd/deploy/backup.sh
```

The script writes an online SQLite snapshot or PostgreSQL custom-format dump under `/var/backups/bumblecd` with a SHA-256 file. The default retention is 14 days. Set `BUMBLECD_BACKUP_DIR` or `BUMBLECD_BACKUP_KEEP_DAYS` in the script's environment to change it. Set `BUMBLECD_BACKUP_AGE_RECIPIENT` with `age` installed to encrypt the output in place of gzip compression.

For a recovery drill, verify the checksum and decrypt or decompress the file. For SQLite, place the snapshot at `bumblecd.sqlite3` in a fresh data directory. For PostgreSQL, use `pg_restore` with a fresh database. Use the matching BumbleCD version and the original encryption keys. Keep the recovery system disconnected from the live Swarm and its queue. Verify access before switching over. The bundled `pg_dump` must be at least as new as the PostgreSQL server for backups and pre-upgrade snapshots.

<details>
<summary>Schedule the host script with systemd</summary>

Use this if you need the host script's retention or encryption options. Check the paths in [bumblecd-backup.service](deploy/bumblecd-backup.service) for custom installations. Avoid scheduling duplicate jobs.

```bash
sudo install -m 0644 /opt/bumblecd/deploy/bumblecd-backup.service /opt/bumblecd/deploy/bumblecd-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bumblecd-backup.timer
```

</details>

### Back up application files

Stop writers for a consistent copy. On the node holding a local Docker volume, use [volume-backup.sh](deploy/volume-backup.sh). Copy the script to that node if needed. Replace the example name with the Docker volume name from that host.

```bash
sudo bash /opt/bumblecd/deploy/volume-backup.sh backup bumblecd-service-12-api-data /var/backups/bumblecd/volumes
```

Copy the archive and its checksum off the node. The script's `restore` operation can overwrite files. Test against a fresh volume first. Back up bind mounts with the host's filesystem tools.

## Administration

### Team access

The first administrator has the built-in **Owner** role. In **Team**, create roles by checking the operations members need. Assign a role, then use the member's overrides to allow or deny individual permissions without changing everyone else on the role.

- Owners have full access. Other members need both the relevant permissions and an assignment for managed resources and Stacks. For managed resources, use **Manage → Member access**.
- Review credential access before granting terminal, file or configuration access on a managed resource. An operator who can run commands may be able to read the service's credentials.
- Use **Audit log** to review changes. Configure **Notifications** for deployment results.

### Servers and capacity

1. Set up SSH access from the manager to the worker. Authorize the provisioning key on the host and provide passwordless sudo for the provisioning account.
2. Register the private key under **SSH keys**. Choose **Servers → Add server** and enter the address, SSH user, key and worker role.
3. Follow the **Bootstrap log** until the node is ready. Check membership and availability in **Cluster**. Verify host identity before accepting any SSH host key change.

The **Docker memory limit** on a server caps containers on the whole node, including BumbleCD on a manager. It requires Linux, systemd and cgroup v2. Remote changes require pinned SSH access. Drain an unprepared worker before setting its first limit. Preparing Docker can restart it. Check where stateful services store data before draining a node.

### Control plane and upgrades

**Moving from Waggle to BumbleCD**

Waggle v1.0.39 hides **Upgrade** because its agent looks for `waggle-release.env` and a Waggle image. The first BumbleCD release (v1.0.40) uses new names for both. This transition requires a one-time installer refresh.

1. Back up your database, volumes and `deploy/.env` before the first upgrade. Keep the original secret keys. Older release assets and image signatures retain their original names.
2. Run the [latest installer](#install-the-latest-release) on the manager during a maintenance window. The installer reuses `/opt/waggle` when it finds the original installation there and `/opt/bumblecd` is absent. For a custom installation, set `BUMBLECD_INSTALL_DIR` to the existing directory.
3. The installer backs up the original environment file and converts `WAGGLE_*` setting names to `BUMBLECD_*`. It retains the original Compose project, data volume, SQLite file, queue and service names. Keep using your actual installation directory in the commands below. If you customized the Compose project or volume names, verify `BUMBLECD_COMPOSE_NAMESPACE` and `BUMBLECD_DATA_VOLUME` against your existing Docker resources before starting the new containers.
4. Verify **Projects**, **Servers**, routing and scheduled backups. Refresh any separately installed SSH guard and update monitoring rules to the `bumblecd_` metrics. Existing `waggle.yaml` files still work. Git sync prefers `bumblecd.yaml` when both filenames exist.

Use **Control plane** for the dashboard address, Docker port exposure, web memory, deployment timeouts, progress logging and automatic rollback. Address, port or memory changes can briefly restart the dashboard. Deployment policy changes take effect without a restart. The host settings and upgrade controls depend on the installer-managed host service.

Before an upgrade, review the [changelog](CHANGELOG.md), back up the database and keep a safe copy of `deploy/.env`. On a standard systemd install, an Owner can choose **Upgrade** when a newer published image is available. Alternatively, run one of these commands on the manager.

```bash
sudo bash /opt/bumblecd/deploy/upgrade.sh --latest
# Or select a specific published version
read -r -p "BumbleCD release tag: " version
sudo bash /opt/bumblecd/deploy/upgrade.sh --version "$version"
```

The **Safe Upgrade Engine** runs on the manager for both dashboard and command-line upgrades. It checks CPU headroom, memory, disk, Swarm nodes, replicas and local application routes before pulling the image, backing up, replacing the control plane and reporting success. Smaller hosts probe one route at a time. The upgrader gives startup and backup work lower priority.

On small Linux managers using systemd, cgroup v2 and Docker’s containerd image store, BumbleCD limits CPU use by the release image’s gzip decompressor. Managers with less than 1,536 MiB of RAM, including 1 GB servers, start at 0.2% of one CPU. Other small managers start at 3% and slow to 0.2% under pressure. BumbleCD retries timed-out containerd snapshot lookups while monitoring application routes and replicas.

The upgrade starts with 20 minutes to pull the image. As the throttled decompressor writes new data, BumbleCD keeps five minutes available from the latest verified progress, up to one hour across all attempts. Existing managers need a one-time refresh of the host scripts and the systemd upgrade unit to use the adaptive timeout.

Two consecutive healthy checks allow the next stage to start. If checks keep failing for two minutes before replacement, BumbleCD defers the upgrade and keeps the current installation. Check `sudo journalctl -u bumblecd-upgrade.service -n 80` and retry once the problem clears. The dashboard can still disconnect while `web` and `worker` restart. Only the control plane is replaced.

If control-plane readiness fails the engine attempts to restore the previous image and environment. **Database migrations are not automatically reversed.** The pre-upgrade database copy stays in the BumbleCD data volume under `/var/lib/bumblecd/backups`. If only the final safety checks fail, the new control plane stays running and the status requests operator attention.

**Refreshing host files.** An image upgrade uses the installed Compose files. If the release requires new Compose definitions, Caddy integration or the host agent, rerun the [release installer](#install-the-latest-release) during a maintenance window. Use the same installation directory, accept the saved hostname and review any custom Caddy rules. The installer keeps the configured database. Moving from SQLite to PostgreSQL requires a separate data migration.

## Automation API

See the [OpenAPI definition](cli/openapi.yaml) for request and response schemas.

Use `/api/v1/` for scripts and CI. The dashboard uses Django sessions and CSRF protection on `/api/ui/v1/`. Add `--service ID` to restrict a token to one service. Repeat it for multiple services. Omitting this option grants installation-wide access for the chosen scopes. The `signal`, `logs` and `scale` scopes require explicit service IDs. Store tokens in a secret store.

```bash
cd /opt/bumblecd/deploy
sudo docker compose exec -T web python manage.py create_api_token --name status-reader --scope read
```

Set `BUMBLECD_TOKEN` in your client environment using the printed token. Replace the example hostname and project slug.

```bash
curl -fsS -H "Authorization: Bearer $BUMBLECD_TOKEN" \
  'https://bumblecd.example.org/api/v1/services/?project=storefront&environment=staging'
```

| Method and path under `/api/v1/` | Scope | Result |
| --- | --- | --- |
| `GET me` | `read` | Token identity and scopes |
| `GET cluster` | `cluster` | Swarm node readiness, manager count and service convergence totals |
| `POST stack-plans/{id}/apply` | `apply-plan` | Apply one previously reviewed Stack plan, with no overrides. Returns deployment IDs for Swarm. |
| `GET services/` | `read` | Up to 200 services, filterable by project and environment slug. Pass the returned `after` cursor to fetch the next page. |
| `GET services/{id}/logs` | `logs` | Recent runtime output, up to 64 KiB. Applications can log sensitive information. |
| `POST services/{id}/signal` | `signal` | Report an external gauge such as `{"metric":"redis","value":240}` |
| `POST services/{id}/scale` | `scale` | Set a manual target such as `{"replicas":3}`. Automatic policies reject manual changes. |
| `GET services/{id}/` | `read` | Service details and up to 20 recent deployments |
| `POST services/{id}/deploy` | `deploy` | Queue a deployment |
| `POST services/{id}/rollback` | `deploy` | Queue a rollback, optionally with a JSON body such as `{"deployment_id": 42}` |
| `GET deployments/{id}/` | `read` | Inspect a deployment's state and errors |

HTTP 202 means the request was queued. Poll with the returned `deployment.id` to check the result. HTTP 409 means a conflicting operation is active. Use `--scope read --scope deploy` when a pipeline needs both permissions. Use `create_api_token --list` to find a prefix and `create_api_token --revoke PREFIX` to disable it.

### Python client and CLI

Run the [client](cli/bumblecd.py) from the repository with Python 3.12 or newer. Set `BUMBLECD_URL` to the dashboard origin and inject `BUMBLECD_TOKEN` through your secret store. The client requires HTTPS except on loopback and refuses redirects.

```bash
python cli/bumblecd.py login
python cli/bumblecd.py services list --project storefront --environment staging
python cli/bumblecd.py deploy 4 --wait 300
python cli/bumblecd.py deployment 82
python cli/bumblecd.py scale 4 --replicas 3
python cli/bumblecd.py logs 4 --follow
python cli/bumblecd.py rollback 4 --deployment 81
```

The `--follow` option polls the latest log tail every five seconds and skips overlapping lines. High-volume output can exceed the tail between polls. Use Ctrl+C to stop.

For aggregate Swarm status, issue an installation-wide token with `--scope cluster` and run `python cli/bumblecd.py cluster status`. To apply a Stack, review the plan in **Operations → Stack plans** and note the plan number. For example, issue `python manage.py create_api_token --name preview-42 --scope apply-plan --plan 42` and use that dedicated token with `python cli/bumblecd.py stack apply 42`. The token is limited to this plan. It cannot change the manifest, list services or approve a replacement plan. Repeating a successful apply returns the original result. Keep a separate read token for monitoring.

`login` validates a read token. For CI, `deploy --wait` requires read and deploy access and returns a nonzero exit status on failure or timeout. A timeout leaves the deployment running. To target independent installations, set `BUMBLECD_EAST_URL` and `BUMBLECD_EAST_TOKEN` and run `python cli/bumblecd.py --context east services`. A missing context fails without trying the default credentials.

```python
from cli.bumblecd import Client

client = Client.from_environment("east")
for service in client.services(project="storefront"):
    print(service["slug"], service["latest_deployment"])
```

For server-side TypeScript, import `BumbleCD` from the [TypeScript client](cli/bumblecd.ts) and pass the origin and token to its constructor. Use `for await (const service of client.services())` to iterate over all accessible pages. Keep automation tokens out of browser bundles.

**GitHub Actions.** Use the [composite action](action.yml) on a runner with Bash and Python. Replace `REVIEWED_COMMIT` with the full BumbleCD commit ID containing the action. Configure the origin and service ID as repository variables and the read/deploy token as a secret.

```yaml
- uses: digglepress/bumble-cd@REVIEWED_COMMIT
  with:
    url: ${{ vars.BUMBLECD_URL }}
    token: ${{ secrets.BUMBLECD_TOKEN }}
    service: ${{ vars.BUMBLECD_SERVICE }}
```

**GitLab CI.** Copy the [job template](cli/gitlab-ci.yml) into your CI configuration and extend `.bumblecd-deploy`. Configure `BUMBLECD_CLIENT_COMMIT` with a reviewed 40-character BumbleCD commit ID and set `BUMBLECD_URL`, `BUMBLECD_SERVICE` and a masked, protected `BUMBLECD_TOKEN`. The manual job runs on protected refs.

## Cluster operations

> [!IMPORTANT]
> **Version availability.** This section describes the cluster features added after v1.0.39 in [PR #16](https://github.com/digglepress/bumble-cd/pull/16). They are on `development` and are absent from the v1.0.39 release. Check the [changelog](CHANGELOG.md) before upgrading.

For an existing installation, apply the matching database migrations and refresh the web, worker and Traefik Compose definitions together. The web container runs migrations at startup on a standard installation. Existing services start in **Monitor only** and existing environments retain their shared network. Review events before enabling automatic repair or changing network mode.

| Goal | Where to start |
| --- | --- |
| Recover unhealthy services | [Recovery policy and probes](#service-recovery-and-advanced-health-checks) |
| Isolate environments and manage capacity | [Networking](#environment-networking) and [scheduling](#scheduling-and-quotas) |
| Run commands on a schedule | [Jobs](#one-off-and-scheduled-jobs) |
| Deploy a worker alongside an API or run migrations before rollout | [Multi-container workloads](#multi-container-workloads) |
| Scale with load | [Monitoring and scaling](#monitoring-and-replica-scaling) |
| Run one task per node | [Global workloads](#global-workloads-and-deployment-order) |
| Share settings, move volumes or stage a release | [Operations for Owners](#operations-for-owners) |
| Deploy a group of services from YAML | [Stack plans and Git sync](#stack-plans-and-git-sync) |
| Configure an alternative target or topology | [High availability](#optional-high-availability-configuration) and [Kubernetes](#optional-kubernetes-target) |

### Service recovery and advanced health checks

The BumbleCD worker checks the cluster every 15 seconds. It compares each service
with its **last successful deployment**. Editing a service or a Stack leaves the
running configuration alone until you deploy. Docker Swarm continues to schedule
tasks and replace crashed containers.

Choose a **Recovery policy** on the service overview. Owners can delegate this
setting with the `services.reconcile` permission. Resource assignments still apply.

| Policy | Behaviour |
| --- | --- |
| Automatic | Restore replica counts, CPU and memory limits, configured reservations and BumbleCD routing labels. Report changed placement for operator review. Replace a replica after repeated startup or liveness failures. Default for new services. |
| Monitor only | Report drift and probe results without modifying the Swarm service. Default for services present at upgrade. |
| Paused | Suspend drift recovery. Configured probes still protect routed traffic. |

BumbleCD respects stopped services, zero replicas, maintenance and active rollouts.
It recreates a missing service only when the applied image is pinned by digest,
there are no mounts or managed resources, and all nodes are available. Unexpected
ownership, image or revision changes require review. Automatic repairs back off
for 30, 60 and 120 seconds. After three unsuccessful attempts, resolve the cause
and use **Retry recovery**. Errors go to the configured notification webhook.

The service overview shows recent events and probe states. **Cluster → Cluster
events** also shows node changes and manager connectivity. Events are retained
for 14 days. A deployment left queued for five minutes can be requeued. BumbleCD
marks an interrupted running job failed only after its worker lock is free.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/screenshots/service-overview-dark.png">
  <img src=".github/screenshots/service-overview-light.png" alt="Service overview for storefront-web showing recovery policy, replica status and HTTPS routes">
</picture>

Each advanced check supports **HTTP**, **HTTPS**, **TCP** or **Command**, with
its own delay, interval, timeout and consecutive pass/fail thresholds.

| Check | Effect |
| --- | --- |
| Startup | Gates traffic and the other probes until the task starts successfully. Runs once per task until it passes. |
| Readiness | Removes unready replicas from BumbleCD's public routes, then adds them back when ready. Private Swarm DNS clients bypass this filter. |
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
`bumblecd-routes` volume on the same manager, mounted read-only for Traefik at
`/etc/traefik/dynamic`. The worker uses `BUMBLECD_READINESS_DIR=/run/bumblecd-routes`.
The standard installer configures this. A multi-manager edge needs a shared
directory across all ingress nodes. If the worker is offline, Traefik retains
its last published targets. Refresh any separately installed restricted SSH
guard from `apps/deployments/terminal-guard.sh` to support probes.

### Environment networking

New environments get a dedicated, attachable Swarm overlay on first deployment. An API in Staging and an API in Production can both use `postgres:5432` and reach their own databases. Copy the address from the environment resource list. Reserved names such as `web`, `worker` and names beginning with `bumblecd-` get a `.internal` suffix. Canonical service names still work.

By default, services on an overlay can reach each other's listening ports. BumbleCD's web and worker containers join for management, probes and backups. The Compose edge joins when a service needs routing.

**Connect two projects in the same Swarm**

Metaview / Staging and Prohub / Staging have separate networks even though both environments are called Staging. To let `metaview-api` use `prohub-db:5432`, open **Metaview → Staging → metaview-api → Networks → Attach network**. Select **Prohub / Staging**, review the members and confirm. Other Metaview services stay isolated. If both environments contain a service with the same short name, use the full service name shown in **Networks**.

| Where you attach a network | Who joins |
| --- | --- |
| **Environment → Networks** | Every current and future service in this environment, including services created from Stacks |
| **Service → Networks** or **Networking** during creation | Only that service |
| Both | The service joins once. Remove both links to revoke access. |

Without an active firewall policy, access works **in both directions on every listening port**. Joining Prohub / Staging also exposes the other services on that network to the joining workload. For a smaller trust boundary, open **Platform → Networks → Create network**, then attach just the API and database to that custom overlay. Use the full service DNS name on a custom overlay. Keep database authentication enabled. Attaching a network grants neither credentials nor dashboard access. Public domains and published ports remain separate access paths.

**Manage shared networks**

- Swarm assigns addresses automatically. For a custom range, specify a non-overlapping private IPv4 subnet such as `10.48.0.0/24` and optionally a gateway. Encryption and standalone container access are optional at creation. Leave standalone access off unless a container outside a Swarm service needs to join.
- Review the affected services before saving. Finish active deployments, jobs and staged rollouts first. BumbleCD applies network changes through the worker without rebuilding the image. Swarm replaces tasks, so plan for a possible interruption on databases and single replicas. Stopped services stay stopped.
- Wait for the update to finish before relying on a new connection or a revocation. If it fails, inspect the service events and Swarm status, correct the problem, then use **Reconcile network** on the service's default network. A pending or failed detach can still leave the old connection active.
- Owners can manage all networks. Other operators need network permissions, project and service visibility, the appropriate target permissions and access to affected managed resources. Grant **Share networks across projects** for cross-project or custom networks. Network changes are audited.
- Only unused custom networks can be deleted. Detach services and environments first. Default environment networks and Swarm infrastructure networks are protected. Existing environments on the legacy shared network require an explicit migration before using attachments.

**Network policies (opt-in)**

Open **Platform → Networks → Network topology** to see which services share each overlay. Under **Network policies**, create a named group and apply it to one or more services or environments. An environment selector includes future services. Attaching a network is still required.

For example, apply an **Inbound** group to the PostgreSQL service. Allow the API service on port `5432`. Other managed callers are then blocked from PostgreSQL. To block Production from calling Staging, apply an **Outbound** group to Production and deny Staging on port `0` (all ports).

- Without an allow rule, the direction permits all peers except explicit denials. Allow rules across matching groups form an allowlist for that direction. Both directions must permit a connection. Denials always win.
- Rules cover managed IPv4 workloads on shared private overlays. A numbered port covers both TCP and UDP. Use the private listener port when connecting through a load balancer. Rules do not filter public ingress, arbitrary internet traffic, unmanaged containers or traffic within the same application.
- Install the Linux agent on **every node** before relying on policies. The source task applies both directions before Swarm translates a service VIP. There is a window before the first poll and after task changes. Short-lived jobs can finish before enforcement. A disconnected agent retains old rules in existing task namespaces. Use separate overlays for hard isolation.
- Check **Refresh coverage** after each change. Only **Applied** confirms the agent reported success for its current plan. Saving intent alone does not filter traffic. Policy editors need `networks.policy` and access to all private services.

**Install the firewall agent**

On the manager, issue a separate token for each full node ID. Run these commands from the matching release's deploy directory with access to the web container.

```sh
docker node ls --no-trunc
umask 077
docker compose exec -T web python manage.py network_agent FULL_NODE_ID > network-agent.token
```

Transfer the token securely to that node only, along with `network_agent.py` and `bumblecd-network-agent.service`. On the target node, install Python 3, Docker CLI, nftables and util-linux (including `nsenter`). The systemd unit needs root access to Docker and task network namespaces. Review the script before installing it. Replace the dashboard origin with your own HTTPS URL.

```sh
sudo install -d -m 0700 /etc/bumblecd /usr/local/lib/bumblecd
sudo install -m 0600 network-agent.token /etc/bumblecd/network-agent.token
sudo install -m 0644 network_agent.py /usr/local/lib/bumblecd/
sudo install -m 0644 bumblecd-network-agent.service /etc/systemd/system/
echo 'BUMBLECD_URL=https://dashboard.example.org' | sudo tee /etc/bumblecd/network-agent.env
sudo systemctl daemon-reload
sudo systemctl enable --now bumblecd-network-agent
sudo journalctl -u bumblecd-network-agent -n 20
```

The agent polls every five seconds. Reissue the token to rotate it, replace the installed file and restart the unit. To retire enforcement, remove the groups first and wait for every agent to confirm the empty policy. Then disable the units and run `docker compose exec -T web python manage.py network_agent FULL_NODE_ID --revoke` on the manager. Revocation alone leaves installed rules in place.

**Private routing and API gateway**

For a Git or image service in a private environment, open **Service → Networks → Private routing and API gateway**. Changes are reconciled against the applied deployment. Monitor the revision and status. Pausing recovery also pauses routing updates.

- **Private load balancer** creates a dedicated HAProxy service on the default overlay. Choose a unique alias such as `api.internal`. Clients use HTTP port 8080 or HTTPS port 8443. Trust the public PEM on each client before switching to TLS. The self-signed certificate lasts one year. Rotate it and update client trust before expiry. Existing service addresses stay available.
- Split traffic with another app in the same environment. Percentages are approximate across eligible replicas. A session cookie keeps returning clients on one healthy replica. Configure readiness checks for application-level health. HAProxy also checks TCP reachability. A proxy update may briefly interrupt connections.
- **API gateway** applies Traefik middleware to every deployed domain. Use the current edge file provider. Client IP rules use the direct peer address unless the managed Caddy edge is enabled. With Caddy, Traefik uses the last forwarded address. Keep the Traefik entry point private and verify the client IP seen through any upstream proxies. Denials take precedence. Use HTTPS for Basic authentication. Leave the password blank to keep it or clear the username to disable authentication.
- Set per-client rate and body-size limits, request and response headers, and exact CORS origins. The circuit breaker reacts to high server error rates. Maintenance returns a 503 response on public domains. Mirroring sends a sample of requests without bodies to another service. Headers, cookies and query strings can include credentials and mirrored requests can trigger writes. Use only trusted test targets. Disable mirroring before maintenance.
- Gateway rules do not protect direct overlay connections. Staged rollouts and direct Swarm rollback are restricted while the gateway is active. Redeploy a recorded revision to keep the current rules. Traffic editors need assignment and service configuration access, plus `networks.balance` for private routing or `networks.gateway` and domain editing for the gateway.

**Move an existing environment to a private network**

1. Refresh the installer-managed web, worker and edge definitions. Ensure the manager can join overlays. A custom global Swarm proxy cannot join private networks automatically.
2. Review cross-environment connections and schedule downtime. Stop all services in that environment.
3. Open **Network & quotas**, choose the network mode, confirm and save. Redeploy dependencies before their consumers. Volumes and backup history stay in place.

### Scheduling and quotas

| Where | How to use it |
| --- | --- |
| **Servers → server → Placement labels** | Assign labels such as `region=lagos, zone=a, storage=ssd`. Changes take effect immediately and can reschedule tasks. BumbleCD preserves system labels. |
| **Service configuration → Scheduling** | Choose roles, require labels or prefer spreading replicas over a label such as `zone`. A hard per-node cap requires enough eligible nodes and uses stop-first updates. Managed resources stay on their storage node. |
| **Scheduling** reservations | Reserve CPU and memory per replica. A reservation is the capacity required to place a task. It cannot exceed the corresponding runtime limit. Redeploy to apply changes. |
| Environment **Network & quotas** | Cap service count, CPU, memory or named mounts. Blank means unlimited. Zero blocks new allocation. Each service needs a corresponding limit when CPU or memory is capped. |

For example, three replicas limited to 256 MiB each count as 768 MiB. BumbleCD charges the largest saved, queued or running allocation per service. A smaller draft frees running capacity only after rollout or stop. Saved services still count when stopped. Stack plans check the entire batch. Named volume quotas exclude disk bytes, bind mounts and detached volumes.

Owners can delegate **Manage environment policies** or **Manage node labels** with the corresponding project or server view permission.

### Multi-container workloads

Open **Workload** on a Git or Docker image service. Save the configuration, then
redeploy the service. Saving a draft leaves the current deployment running.
Owners have access. Other staff members need `services.manage_workload`,
`services.view`, `services.change_configuration` and `services.use_terminal`.

For example, to deploy a Django API with a worker, add PostgreSQL as a **Healthy**
dependency. Add an init step with `python manage.py migrate` and a companion
with `celery -A config worker`. Leave both image fields empty to use the API's
image. Enable environment inheritance only if these commands should have access
to all the API's runtime variables, including credentials.

| Phase | Behaviour |
| --- | --- |
| Dependencies | Wait for each selected service in this environment to be running or healthy. Healthy requires converged replicas and a recent health report. Deploy dependencies separately. BumbleCD rejects cycles. |
| Init and pre-deploy | Run each command in order in its own temporary Swarm task, once per deployment. Choose a timeout and whether to abort or continue on command failure. |
| Companions | Start long-running Swarm services with their own limits and replica counts. Each must converge before the primary rolls out. |
| Post-deploy | Run after the primary converges. An abort triggers recovery of the previous group when safe. Check deployment events if Swarm cannot confirm rollback. |
| Pre-stop | Run the applied revision's commands before an explicit stop or deletion. Redeploy to start a stopped group. |
| Rollback | Use the recorded target's rollback hooks in place of init and pre-deploy, then restore its companions and primary and run its post-deploy checks. |

Use the DNS address shown under **Workload** to reach a companion on the home
overlay. Swarm schedules containers independently, so they may run on different
nodes and cannot rely on a shared `localhost`. A retained volume pins placement
to its storage node and requires a single replica. Check that concurrent writes
are safe before sharing a volume. Companions have no public routes.

Commands require `/bin/sh`. A blank companion command uses the image default.
Alternate images must be publicly pullable. Check the deployment log for phase
outcomes and **Workload** for individual companion logs. Recovery does not
replay init steps. Rollback cannot undo database migrations or other external
writes. Use a standard deployment for a group, as staged rollouts are unavailable.

### One-off and scheduled jobs

Open **Jobs → New job** on a running Git or Docker image service. Enter a unique name, timeout and shell command. Leave the schedule empty for **Run now**, or supply a five-field UTC cron schedule.

| Schedule | When it runs |
| --- | --- |
| `0 6 * * 1-5` | 06:00 UTC on weekdays |
| `*/15 * * * *` | Every 15 minutes |

The fields are minute, hour, day of month, month and day of week. Use numeric values, lists, ranges and steps. Sunday is 0 or 7. When both day fields are restricted, either match triggers a run.

- **Runtime.** One Swarm task runs `/bin/sh -c` in the deployed image with its environment, user, working directory, placement, limits and network. The image needs a shell. Jobs omit service mounts, public routes, DNS aliases and published ports. Deployed credentials can still modify reachable resources.
- **Schedule.** Saving or resuming starts with the next matching minute. Pausing leaves manual runs available. Overlapping runs, stopped services, active deployments and quota conflicts skip dispatch. Each active job consumes one service slot and one replica's CPU and memory until cleanup. Missed minutes are skipped. Queued runs expire after five minutes.
- **Failure.** The worker checks jobs about every five seconds. Timeout covers startup and execution while the worker and manager are reachable. Cancellation removes the task. Earlier writes persist. Check effects before retrying a command manually. Finish active runs before deleting the parent service.
- **History.** Inspect active runs and up to 50 recent results for 14 days. **View output** shows the command and up to 200 log lines (32,768 characters). Both are encrypted at rest. Avoid credentials in commands or output because Docker metadata and logs may expose them.
- **Access.** Members need **View services**, **Use service terminal** and **Manage jobs**. Schedules run under the last editor or operator who resumed them. Revoking access stops future dispatch and requests cleanup of active jobs.

### Monitoring and replica scaling

Use **Monitoring** in the sidebar for node availability, CPU, memory, root disk and unreserved capacity. The service tab adds per-replica usage, network rates, edge traffic and recent events. Select 15 minutes, one hour or six hours. Samples arrive about every 30 seconds. Gaps mean missing readings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/screenshots/monitoring-dark.png">
  <img src=".github/screenshots/monitoring-light.png" alt="Storefront web service monitoring, usage and scaling controls">
</picture>

**Enable automatic scaling** on a stateless, replicated Git or Docker image service without mounts. Existing services default to manual scaling. Members need **Manage scaling**.

1. Enable automatic recovery and deploy. Set resource limits before using CPU or memory targets.
2. Under **Scaling → Automatic**, set minimum and maximum replicas and choose resource targets, an event metric or a daily schedule. A 70% CPU target on a 500 millicore limit means 350 millicores per replica.
3. Save and inspect the target, readings and scaling history. To disable autoscaling, select **Manual** and save a replica count. That changes the live target. The next deployment starts from the saved configuration.

BumbleCD uses the higher demand from average CPU and memory usage. By default it ignores fluctuations within 10%, adds up to two replicas per change at least 30 seconds apart, and removes one after five minutes of sustained lower demand. Explicit bounds take priority. Quotas apply before increases and release capacity after convergence.

Scaling waits for a healthy deployment and fresh readings from every running replica. Paused recovery, stopped services, incompatible deployments or missing metrics suspend adjustments. Scaling leaves Stack versions and deployment snapshots unchanged.

**Scheduled and event-driven scaling.** Use a UTC window such as `22:00-06:00` to raise the replica floor overnight. HTTP targets use edge requests per second per replica or mean response time in milliseconds. External targets use a total gauge divided by units per replica, rounded up. With a target of 100 and 240 jobs, the controller aims for three workers within the configured bounds and step size.

To sleep at zero, clear CPU, memory and HTTP targets and use a schedule or external gauge. For queues, the collector must continue reporting zero throughout the stabilization window. A missing or stale signal holds the current count. New work wakes the service on the next eligible reconciliation. Keep at least one replica for standard HTTP routes. For cold starts, configure the [optional HTTP wake gate](ORCHESTRATION.md#scaling-and-maintenance). Scaling to zero preserves the service definition and its quota reservation.

Issue a dedicated token on the control plane with `python manage.py create_api_token --name queue --scope signal --service 4`. On a separate collector host, inject that token and URL. Run **one** matching command every 30 seconds. Samples expire after 75 seconds. The [collector](cli/collect.py) reads the configured source once and exits with an error if collection or delivery fails.

```bash
# Redis list length. Install the redis Python package and set REDIS_URL.
python cli/collect.py 4 redis pending-orders
# RabbitMQ management API. Set RABBITMQ_URL, RABBITMQ_USER, RABBITMQ_PASSWORD and optionally RABBITMQ_VHOST.
python cli/collect.py 4 rabbitmq orders
# Set PROMETHEUS_URL and optionally PROMETHEUS_TOKEN. Return one sample.
python cli/collect.py 4 connections 'sum(pg_stat_activity_count)'
python cli/collect.py 4 custom 'sum(pending_jobs)'
# An existing exporter can send the current total directly.
python cli/bumblecd.py signal 4 custom 240
```

<details>
<summary>How to interpret metrics and missing data</summary>

- Cluster metrics need server view access. Service metrics use service view access and managed resource assignments. The worker prunes samples older than six hours hourly.
- CPU and memory come from Linux. Disk usage reflects the collector's filesystem. Nodes sharing a kernel or disk may report the same totals. Network rates cover measured BumbleCD containers.
- Remote collection uses pinned SSH access. Refresh restricted SSH guards on workers.
- The worker reads the [Traefik service metrics](https://doc.traefik.io/traefik/reference/install-configuration/observability/metrics/) on loopback inside the managed edge. Refresh its Compose definition for request rates, mean latency and HTTP 5xx share. These require successive samples. Idle routes have no response time.

</details>

### Global workloads and deployment order

Choose **Global workload** before the first deployment to run one task on each
eligible Swarm node. Placement rules still apply. Global workloads cannot use a
per-node replica cap or a fixed CPU or memory quota for the environment. Stopping
one removes its Swarm service and keeps the BumbleCD configuration. Deploy to
resume. **Recreate on deploy** stops all old replicas before starting new ones.
Expect downtime when using this option.

### Operations for Owners

See the [orchestration guide](ORCHESTRATION.md) for HTTP wake-up, AWS, DigitalOcean and Hetzner worker pools, maintenance, cross-host recovery, HA drills, GitOps, infrastructure providers and image checks. It also covers [local telemetry](ORCHESTRATION.md#telemetry-and-incidents), [passkeys, authenticator apps and federated sign-in](ORCHESTRATION.md#sign-in) and [delegated Kubernetes tools](ORCHESTRATION.md#delegated-cluster-tools).

Open **Operations** in the sidebar. Only Owners can use these tools in the dashboard or through `/api/ui/v1/operations/`.

| View | What to do |
| --- | --- |
| Policies | Set environment requirements for future deployments. Require a health check, memory limits, an active database backup schedule, approved registry hosts or a numeric non-root UID. Auxiliary steps lack individual UID controls and are blocked under the UID rule. |
| Policies → Disruption budget | Choose the minimum available replicas for a service. Zero disables the budget. BumbleCD blocks managed drains and removals below this count. Direct Docker commands and unexpected failures bypass this control. |
| Recovery | Preview affected tasks, other nodes' unreserved resources, Swarm manager status, named volumes and replica budgets. Review placement and storage before using Servers to drain. |
| Recovery → Recovery archives | Review the control-plane schedule and the latest 50 database and 50 volume archives. Verify the size and SHA-256 in the worker. S3 checks need temporary disk space for a download. Test restores separately. |
| Incidents | Review grouped reconciliation failures and alert thresholds. Acknowledge the incident to stop escalation. Each type closes when its own condition clears. |
| Topology | Select an environment and follow declared service and database dependencies. Inspect replica counts, traffic, CPU, memory and open incidents with sample timestamps. |
| Cluster logs | Search recent runtime tails in batches of five services. Filter timestamped output by age and JSON records by level or severity. Follow refreshes every ten seconds. Each owner can save up to 30 private searches. BumbleCD encrypts the filters and does not store the returned logs. |

If Swarm reports insufficient capacity, check the service event for a breakdown of unavailable nodes, placement mismatches, per-node replica caps and CPU or memory reservations. These estimates help explain a pending task. Swarm makes the final placement decision.

#### Shared values

Create a configuration value or secret at installation, project or environment
scope. Bind it explicitly to a Git or Docker image service using an environment
key or a file path under `/run/secrets/`. Prefer a file for credentials. Processes
with access to the container can read its environment and mounted files. Grant
service editing, jobs and terminal access accordingly.

Values and deployment snapshots are encrypted in BumbleCD's database. Each
deployment pins a version. Rotation or restoration creates a new version.
Choose whether to deploy affected services immediately. Removing a reference
takes effect on the next deployment. Earlier deployment snapshots and Swarm
secret versions can still be needed for rollback. Revoke retired credentials
at the issuing system.

#### External secret rotation

Create a secret under **Shared values** and bind only the intended services. Set `BUMBLECD_SECRET_SOURCES` on the worker to a JSON object keyed by shared setting ID. Match the name and scope exactly. For example, to pull an existing environment secret from [Vault KV v2](https://developer.hashicorp.com/vault/api-docs/secret/kv/kv-v2), mount the token file read-only and configure the worker with the following value.

```json
{
  "42": {
    "name": "PAYMENTS_KEY", "scope": "environment:7", "automatic": true,
    "provider": "vault", "url": "https://vault.example.org",
    "token_file": "/run/secrets/vault-token",
    "mount": "secret", "path": "payments/production", "field": "api_key"
  }
}
```

For [Infisical](https://infisical.com/docs/api-reference/endpoints/secrets/read), use `provider: infisical`, the HTTPS origin, a bearer token file, `project_id`, `environment`, `key` and optional folder `path`. Both HTTP providers accept a `ca_file` for private certificate authorities. For [AWS Secrets Manager](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/secretsmanager/client/get_secret_value.html), use `provider: aws`, `region`, `secret_id` and optionally a JSON `field` from SecretString. Grant the worker SDK access to the specific secret.

Run `python manage.py sync_secret 42` in the configured container for a manual refresh. Only sources with `"automatic":true` are polled every 15 minutes. A changed, nonempty string up to 64 KiB creates an encrypted version. Failed reads leave the saved value intact and record a failure in the audit log. By default, workloads pick up changes on their next deployment. Setting `"deploy":true` queues deployments of bound, previously deployed services unless stopped. This deploys their current configuration, including pending edits.

#### Stateful workloads

Choose a workload according to how it should run.

| Workload | Where to configure it | Behaviour |
| --- | --- | --- |
| Stateless | Add a resource → Git or Docker image | Interchangeable replicas with a shared configuration |
| Stateful | Add a resource → Create stateful set, or Operations → Stateful | One private DNS name and retained disk per replica |
| Global | Service placement → Global mode | One task per eligible node |
| Job | Jobs | Run once and inspect the result |
| Scheduled job | Jobs → schedule | Run on a recurring schedule |

Owners can create an image-based set in a private environment. Choose an
image and registry, port, storage class, mount path and per-member limits.
Select a node or spread placement across active nodes. Remote nodes need
administrative SSH access with a pinned host key. Install the selected
storage driver on each eligible node before provisioning.

For example, a set named `index` with three members creates `index-0`,
`index-1` and `index-2`. Each receives `BUMBLECD_REPLICA_NAME` and
`BUMBLECD_REPLICA_ORDINAL`. The controller waits for a fresh healthy report
before advancing to the next member. Configure a health check that can pass
before later members start. A check that requires the entire cluster to be
present will block the first rollout.

Use **Apply replica count** to scale down from the highest ordinal or to
resume from the lowest. Zero stops the entire set. Stopped members retain
their service records, quota charges and original disks. New ordinals use
the original template. **Redeploy in order** applies the saved settings
of each active member. Review a failed deployment or retry a failed disk
in **Volumes**, then reapply the count. For a failed update use **Redeploy
in order**. To manage members independently, stop the set and confirm
**Ungroup services**. This keeps services and storage intact.

Each member starts with its own data. Set up the database engine's replication
and quorum separately before using the set for high availability. Plan
membership changes in the database before reducing the replica count.

#### Volumes

Create a retained volume on a ready node. Attach it at an unused absolute
path on a stopped, single-replica application, then deploy. BumbleCD pins the
service to the volume's node and verifies the volume identity before deployment.
Removing the application preserves the retained volume. Volumes managed by
database templates keep their existing backup and restore workflow.

Use **Measure usage** for disk usage. Stop writers before snapshot, detach or migration.
Snapshots are compressed file archives in `BUMBLECD_DATA_DIR/volume-archives`.
Protect this directory as application data, budget space for copies and back
it up separately. Restore verifies the archive checksum and creates a fresh
volume. A move copies the data to the selected node, keeps the original under
a separate name and requires a fresh deployment. Detach additional volumes
before moving. Remote nodes require a pinned administrative SSH connection.
The helper runs `alpine:3.22` on the selected node.

The default driver is `local`. Operators can allow installed Docker volume
plugins with `BUMBLECD_VOLUME_DRIVERS` (comma separated) or define profiles
through `BUMBLECD_VOLUME_PROFILES`. The NFS profile below
requires storage that provisions a distinct export directory for each
generated volume name. Configure the same profiles on all managers.

```dotenv
BUMBLECD_VOLUME_PROFILES='{"team-nfs":{"driver":"local","options":{"type":"nfs","o":"addr=192.0.2.12,rw","device":":/team/{volume}"}}}'
```

Storage classes can map a friendly name to an installed Ceph, LINSTOR or
GlusterFS-compatible Docker volume plugin. Use the driver name and option
keys required by the installed plugin. The example below illustrates a driver
that accepts a unique disk name and a size in GiB. Replace the example
driver and options with your installation's values.

```dotenv
BUMBLECD_VOLUME_PROFILES='{"fast":{"backend":"Ceph","driver":"example-rbd","options":{"name":"{volume}","size":"{size_gib}G"}}}'
```

- **Check usage hourly** opts a volume into read-only scans. The two
  measurements are the directory's disk usage and its filesystem capacity.
  Shared filesystems may report the size of the entire filesystem.
- A `{size_gib}` option enables the size field and offline **Expand volume**.
  Provisioning creates the requested disk through Docker. Expansion copies
  a verified snapshot to a larger disk and retains the original. Budget
  space for both disks and the archive.
- **Create snapshot** optionally copies the local archive to a configured
  S3 connection. Keep the control-plane database and its keys backed up.
  They contain the snapshot metadata, checksum and destination.
- **Restore to new volume** creates a detached copy. **Recover attached
  volume** switches a stopped service to the restored copy, retaining the
  previous disk. If the local archive is missing, BumbleCD downloads the
  recorded S3 object. A checksum mismatch aborts the operation. Restart
  the set or redeploy the service and verify the data before resuming writes.

#### Database high availability

**Operations → Database HA** lets Owners inspect existing clusters from a
trusted administration container. Provision replication, clients, credentials
and network access with the engine's own tools. BumbleCD does not bootstrap
a database cluster or initiate automatic elections. Existing databases remain
unchanged when the dashboard is upgraded.

1. Run an administration client on a registered node. Add the Docker label
   `bumblecd.cluster-client=orders` for a profile named `orders`. Use a dedicated
   container with the required CLI and its credential store or mounted client
   configuration. Keep credentials out of the profile and command line.
2. Set `BUMBLECD_DATABASE_CLUSTERS` on the web and worker processes. Supply
   the Swarm node ID and the local client container name. Use lowercase
   profile names with digits and hyphens. For example, a Patroni client
   configured for the `orders` cluster can be registered with

   ```dotenv
   BUMBLECD_DATABASE_CLUSTERS='{"orders":{"engine":"postgres","node":"SWARM_NODE_ID","container":"orders-admin","cluster":"orders"}}'
   ```

3. Click **Inspect cluster** to check roles, replication status and lag where
   available. Profiles start read-only. After testing, add `"allow_changes":true`
   to an individual profile to enable supported operations. Confirm the member
   and cluster before proceeding. The worker checks client identity, report
   age (90 seconds), topology and action eligibility again before execution.
   Inspect again to verify the eventual result. A failed or timed-out command
   may have reached the engine. Check its status before retrying.

| Engine and client | Additional profile fields | Operations |
| --- | --- | --- |
| `postgres` · [Patroni](https://patroni.readthedocs.io/en/latest/patronictl.html) | `cluster` | Inspect streaming replicas and switch to a streaming candidate reporting zero lag with a running leader |
| `mysql` · [MySQL Shell](https://dev.mysql.com/doc/mysql-shell/8.4/en/mysql-innodb-cluster-working-with-cluster.html) | `uri`, optional `rejoin` list of member addresses | Inspect InnoDB Cluster, promote an online secondary or rejoin an explicitly listed offline member |
| `mariadb` · [Galera](https://mariadb.com/docs/galera-cluster/high-availability/monitoring-mariadb-galera-cluster) | `hosts` array | Inspect primary-component membership, readiness, synchronization and queue depth |
| `redis` · [Sentinel](https://redis.io/docs/latest/operate/oss_and_stack/management/sentinel/) | `host`, optional `port` (26379), `cluster` monitored name | Inspect replicas and request a Sentinel-selected failover after a quorum check |
| `mongodb` · [mongosh](https://www.mongodb.com/docs/manual/reference/command/replSetStepDown/) | Credential-free seed `uri` | Inspect members and request a non-forced primary step-down |
| `clickhouse` · [ClickHouse client](https://clickhouse.com/docs/sql-reference/statements/system) | `hosts` array | Inspect replicated tables, Keeper sessions and queues, or request replica synchronization |

#### Stack plans and Git sync

Use [per-environment overrides](ORCHESTRATION.md#deployment-controls-and-gitops) in a single manifest to set different replicas or resource limits for each destination. A plan is still reviewed and applied to one environment at a time.

The ten most recent plans supply version history. For applied Swarm image plans, changed settings appear by field name. **Rebuild plan** stages a previous configuration for review. Disconnect Git before replacing a Git-managed configuration. **Plan promotion** stages an applied image Stack in a different environment. Supply a fresh manifest for stacks with environment values, domains or database templates. Review and apply each destination separately.

Under **Stack plans**, select one environment, paste a manifest and generate
a plan. Check the target, operations, images, replica counts and domains
before applying. This workflow coexists with reusable single-service Stacks.

```yaml
apiVersion: bumblecd.io/v1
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
```

Swarm images require a matching registry connection. This example uses
Docker Hub (`docker.io`). Set `registry` to its
numeric ID when more than one connection matches. Use `domains` for a list
of hostnames. Managed databases use a template and a ready Swarm node ID,
for example `cache: {template: redis, node: "your-node-id"}`. Database
credentials are generated on installation. The node and engine stay fixed.
Grant shared values separately. Keep credentials out of Git.

A manifest supports 1–25 services and up to 64 KiB of YAML. Duplicate keys,
tags, aliases, anchors and expression interpolation are rejected. Stack names
are unique per environment. BumbleCD rejects adoption of unrelated services
and retains services omitted from an update. Plans expire after 24 hours.
Only the latest plan can be approved. Swarm deployments are queued after the
configuration transaction commits. Follow each deployment link for results.

For Git sync, put `bumblecd.yaml` at the repository root. Connect the branch,
environment and matching Stack name. The controller checks the branch every
minute and verifies the commit again at approval. Approval is required by
default. Enabling automatic deployment gives writers on the selected branch
control over these workloads. Disconnecting leaves deployed services in place.

#### Staged deployments

Save the new configuration of a running, stateless Git or image service.
Keep its port, network and root domains unchanged. Use at least one domain
without custom ports or path prefixes. Finish pending deployments and jobs.
Use replicated mode without mounts, automatic scaling or command probes. Reserve enough capacity for both
versions. Use the Compose edge with the private metrics endpoint and file
provider enabled.

Start a candidate with zero public traffic. BumbleCD checks the revision using
the configured probes or a TCP probe on the service port. Promote directly
for blue-green deployment or choose 5%, 10%, 25%, 50% or 100% for a canary.
Promotion is manual. While staging, a failed health check, loss of required
traffic metrics or a 5xx rate at or above the threshold (default 5% after
at least 10 requests) withdraws the candidate. **Abort** also returns traffic
to the stable service. Promotion temporarily directs traffic to the candidate
while the primary service rolls out. Review the deployment log if it fails.

#### Optional high-availability configuration

The default is a single control plane with SQLite and a local queue.
[deploy/ha.yml](deploy/ha.yml) is an opt-in Compose overlay for operators who
already have a redundant Swarm manager group, PostgreSQL, persistent Redis,
a shared filesystem, and a load balancer with managed TLS. It does not
provision these dependencies or migrate an existing SQLite database.

1. Back up the database, data directory and secret key. Provision the external
   Docker volume `bumblecd-ha-data` on each manager backed by the same writable
   filesystem with coherent reads and atomic rename. Keep `bumblecd-routes`
   local to each manager. Use the same application version and secret key.
2. Configure `BUMBLECD_DATABASE_URL` for PostgreSQL, `BUMBLECD_REDIS_URL` for the
   shared broker and `BUMBLECD_SHARED_DATA=1` on every manager. The overlay sets
   `BUMBLECD_HA=1`. Use a session-preserving PostgreSQL connection for advisory
   locks. Run migrations and collect static files once on the primary before
   bringing up replicas. Keep the HA overlay enabled for upgrades. The single-host
   upgrade agent does not manage this topology. From the deploy directory,
   run the first command on one manager and the second on each manager.

   ```bash
   docker compose -f docker-compose.yml -f ha.yml run --rm --no-deps -e BUMBLECD_SKIP_MIGRATE=0 web true
   docker compose -f docker-compose.yml -f ha.yml up -d --no-build
   ```

3. Start the Compose edge on each manager, check `/readyz`, and verify an
   application route on every ingress before sending traffic. Every worker
   maintains local overlay membership and mirrors shared routes to its local
   Traefik volume. A PostgreSQL session lock elects one controller. Standbys
   retry every ten seconds. Worker tasks share the Redis queue. Test leader
   handover and database, broker, filesystem and ingress failure in staging.
   HTTP metrics currently cover the elected controller's local edge. Use a
   single active ingress for traffic-based decisions until metrics from all
   ingress nodes are aggregated.

#### Connect another Swarm

Run BumbleCD on each Swarm. On the remote installation, issue a `read` token restricted to the services you want to see. Mount it in a read-only file on the central dashboard. Set `BUMBLECD_SWARM_TARGETS` to JSON on the central control plane, for example `{"west":{"url":"https://west.example.org","token_file":"/run/secrets/west-token"}}`. For a private certificate authority, specify `ca_file` with its mounted PEM path.

Owners can now open **Operations → Remote Swarms** and inspect the configured replica counts and latest deployment states. To permit deployment, grant the remote token `deploy` in addition to `read` and set `"deploy":true` on that connection. Confirm the service, environment and cluster. The central dashboard rechecks the displayed service details before queueing the remote deployment. Reviews expire after five minutes. This deploys the remote installation's current configuration. It does not copy settings across clusters.

#### Optional Kubernetes target

For multiple destinations, set `BUMBLECD_KUBE_TARGETS` to a JSON object on the control plane, for example `{"east":{"api":"https://k8s.example.org","namespace":"production","token_file":"/run/secrets/east-token","ca_file":"/run/secrets/east-ca"}}`. Mount the files read-only. The target list shows names only. Each plan pins the API and namespace. Use a new Stack name to move to a different destination.

Set `user: 1001` on an image service in the YAML manifest to select its numeric UID. On Kubernetes, `restricted: true` also requires that UID, disables privilege escalation, drops Linux capabilities, sets a read-only root filesystem and selects the runtime default seccomp profile. Check that your image can start with these settings.

Set `BUMBLECD_KUBE_API` to an HTTPS Kubernetes API endpoint and
`BUMBLECD_KUBE_NAMESPACE` to a dedicated, existing namespace. Mount the
service account token and CA certificate read-only at `BUMBLECD_KUBE_TOKEN_FILE`
and `BUMBLECD_KUBE_CA_FILE`. The account needs get, create and patch for
Secrets, Services and Deployments in that namespace. Configure pull access
and namespace quotas on the cluster.

Select **Kubernetes** when generating a new Stack plan. This target
supports internal image services, resource limits, probes and environment
variables. It performs server-side dry runs, checks ownership and updates
objects with a resource version precondition. Apply reports API acceptance.
Check pod readiness in the target cluster. Kubernetes writes are sequential,
so review any partial result before retrying. Removed entries are retained.
Git sync, managed database templates and Swarm lifecycle controls remain specific to Swarm. For Kubernetes Ingress, batch jobs and pod operations, see the [Kubernetes guide](ORCHESTRATION.md#kubernetes).

The following example deploys an API with a CPU target and a worker with durable storage. Review the resources listed under each service in the plan. Grant get, create and patch only on the extra resource types you use in that namespace.

```yaml
apiVersion: bumblecd.io/v1
kind: Stack
metadata: {name: internal-tools}
services:
  api:
    image: nginx:alpine
    port: 80
    config: {LOG_LEVEL: info}
    resources: {cpu: 250m, memory: 128Mi}
    autoscaling: {minReplicas: 1, maxReplicas: 4, targetCPU: 70}
    allowFrom: [worker]
  worker:
    image: alpine:3.22
    command: ["sleep", "86400"]
    storage: {path: /data, size: 5Gi}
    allowFrom: []
```

- `config` delivers non-secret strings through a [ConfigMap](https://kubernetes.io/docs/concepts/configuration/configmap/). Keep keys distinct from `environment`, which uses a Secret. Keep credentials out of source control.
- `storage` selects a [StatefulSet](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/) with a headless Service and one ReadWriteOnce claim per replica. Configure a default storage class. Scale manually, keep the claim size fixed and use a new service name to switch workload types. BumbleCD does not remove claims.
- `autoscaling` on a Deployment uses a [HorizontalPodAutoscaler](https://kubernetes.io/docs/tasks/run-application/horizontal-pod-autoscale/) and requires a working resource metrics API. CPU limits also set the CPU request. Set the initial replica count within the range. Subsequent updates leave the live replica count to the controller.
- `allowFrom` creates an ingress [NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/) for the declared TCP port. Use Stack service names or an empty list to grant no ingress through this policy. Other policies can also grant access. The cluster network plugin must enforce policies.

Once enabled, keep `allowFrom` and `autoscaling` in later plans. Change their values in place. The planner rejects silent removal of either controller.

## Installation reference

### Choose an installation method

| Method | Use it when |
| --- | --- |
| [Latest release](#install-the-latest-release) | You want a standard, digest-pinned installation. |
| Specific release | You want a repeatable install with the matching deployment bundle. |
| Source checkout | You want to build a chosen branch or tag locally. |
| Offline image | You have already transferred the image, deployment files and host dependencies. |

**Pinned release.** Set the tag you intend to install. The explicit `--version` selects the matching deployment bundle.

```bash
read -r -p "BumbleCD release tag: " version
curl -fsSL "https://github.com/digglepress/bumble-cd/releases/download/$version/install.sh" \
  -o bumblecd-install.sh
sudo bash bumblecd-install.sh --version "$version"
```

**Verify the release.** Each [GitHub release](https://github.com/digglepress/bumble-cd/releases) includes image metadata and a verification command. The installer checks the release digest and the accompanying checksums when present. To require a signature, install cosign on the manager and run the pinned installer with `sudo env BUMBLECD_REQUIRE_SIGNATURE=1 bash bumblecd-install.sh --version "$version"`. To verify manually, copy the image digest from the same release.

```bash
cosign verify \
  --certificate-identity "https://github.com/digglepress/bumble-cd/.github/workflows/release.yml@refs/tags/$version" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ghcr.io/digglepress/bumblecd@sha256:REPLACE_WITH_DIGEST
```

<details>
<summary>Build from a checkout or transfer an offline image</summary>

For a local build, start in a fresh directory on a test manager. Run the installer **inside the checkout** without `--version`. It uses that checkout as the installation directory.

```bash
sudo git clone --branch development --single-branch https://github.com/digglepress/bumble-cd.git /opt/bumblecd
cd /opt/bumblecd
sudo bash deploy/install.sh
```

For an offline image, verify the signature on a connected machine first. Use the digest-pinned reference from `bumblecd-release.env`.

```bash
image=ghcr.io/digglepress/bumblecd@sha256:REPLACE_WITH_DIGEST
docker pull "$image"
docker save -o bumblecd-image.tar "$image"
sha256sum bumblecd-image.tar > bumblecd-image.tar.sha256
```

Transfer the archive, checksum and matching `bumblecd-deploy.tar.gz` to the manager. Verify the bundle against its published checksum and extract it in the installation directory. From that directory, supply the same image reference.

```bash
sudo bash deploy/install.sh --offline ./bumblecd-image.tar \
  --image ghcr.io/digglepress/bumblecd@sha256:REPLACE_WITH_DIGEST
```

Offline mode loads the BumbleCD image and checks the adjacent `.sha256` when present. Stage Docker, Compose, Caddy, host packages and the proxy and workload images separately. The offline path skips registry signature verification.

</details>

### Installer flags and settings

The installer recognizes Debian and Ubuntu derivatives, Fedora and RHEL derivatives, Amazon Linux 2023, Arch derivatives, Alpine and SUSE. Use Bash and Docker Engine 24 or newer with Compose v2. Package support varies. On systems without automatic Caddy installation, install it separately and review the [Caddy configuration](deploy/Caddyfile.example) and [Compose edge](deploy/edge-caddy.yml).

| Installer flag | Purpose |
| --- | --- |
| `--version TAG`, `--repo OWNER/REPO` | Select the release tag and repository. Defaults to the latest release of `digglepress/bumble-cd`. |
| `--source URL --ref REF` | Source bootstrap options for a trusted HTTPS repository. Prefer the explicit checkout above for a local build. |
| `--image REF`, `--offline TARBALL` | Supply an image pinned by digest. An offline tarball requires its matching image reference. |
| `-y`, `--yes` | Accept the saved or detected dashboard address and skip prompts. For fresh installs supply `BUMBLECD_DATABASE_URL` in the installer environment to use PostgreSQL. |
| `-h`, `--help` | Show the available options. |

For routine changes use **Control plane** and **Servers**. The installer writes runtime settings to `deploy/.env`. Keep it private. Host scripts also read their own process environment.

| Variable | Default or use |
| --- | --- |
| `BUMBLECD_INSTALL_DIR`, `BUMBLECD_REPO` | `/opt/bumblecd` and `digglepress/bumble-cd` for release downloads |
| `BUMBLECD_DOMAIN`, `BUMBLECD_ALLOWED_HOSTS` | Chosen dashboard address, with localhost, 127.0.0.1 and the detected public IPv4 also allowed |
| `BUMBLECD_HTTP_PORT`, `BUMBLECD_SECURE_COOKIES` | `127.0.0.1:8000` and `1` for installer-managed HTTPS |
| `BUMBLECD_WEB_SETUP`, `BUMBLECD_SETUP_TOKEN` | Installer enables setup and generates a token for the first Owner |
| `BUMBLECD_DATABASE_URL` | Empty uses SQLite. PostgreSQL changes the control-plane database. The standard job queue remains local. |
| `BUMBLECD_SECRET_KEY`, `BUMBLECD_SECRET_KEYS` | Generated key and optional ordered key ring. Keep older keys until encrypted data and recovery copies no longer need them. |
| `BUMBLECD_SWARM_ADVERTISE_ADDR` | Auto-detected manager address. Override it when nodes need a different reachable interface. |
| `BUMBLECD_SWARM_FIREWALL_CIDRS` | Space-separated allowed IPv4 networks. Defaults to private IPv4 ranges. |
| `BUMBLECD_DOCKER_POOL_BASE`, `BUMBLECD_DOCKER_POOL_SIZE` | Optional Docker address pool CIDR and subnet prefix length (default 24) |
| `BUMBLECD_FORCE_DOCKER_RESTART` | Default `0`. Only use `1` if a Docker restart with running containers is safe. |
| `BUMBLECD_REQUIRE_SIGNATURE` | Set to `1` to require cosign for online installs and upgrades. For a manually specified image, supply the matching `BUMBLECD_COSIGN_IDENTITY`. |
| `BUMBLECD_METRICS_TOKEN` | Leave unset to disable `/metrics`. Protect the token when enabling Prometheus. |

### Alternative public edge

The standard installer already runs Traefik behind Caddy. Use a public Traefik stack only for a separately managed edge. Plan port ownership first. A second process cannot bind the same host ports as Caddy. The global Swarm proxy also lacks automatic attachment to private environment networks.

For a shared network with public Traefik, choose HTTP or ACME TLS. The [edge stack](deploy/edge.yml) expects the external proxy network and `bumblecd-routes` volume. `BUMBLECD_EDGE_HTTP_PORT` and `BUMBLECD_EDGE_HTTPS_PORT` override the default published ports. Run the appropriate command on the manager.

```bash
cd /opt/bumblecd/deploy
# HTTP
sudo docker stack deploy -c edge.yml bumblecd-edge

# Alternatively, ACME TLS
sudo env BUMBLECD_ACME_EMAIL=operator@example.org docker stack deploy -c edge.yml -c edge-acme.yml bumblecd-edge
```

For Traefik-managed TLS set `BUMBLECD_ROUTE_TLS=1` and `BUMBLECD_TRAEFIK_CERT_RESOLVER=letsencrypt` in `deploy/.env`, recreate the control plane and redeploy affected routes. For the default Caddy setup, keep the HTTP upstream between Caddy and Traefik.

## Troubleshooting

Start with the following read-only checks on a standard manager. Adjust the directory or loopback port if you changed it.

```bash
cd /opt/bumblecd/deploy
sudo docker compose ps
sudo docker compose logs --tail 80 web worker
sudo docker node ls
curl -fsS -H 'Host: localhost' -H 'X-Forwarded-Proto: https' http://127.0.0.1:8000/readyz
```

| Symptom | What to check |
| --- | --- |
| Installation stopped | Open the latest `/opt/bumblecd/logs/install-*.log`. Check free space, Docker availability and whether the host is already a Swarm worker. |
| Dashboard works locally but HTTPS fails | Verify DNS and inbound TCP 80 and 443. Inspect `sudo journalctl -u caddy -n 60` on systemd hosts. Check for another proxy using the same ports. |
| Dashboard rejects the hostname | Compare the browser address with `BUMBLECD_DOMAIN`, `BUMBLECD_ALLOWED_HOSTS` and `BUMBLECD_CSRF_TRUSTED_ORIGINS`. Prefer updating the dashboard address through **Control plane**. |
| Application returns 404 or 502 | Confirm the hostname, path, successful deployment and target port. Check that the process listens on the container network interface. Inspect `sudo docker compose -f edge-caddy.yml logs --tail 60 traefik`. |
| Deployment stays queued or preparing | Check the worker log. For a slow first pull, check the node name in the deployment log, registry permissions, disk space and pull timeout before retrying. |
| No replicas start | Check **Cluster** for drained nodes, placement constraints, volume location and available CPU and memory. |
| Local manager missing from **Servers** | After verifying Swarm, run `sudo docker compose exec -T web python manage.py sync_cluster` from the deploy directory. |
| Upgrade unavailable or failed | Check `sudo journalctl -u bumblecd-upgrade.service -n 80`. Older installs may need the matching installer refresh. |
| A management tab is missing | Check your installed version, role permissions and resource assignment. Some features require a specific engine, a running service or an Owner. |

## Local development

Use Python 3.12 or 3.13, Node.js 24 and npm. The following Bash commands start a local dashboard with a fake orchestrator and an isolated data directory. Run them from a fresh checkout. Keep the Django development server on loopback.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
(cd frontend && npm ci && npm run build)
export BUMBLECD_ORCHESTRATOR=orchestrator.fake:FakeOrchestrator
export BUMBLECD_DATA_DIR="$(mktemp -d)"
export BUMBLECD_DATABASE_URL=''
export BUMBLECD_WEB_SETUP=1
export BUMBLECD_SETUP_TOKEN="$(python -c 'import secrets; print(secrets.token_hex(24))')"
python manage.py migrate
printf 'Local setup token: %s\n' "$BUMBLECD_SETUP_TOKEN"
python manage.py runserver 127.0.0.1:8000
```

Open <http://127.0.0.1:8000/setup/>. Reuse the same data directory if you restart the demo. Use the Docker lab below for real deployments.

React Router handles [dashboard navigation](frontend/src/app/router.tsx). Django serves the Vite bundle and handles sessions, CSRF checks, OAuth callbacks, streams and downloads. Import branded Mantine components from `@/ui`, keep Zod contracts close to the feature or API client and use Zustand for shared UI preferences. Rebuild the frontend after editing it.

### Run checks

In a clean shell, activate the virtual environment and build the frontend first. The Playwright suite uses the fake orchestrator with separate temporary databases for setup and a populated workspace.

```bash
python manage.py test tests
cd frontend
npm run lint
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

Use `npm run test:coverage` for coverage or `BUMBLECD_BROWSER_CHANNEL=chrome npm run test:e2e` for an installed Chrome browser. See the [Git workflow](AGENTS.md) before submitting changes.

Maintainers can [configure automatic release announcements](.github/ANNOUNCEMENTS.md) for LinkedIn, Bluesky, Mastodon, Discord, Telegram and GitHub Discussions. The workflow includes a preview with a three-page LinkedIn PDF.

### Three-node Swarm lab

Run the lab on a dedicated local Docker engine in Linux-container mode. It creates three privileged Docker-in-Docker containers using `docker:28.5.2-dind` by default. The manager has a 1 GiB limit and two workers run the test workloads. Run **one** of these commands from the repository root.

```bash
bash deploy/lab.sh
```

On Windows, use Docker Desktop and Git for Windows.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File deploy/lab.ps1
```

Open <http://127.0.0.1:8088/login/> as `admin`. Retrieve the generated password locally with `docker exec bumblecd-lab-manager cat /var/lib/bumblecd-lab/admin-password`.

For end-to-end tests, use a separate lab name and a free loopback port. Run in Bash or Git Bash from the repository root.

```bash
export BUMBLECD_LAB_NAME=bumblecd-qa BUMBLECD_LAB_PORT=8089
export BUMBLECD_LAB_DIND_IMAGE=docker:28.5.2-dind
bash deploy/lab.sh
cd frontend
npm ci
npx playwright install chromium
npm run test:lab
```

The suite checks lab labels, node count, Docker image and loopback binding. It exercises deployment, routing, recovery, terminal and file access, database restore from Garage and SILO, and cluster operations. It tests hostnames with local HTTP Host headers. No public DNS is needed. It temporarily activates the manager for overlay access and restores its availability afterwards. Records, volumes and lab containers remain for inspection and consume disk space.

Full CI runs four independent three-node labs in parallel. Each lab verifies the checksum of the same scanned image before loading it. To reproduce one job locally, run `npm run test:lab -- --suite networking` from `frontend/`. Use a separate lab per concurrent run. Without a suite argument the scenarios run sequentially in one lab.

| Suite | Scenarios |
| --- | --- |
| `routing` | Placement, private DNS, domains, Stack deployment and partial failure, replica recovery |
| `networking` | Network isolation, attachment and revocation, scheduled and manual jobs |
| `scaling` | Autoscaling, stateful workloads and Sentinel failover |
| `operations` | Volume and rollout operations, multi-container workloads and database backup and restore |

**Optional traffic checks**

Run these from the repository root with the Django environment active. The proxy tests create disposable Linux containers and use network administration privileges inside the firewall test container. The Swarm test starts three privileged Docker-in-Docker nodes on a separate bridge. Run it only on a disposable Docker test host. Both tests need access to Alpine packages.

```sh
docker pull alpine:3.22
docker pull traefik/whoami:v1.11
BUMBLECD_TEST_PROXIES=1 python manage.py test tests.test_network_containers
BUMBLECD_TEST_FIREWALL_SWARM=1 python manage.py test tests.test_firewall_swarm
```

| Focused command from `frontend/` | Coverage |
| --- | --- |
| `npm run test:lab -- --storage-only` | PostgreSQL backups and restores. Append `garage` or `silo` for one provider. |
| `npm run test:lab -- --replica-failure` | Placement and recovery across two workers |
| `npm run test:lab -- --jobs-only` | Job output, failure, cancellation, scheduling and cleanup |
| `npm run test:lab -- --workloads-only` | Dependency readiness, init, hooks, companion DNS, logs, restart and cleanup |
| `npm run test:lab -- --scaling-only` | Metrics, scale-up, routing, stabilization, sleep at zero and wake on external demand |
| `npm run test:lab -- --ops-only` | Retained volumes, multi-service plans, shared files, staged traffic and global workloads |
| `npm run test:lab -- --stateful-only` | Two ordered members pinned to the lab manager, disk usage, snapshot, isolated data and restart |
| `npm run test:lab -- --sentinel-only` | Disposable Redis primary, replica and Sentinel, with failover and a health check after the election |

### Engine and Kubernetes integration tests

Run the following from the repository root with Python dependencies and a local Linux Docker engine. The first command starts disposable managed engines and template images on temporary networks. The second exercises creation and updates through an agentless K3s API with a namespace-scoped account. It does not start application pods or use your kubeconfig.

```bash
BUMBLECD_ENGINE_TESTS=1 BUMBLECD_TEMPLATE_TESTS=1 python manage.py test tests.test_resource_engines
BUMBLECD_TEST_K3S=1 python manage.py test tests.test_kubernetes_live
```

BumbleCD is licensed under [Apache 2.0](LICENSE).

Explore other self-hosted tools on [Open Source Alternative](https://opensourcealternative.dev/).
