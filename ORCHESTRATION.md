# BumbleCD orchestration guide

These options are off by default. Use a disposable environment first. Set the same configuration on the dashboard and workers, reload both, then review **Operations** as an Owner. Use a private file or a secret mount for sensitive configuration. The examples use fictional values.

## Scaling and maintenance

See [automatic scaling](README.md#monitoring-and-replica-scaling) for the dashboard controls. For a stateless HTTP service that may sleep, use the [NGINX example](cli/wake.nginx.conf) with the [auth_request module](https://nginx.org/en/docs/http/ngx_http_auth_request_module.html) and run the following command beside NGINX in the same network namespace.

```sh
python cli/wake.py --service 12 --ready http://private-api:8000/ready
```

Configure a service-specific **signal** token in `BUMBLECD_TOKEN` and the console origin in `BUMBLECD_URL`. Choose automatic scaling, custom metric, target 1, minimum 0, maximum 1 and the 30-second interval. Clear CPU and memory targets. Use one gate per service with one writer for its custom metric. Configure a stable private upstream named `application`. Only route HTTP through the gate. An existing public route bypasses it. Keep the readiness endpoint private and independent of the gate.

NGINX holds requests until the probe succeeds, with a 120-second deadline. The example limits bodies to 8 MiB. The helper admits 64 simultaneous wake checks and reports demand for 150 seconds after the last request. Idle stabilization then applies. Avoid this profile for long requests, streaming and WebSockets. Native Traefik HTTP measurements need a running task.

### Worker maintenance

```sh
python manage.py worker_maintenance NODE_ID plan
python manage.py worker_maintenance NODE_ID drain --confirm NODE_ID
python manage.py worker_maintenance NODE_ID status
# Perform maintenance after the status command succeeds.
python manage.py worker_maintenance NODE_ID resume --confirm NODE_ID
```

The workflow excludes managers and checks live reservations, budgets, registered volumes, database placement and service health. Resolve blockers first. Verify backups under **Recovery**. A resumed node accepts new tasks. Swarm does not move healthy replicas back automatically.

For unattended maintenance, set `BUMBLECD_MAINTENANCE_HOOK` to the absolute path of a trusted executable. Run `python manage.py worker_maintenance NODE_ID maintain --confirm NODE_ID --rebalance`. This requires a recent successful scheduled control-plane backup and restore drill. The command waits for the drain, passes the node ID to the executable, checks convergence again, then resumes the node. The executable must perform the site-specific work and return success only after checking host health. A failed or timed-out hook leaves the worker drained for inspection. Omit `--rebalance` to skip the final rebalance request.

Set `BUMBLECD_REBALANCE_SERVICES=12,29` to opt individual stateless Swarm services into rolling restarts. Every 15 minutes the worker can queue one eligible service if replica counts differ by at least two between active nodes. Each service needs a healthy automatic runtime, start-first updates with parallelism one, a spare replica above the maintenance budget and 24 hours without deployments. Storage, placement constraints, active scaling and manual approval policies exclude services. The worker rechecks placement before restarting. Swarm chooses the new placement, so an even distribution is not guaranteed.

### AWS capacity

Prepare a dedicated, single-size [Auto Scaling group](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/autoscaling/client/set_desired_capacity.html). Its launch template must bootstrap disposable Swarm workers. Give the group a `bumblecd-pool` tag equal to the cluster ID. Label workers with `bumblecd.pool` equal to the group name and `bumblecd.instance` equal to the EC2 instance ID. Use a dedicated IAM role restricted to this group. Use a single capacity controller.

```json
{"group":"workers","cluster":"CLUSTER_ID","region":"eu-west-1","minimum":2,"maximum":6,"hourly_cents":12,"budget_cents":60}
```

Set `BUMBLECD_WORKER_POOL` to this JSON. Run `python manage.py worker_pool` to see a proposal. Pass its exact text to `--confirm` to recheck and apply. Growth requires pending unassigned managed tasks for two minutes or capacity below minimum. The cap estimates hourly instance charges using your supplied price. It excludes network, disks and actual billing fluctuations. Task placement constraints can prevent new instances from helping.

Optional `auto_grow` and `auto_retire` flags enable five-minute checks. Retirement [terminates an instance](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/autoscaling/client/terminate_instance_in_auto_scaling_group.html) and lowers desired capacity. Only label a disposable worker `bumblecd.retire=true` after draining, checking convergence and confirming it holds no local data. Review departed node records in Swarm. Leave automation disabled for imported fleets.

For empty-worker retirement set `idle_minutes` to 15–1440 and label eligible nodes `bumblecd.disposable=true`. This opts those nodes into automatic drains if `auto_retire` is enabled. Use only workers dedicated to Swarm, with no local data or standalone containers. BumbleCD checks for consecutive idle samples five minutes apart. Work or over seven minutes without a sample resets the observation. A drain marks the node for retirement on a later pass. Pending or moving tasks and active deployments block retirement. For both manual and automatic retirement, grant EC2 DescribeInstances and advertise the primary private instance IP in Swarm. The worker verifies instance ID, IP and group membership.

### DigitalOcean and Hetzner capacity

Use the same worker pool settings and review process. Set `provider` to `digitalocean` or `hetzner`. Supply `region`, `size`, `image`, `network`, `token_file` and `bootstrap_file`. Use the provider's region or location code, a DigitalOcean VPC UUID or a Hetzner network ID, and a pool name of up to 29 lowercase characters starting with a letter. Mount a dedicated API token and a bootstrap script as private files. The script should obtain short-lived join credentials securely and join the worker on its private address. Set the Swarm labels above using the provider's numeric instance ID.

Keep each pool dedicated to one cluster. BumbleCD checks provider tags, machine names, sizes and regions, and checks the private address before retirement. It rejects partial inventories and pools of 50 or more machines. Test the bootstrap script in an isolated account before enabling automatic growth. Cloud charges can accrue while bootstrapping fails.

## Recovery

Set `BUMBLECD_RESTORE_DRILL=1` to restore each scheduled SQLite dump in a temporary directory and run integrity checks. PostgreSQL runs an offline archive decode with pg_restore by default. For a PostgreSQL restore and table check, preload a trusted matching server image on each worker and set `BUMBLECD_POSTGRES_DRILL_IMAGE=postgres:17-alpine`. The worker launches a disposable container without networking or host mounts. Allow 512 MiB of spare memory. The working database must fit in a 384 MiB temporary filesystem.

A failed drill prevents that backup from being reported successful. The Recovery view shows the last successful drill, last error and recovery objectives. `BUMBLECD_RECOVERY_POINT_HOURS` defaults to 24 and `BUMBLECD_RECOVERY_TIME_SECONDS` to 600. Drill time excludes infrastructure provisioning.

```sh
python manage.py recovery_bundle /secure/project-12 --project 12
python manage.py recovery_bundle /secure/installation --installation
python manage.py recovery_bundle /secure/installation --verify
```

Use new directories on an encrypted filesystem. The bundle includes existing full instance backups and snapshots of BumbleCD-managed volumes. Generate fresh archives beforehand and review their timestamps. Each file is checked against its recorded size and hash. A missing archive stops collection. Discard partial directories without an inventory. The inventory is encrypted with the installation key. Archive payloads and the control-plane dump require filesystem protection. Store the original key separately.

On a separate host with the same BumbleCD version and key ring, reconstruct into a new, private directory on an encrypted filesystem with hard-link support.

```sh
python manage.py recovery_bundle /secure/project-12 --reconstruct /secure/recovered
```

Project reconstruction builds a fresh SQLite catalog. It restores service definitions, domains, traffic settings, environment overlays, bound values, jobs and the selected archives. Configure a new Owner privately before exposing the dashboard. Reconnect Git, registries, shared networks and backup destinations. Reassign members and tags. Treat all bundles as sensitive, including shared values, keys and certificates. Stateful replica groups require an installation export.

SQLite installation reconstruction also restores accounts and deployment history. PostgreSQL installations require a separate isolated database restore with pg_restore. Both SQLite paths pause existing service reconciliation and disable automatic Git sync, service jobs and database backup schedules. Keep the recovered host isolated with workers stopped. Review other automation and schedules, reconcile node identities, domains, credentials and storage, then restore application data and test workloads before accepting traffic. Only the selected archives are copied. Older archive records may still reference the original host. Bind mounts and external data need separate backups.

Under **Recovery → High availability**, check PostgreSQL and Redis, mount the shared data directory, then check recent leader and standby heartbeats. A worker writes a random file and publishes a matching witness in Redis. The dashboard checks the file. Heartbeats expire after 45 seconds. Repeat after a controlled failover drill on a test installation. See [HA requirements](README.md#optional-high-availability-configuration).

Every five minutes a standby can run a simulated election with an isolated advisory lock. A second session must be excluded while the original session lives and a replacement must acquire the lock after disconnect. The result expires after ten minutes. This checks lease behavior without stopping the real leader. Test actual controller loss and routing separately on a disposable cluster.

For a transfer between trusted hosts, run the following from the BumbleCD directory. Protect both hosts and the transport. The stream includes raw backup data. Disable shell banners and avoid allocating a terminal.

```sh
python manage.py recovery_bundle /secure/project-12 --send | \
  ssh -T recovery-host 'cd /app && python manage.py recovery_bundle /secure/recovered --receive --node-map /secure/nodes.json'
```

The mapping file is a JSON object from old Swarm node IDs to new ones. Supply a unique destination for each pinned database and volume. Use `{}` for an unpinned installation. The receiver verifies the archive inventory and rebuilds an offline SQLite catalog. Reconnect nodes and networks, restore the selected databases and volumes, then validate routing before cutover.

Run `python manage.py ha_drill` on an HA installation to test takeover. A separate process takes a disposable election lock. The command checks mutual exclusion, terminates that participant and measures how quickly a replacement obtains the lock. This leaves the active controller in place. Verify traffic failover separately.

## Telemetry and incidents

For local collection, run `docker compose -f deploy/observability/compose.yml up -d`. Configure applications or log forwarders to send OTLP to the [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/) over gRPC on loopback port 4317 or HTTP on 4318. Instrument applications separately. Loki listens on loopback port 3100 and Tempo on 3200. Provide authenticated HTTPS proxies for the dashboard and for any remote senders. Keep the unauthenticated ports private. Containers have their own loopback addresses.

The [Compose stack](deploy/observability/compose.yml) stores data in named volumes. Set `BUMBLECD_LOG_RETENTION` and `BUMBLECD_TRACE_RETENTION` before starting it. Defaults are 720 hours for logs and 168 hours for traces. Monitor disk usage and use `docker compose -f deploy/observability/compose.yml down` to stop it without removing the volumes.

Set `BUMBLECD_LOG_FILE_MIB` (1–1024, default 10) and `BUMBLECD_LOG_FILE_COUNT` (1–100, default 3) for Docker log rotation on the next Swarm service deployment. These limits apply per task. Use an external collector to retain logs after task removal.

Configure `BUMBLECD_TELEMETRY` with trusted private endpoints that serve a dedicated tenant. Use HTTPS. Optional `ca_file` and `token_file` paths must be readable by the dashboard. Owners can see provider results directly, so redact logs and span names upstream. Configure retention, collectors and application tracing on the provider side.

```json
{
  "loki": {"url":"https://logs.example.org","token_file":"/run/secrets/logs","selector":"{job=\"bumblecd\"}"},
  "tempo": {"url":"https://traces.example.org","token_file":"/run/secrets/traces"}
}
```

**Operations → Cluster logs** uses the [Loki query API](https://grafana.com/docs/loki/latest/reference/loki-http-api/) for literal text and the [Tempo HTTP API](https://grafana.com/docs/tempo/latest/api_docs/) for a 32-digit hexadecimal OpenTelemetry trace ID. The timeline shows relative start and duration. The separate topology view reflects declared dependencies and the latest Swarm sample.

Configure `BUMBLECD_ALERT_RULES` as an object keyed by stable lowercase rule names.

For process monitoring, use a rule such as `{"service":12,"metric":"unexpected_processes","allow":["sh","nginx"],"above":0}`. The check reads Linux process names from `/proc` through the terminal adapter. Include the probe shell in the allow list. This samples up to 25 tasks per service and skips a reading when the sample is incomplete. It can miss short-lived processes and cannot verify binary identity.

```json
{
  "checkout-errors": {
    "service": 12, "metric": "errors", "minutes": 15, "above": 1,
    "mute_hours_utc": [2,3],
    "notify": [
      {"type":"discord","url":"https://discord.com/api/webhooks/REPLACE"},
      {"after_minutes":15,"email":"oncall@example.org"}
    ]
  }
}
```

The worker checks every minute. Metrics include request-weighted 5xx percentage (`errors`), mean `latency` in milliseconds, `requests` per second, `logs` with a literal `contains` filter and `secret_age_days` with a bound shared `setting` ID. Secret age measures the time since rotation, not provider expiry. Log thresholds use bounded Swarm tails. Missing measurements do not count as recovery. Repeated breaches update one incident. Acknowledgement stops subsequent escalation. Muted hours defer notification. Webhooks receive a text payload. Use `type: telegram` with a bot sendMessage URL and `chat_id`, or configure Django mail for email. Keep webhook credentials private.

For timestamp-based alerts set `expiry_field` on the external secret source. Name a field alongside the secret in the Vault KV data or AWS SecretString JSON, or a property on the Infisical secret object. Use a timezone-aware ISO timestamp such as `2027-03-01T00:00:00Z`. For AWS set `field` to select the value too. The next successful sync records the timestamp under **Shared values**. A changed value that has already expired is rejected. Set an alert on a service bound to that setting.

```json
{"payments-key":{"service":12,"setting":7,"metric":"secret_days_left","below":7,"notify":[{"email":"oncall@example.org"}]}}
```

The alert evaluates the latest stored version. It cannot confirm which version a running container uses. Missing timestamps give no reading. Use age alerts for providers without expiration metadata.

## Deployment controls and GitOps

**Restrict containers** requires a numeric non-root user, drops all Linux capabilities and makes the container root filesystem read-only. Use writable mounts for runtime data. A changed profile on the running service blocks automatic repair and raises an incident. Use standard single-container deployments for this policy. For Kubernetes choose `restricted: true`.

To keep multiple environments in one Stack, add an `environments` mapping. Each key uses project and environment slugs. Explicitly include every destination. An empty map selects base values. Overrides replace whole fields, including the complete environment variable map or resource limits. Keep credentials out of Git.

```yaml
apiVersion: bumblecd.io/v1
kind: Stack
metadata: {name: frontend}
services:
  web: {image: nginx:alpine, port: 80, replicas: 1}
environments:
  shop/staging: {}
  shop/production:
    web: {replicas: 3}
```

Under **Operations → Policies**, enable Owner approval for an environment. Pending deployments, recorded rollbacks and redeployments wait up to 24 hours. Review or reject them on the same tab. Changing a policy leaves existing pending requests in review. An Owner can approve their own request. Kubernetes plans require an Owner to apply them manually when review is enabled. Staged releases are unavailable under review or image checks.

Image checks support a single Swarm container pinned by SHA-256 digest. Install the trusted [Cosign](https://docs.sigstore.dev/cosign/verifying/verify/) and [Trivy](https://trivy.dev/docs/latest/supply-chain/sbom/) executables on the worker. Mount the trusted public key and configure `BUMBLECD_COSIGN_PUBLIC_KEY` on both processes. Configure scanner registry access separately. A failed check or unavailable tool blocks deployment. A passing critical-vulnerability scan saves a private CycloneDX file in `DATA_DIR/sboms`. The standard image does not bundle either executable.

Set `BUMBLECD_GITOPS_REPAIR_FLEETS` to a comma-separated allowlist of automatic Git Stack IDs. After 15 minutes at an unchanged revision, eligible image Stacks can reapply drift in image, command, user, port, replicas, CPU or memory. Drift in secrets, domains or connections needs a new review. Missing services, storage, templates, stopped services, autoscaling or a superseding deployment block repair. Existing Swarm rollback policy handles convergence failures. No Git history is rewritten.

### Pull-request previews

Use [the example workflow](cli/preview-workflow.yml) in the application repository. The protected preview environment needs a dedicated Kubernetes cluster with enforced NetworkPolicy, a wildcard DNS zone and certificate, registry access and a narrowly scoped operator identity. Do not grant preview workloads production secrets. Configure:

- A trusted **Build preview images** workflow producing same-repository pull-request images tagged with the head SHA. The preview job never checks out pull-request code.
- Secret `PREVIEW_KUBECONFIG`, variables `PREVIEW_CONTEXT`, `BUMBLECD_CLIENT_COMMIT` (a full trusted commit SHA) and `PREVIEW_CONFIG`. Use a public image repository or provide registry authentication separately.

```json
{"domain":"reviews.example.org","ingress_namespace":"edge","ingress_class":"nginx","services":{"web":{"image":"ghcr.io/example/web","port":8080}}}
```

The script accepts up to seven additional dependencies and requires immutable image digests. The example workflow resolves unpinned registry paths before calling it. It posts a plan, applies resources to an isolated namespace, waits for rollout, checks HTTPS and posts the result. Close events request deletion only for the matching namespace and ownership label. The example is inactive in this repository.

### Infrastructure providers

With a scoped plan token in `BUMBLECD_TOKEN` and matching HTTPS `BUMBLECD_URL`, the [Terraform provider](integrations/terraform) and [Pulumi dynamic provider](integrations/pulumi/bumblecd_plan.py) both apply one immutable, pre-reviewed Stack plan. Repeating a successful apply returns its deployment IDs. Changing the plan creates a new receipt. Destroy forgets the receipt and keeps services running.

Build with `go build -o terraform-provider-bumblecd` in `integrations/terraform` and use a local Terraform provider installation for `digglepress/bumblecd`. Configure `resource "bumblecd_stack_plan" "web"` with `dashboard` and `plan_id`. For Python Pulumi projects, install Pulumi 3, put this repository on PYTHONPATH and use `from integrations.pulumi.bumblecd_plan import StackPlan`, then `StackPlan("web", dashboard="https://console.example.org", plan_id=12)`. Neither provider saves the bearer token in the receipt.


## Kubernetes

In **Operations → Stack plans**, inspect a service in an applied Kubernetes Stack for rollout counters, pod status, restart counts, event reasons and recent main-container logs. Grant namespace-scoped list access to pods and events and get access to pods/log in addition to workload reads. These diagnostics are Owner-only. The dashboard filters the first 100 pods by Stack labels. Logs are limited to 100 lines and 32 KB. Treat logs as sensitive even when configured variable values are masked.

Set [named destinations](README.md#optional-kubernetes-target) in `BUMBLECD_KUBE_TARGETS` with one restricted service account per namespace. Add the following optional settings to a target to allow selected priorities and HTTPS routing.

```json
{"priorities":["interactive"],"ingress_suffix":"apps.example.org","ingress_class":"nginx","tls_secret":"apps-wildcard"}
```

In the Stack definition, put these settings on an individual service.

```yaml
placement:
  near: cache
  away: api
  spread: zone
  nodes: {disk: ssd}
  priority: interactive
  gpu: 1
ingress: api.apps.example.org
```

[Placement](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/) uses preferences for proximity, separation and spreading over `zone` or `node`. The node labels and GPU request are requirements. Remove any options you do not need. Use Stack service names for peers. Configure a GPU device plugin before requesting GPUs. Install the [Ingress controller](https://kubernetes.io/docs/concepts/services-networking/ingress/), TLS secret and DNS first. Hosts must be one level below the approved suffix. A service cannot combine ingress and `allowFrom`.

Set `batch: {}` for a Job or `batch: {schedule: "0 4 * * *", suspend: false, deadline: 1800, retries: 0}` for a [CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/). Schedules use UTC and forbid overlapping runs. Omit replicas, storage, ports, health checks, ingress and autoscaling for batch workloads. Use a new service name for a different workload kind or a new one-off Job.

### Delegated cluster tools

The **Cluster → Kubernetes** panel lists applied workloads for the configured API address and namespace. Owners can inspect workloads by default. Enable optional tools per named destination, for example by adding these properties to the destination object.

```json
{
  "tools": ["terminal", "rollback", "helm"],
  "members": {"42": ["view", "logs"]},
  "charts": {"web": "/opt/approved-charts/web"}
}
```

Members need `view`, the relevant operation in the target's member list and matching `kubernetes.*` permissions in Team. These grants cover the entire target. Use a separate namespace and account for each trust boundary. Treat terminal and Helm rights as access to workload secrets. Give the service account only the necessary Kubernetes RBAC permissions. Review audit entries for commands and changes.

Supply `kubectl` and Helm on the dashboard's PATH for enabled tools. The terminal runs a single shell command in a running main container. Output is capped at 32 KiB and the local command times out after 45 seconds. Check workload state before retrying. Pause automatic reconciliation before rolling a Deployment or StatefulSet back to a specific revision. Mount trusted chart directories read-only. Helm uses the configured chart key as the release name and skips hooks. A revision selects a Helm rollback.

### Operator CLI

Use [the operator CLI](cli/kube.py) with a local kubeconfig, explicit context and namespace. The local Kubernetes identity needs RBAC access to the requested operation. Run these commands from a trusted workstation.

```sh
python cli/kube.py --context east --namespace production list
python cli/kube.py --context east --namespace production events
python cli/kube.py --context east --namespace production logs POD --container main --follow
python cli/kube.py --context east --namespace production terminal POD --container main
python cli/kube.py --context east --namespace production status deployment/web
python cli/kube.py --context east --namespace production history deployment/web
python cli/kube.py --context east --namespace production rollback deployment/web --revision 2 --confirm deployment/web
python cli/kube.py --context east --namespace production helm web ./chart --values ./values.yaml
```

The [Helm command](https://helm.sh/docs/helm/helm_upgrade/) runs a server dry run by default. Review trusted local charts first. Supply `--confirm web` to install or upgrade. Keep desired configuration in sync after a rollback.

## Sign-in

Set `BUMBLECD_IDENTITY_PROVIDERS` to a JSON object. Register the exact HTTPS callback at the provider, mount the client secret and associate each provider subject with an existing active BumbleCD account. Keep an independent local Owner account for recovery. Test sign-in in a separate browser before enabling `federated_only` on a member.

```json
{"oidc":{"issuer":"https://id.example.org/realms/main","client_id":"bumblecd","secret_file":"/run/secrets/oidc","callback":"https://console.example.org/login/oidc/callback/","require_mfa":true,"members":{"SUBJECT":{"id":12,"username":"operator","federated_only":true}}}}
```

Use the provider's stable subject (`sub`) or the [GitHub numeric user ID](https://docs.github.com/en/rest/users/users) as the member key. No accounts are created automatically. For [Google](https://developers.google.com/identity/openid-connect/openid-connect) or GitHub, use `google` or `github` as the provider key and in the callback path. Omit the issuer. When `require_mfa` is enabled the identity token must include `mfa` in its `amr` list. GitHub sign-in cannot satisfy that check.

### Local authentication

Use **Account** over HTTPS to add an authenticator app or a discoverable passkey. Keep a separate recovery Owner. Enrollment requires the account password. Passkeys require browser support, user verification and a stable dashboard hostname. A configured authenticator code is required for both password and passkey sign-in. Each code works once per 30-second window. Set `federated_only` on a member mapping to disable that account's local sign-in and enrollment.

### Directory and SAML sign-in

Add the desired entries to `BUMBLECD_IDENTITY_PROVIDERS`. Match each existing user by numeric ID and username. Verify the mapping with a test account before restricting an Owner.

```json
{
  "ldap": {
    "host": "directory.example.org", "port": 636, "ca_file": "/run/secrets/ldap-ca.pem",
    "members": {"alice": {"id": 12, "username": "alice", "dn": "uid=alice,ou=users,dc=example,dc=org"}}
  },
  "saml": {
    "settings_file": "/run/secrets/saml.json",
    "members": {"persistent-name-id": {"id": 13, "username": "sam", "federated_only": true}}
  }
}
```

LDAP binds over TLS with the mapped DN. Enroll an authenticator before requiring MFA for LDAP. For SAML, provide a [python3-saml settings file](https://github.com/SAML-Toolkits/python3-saml) with the IdP certificate, HTTPS sign-in URL and the exact dashboard URL ending in `/login/saml/consume/` as the assertion consumer. Start sign-in from BumbleCD. Both the response and assertion must be signed. Configure `require_mfa` and trusted `mfa_contexts` for SAML members with a local authenticator. The SAML session uses a short-lived, single-use request binding.

## Delegation

On the central dashboard, a named entry in `BUMBLECD_SWARM_TARGETS` can include `"members":{"42":"view","56":"deploy"}`. Keys are local member IDs. Both roles require `projects.view`. Deployment also requires `services.add_deployment`, `"deploy":true` on the destination and a remote token with read and deploy scopes. Restrict the token to services suitable for every listed member. Owners can inspect all configured destinations.

Use **Cluster** to select a peer. Owners can also use **Operations → Remote Swarms**. A review is valid for five minutes and tied to the requesting user. Refresh the service list when the destination or reviewed service changes.
