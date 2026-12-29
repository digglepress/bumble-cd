import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from apps.core.fields import EncryptedJSONField, EncryptedTextField
from apps.core.models import TimeStampedModel


class Project(TimeStampedModel):
    name = models.CharField(max_length=80)
    slug = models.SlugField(max_length=80, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Environment(TimeStampedModel):
    admission = models.JSONField(default=dict, blank=True)
    admission_revision = models.PositiveIntegerField(default=0)
    private_network = models.BooleanField(default=True)
    max_services = models.PositiveIntegerField(null=True, blank=True)
    max_cpu_millicores = models.PositiveIntegerField(null=True, blank=True)
    max_memory_mb = models.PositiveIntegerField(null=True, blank=True)
    max_volumes = models.PositiveIntegerField(null=True, blank=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="environments")
    name = models.CharField(max_length=80)
    slug = models.SlugField(max_length=80)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(
            fields=["project", "slug"], name="environment_slug_per_project",
        )]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.private_network:
            SwarmNetwork.objects.get_or_create(owner=self)


class SwarmNetwork(TimeStampedModel):
    # An environment owns exactly one protected overlay. Its name follows
    # the installation prefix, including on installations upgraded from Waggle.
    owner = models.OneToOneField(Environment, null=True, on_delete=models.CASCADE, related_name="overlay")
    name = models.SlugField(max_length=50, null=True, blank=True, unique=True)
    description = models.CharField(max_length=300, blank=True)
    subnet = models.CharField(max_length=18, blank=True)
    gateway = models.GenericIPAddressField(protocol="IPv4", null=True)
    encrypted = models.BooleanField(default=False)
    attachable = models.BooleanField(default=False)
    docker_id = models.CharField(max_length=80, blank=True)
    identity = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    @property
    def docker_name(self):
        from django.conf import settings
        if self.owner_id:
            return f"{settings.OBJECT_PREFIX}-env-{self.owner_id}"
        return f"{settings.OBJECT_PREFIX}-net-{self.identity.hex}"

    def __str__(self):
        return self.name or f"{self.owner.project.name} / {self.owner.name}"


class EnvironmentNetwork(TimeStampedModel):
    environment = models.ForeignKey(Environment, on_delete=models.CASCADE, related_name="network_links")
    network = models.ForeignKey(SwarmNetwork, on_delete=models.PROTECT, related_name="environment_links")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["environment", "network"], name="unique_environment_network")]


class ServiceNetwork(TimeStampedModel):
    application = models.ForeignKey("Application", on_delete=models.CASCADE, related_name="network_links")
    network = models.ForeignKey(SwarmNetwork, on_delete=models.PROTECT, related_name="service_links")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["application", "network"], name="unique_service_network")]


class NetworkPolicy(TimeStampedModel):
    revision = models.PositiveIntegerField(default=0)
    groups = models.JSONField(default=list)


class PolicyAgent(models.Model):
    node = models.CharField(max_length=64, primary_key=True)
    token_hash = models.CharField(max_length=64)
    seen = models.DateTimeField(null=True)
    applied = models.CharField(max_length=64, blank=True)
    desired = models.CharField(max_length=64, blank=True)
    revision = models.PositiveIntegerField(default=0)
    failed = models.BooleanField(default=False)

    def __str__(self):
        return self.node


class TrafficSettings(TimeStampedModel):
    application = models.OneToOneField("Application", on_delete=models.CASCADE, related_name="traffic")
    revision = models.PositiveIntegerField(default=0)
    private = models.JSONField(default=dict)
    gateway = EncryptedJSONField(default=dict)
    certificate = models.TextField(blank=True)
    private_key = EncryptedTextField(blank=True)
    status = models.CharField(max_length=200, blank=True)
    # Retain pending cleanups across controller restarts and Swarm updates.
    secrets = models.JSONField(default=list)


class GitOAuthClient(TimeStampedModel):
    provider = models.CharField(max_length=16, unique=True)
    client_id = models.CharField(max_length=255)
    client_secret = EncryptedTextField()


class SourceConnection(TimeStampedModel):
    class Kind(models.TextChoices):
        GIT = "git", "Git provider"
        REGISTRY = "registry", "Docker registry"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    name = models.CharField(max_length=100)
    host = models.CharField(max_length=260)
    username = models.CharField(max_length=150, blank=True)
    credential = EncryptedTextField(blank=True)
    registry_namespace = models.CharField(max_length=180, blank=True)
    oauth_provider = models.CharField(max_length=16, blank=True)
    oauth_account = models.CharField(max_length=128, blank=True)
    oauth_redirect_uri = models.URLField(max_length=500, blank=True)
    oauth_refresh_token = EncryptedTextField(blank=True)
    oauth_expires_at = models.DateTimeField(null=True, blank=True)
    oauth_refresh_lease = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(
            fields=["oauth_provider", "oauth_account"], condition=~models.Q(oauth_provider=""),
            name="unique_git_oauth_account",
        )]

    def __str__(self):
        return f"{self.name} ({self.host})"


class BackupStorageConnection(TimeStampedModel):
    """An S3-compatible object store used for database backup archives."""

    storage_service = models.ForeignKey("Application", on_delete=models.PROTECT, null=True, blank=True, related_name="bucket_connections")
    name = models.CharField(max_length=100, unique=True)
    endpoint = models.URLField(max_length=500, blank=True)
    bucket = models.CharField(max_length=255)
    region = models.CharField(max_length=64, default="us-east-1")
    prefix = models.CharField(max_length=300, blank=True)
    access_key_id = models.CharField(max_length=255)
    secret_access_key = EncryptedTextField()
    path_style = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Tag(models.Model):
    name = models.SlugField(max_length=36, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class TerminalAccess(models.Model):
    """Optional explicit SSH configuration for a Swarm node."""

    server = models.OneToOneField("servers.Server", on_delete=models.CASCADE)
    port = models.PositiveIntegerField(default=2222)
    fingerprint = models.CharField(max_length=64)
    private_key = EncryptedTextField()

    def __str__(self):
        return f"Terminal access for node {self.server_id}"


class Application(TimeStampedModel):
    minimum_available = models.PositiveSmallIntegerField(default=0)
    scope = models.ForeignKey(Environment, on_delete=models.PROTECT, related_name="services")
    connection = models.ForeignKey(SourceConnection, null=True, blank=True, on_delete=models.PROTECT)
    backup_storage = models.ForeignKey(
        BackupStorageConnection, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="database_applications",
    )
    build_registry = models.ForeignKey(
        SourceConnection, null=True, blank=True, on_delete=models.PROTECT, related_name="build_services",
    )
    legacy_service_name = models.BooleanField(default=False, editable=False)
    slug = models.SlugField(
        max_length=40,
        validators=[RegexValidator(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")],
    )
    image = models.CharField(max_length=300, blank=True)
    database_engine = models.CharField(max_length=24, blank=True, editable=False)
    template_key = models.CharField(max_length=32, blank=True, editable=False)
    template_revision = models.PositiveIntegerField(default=1, editable=False)
    database_dependency = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="consumers")
    assigned_members = models.ManyToManyField("auth.User", blank=True, related_name="managed_resources")
    persistent_acl = models.BooleanField(default=False)

    @property
    def backup_schedule(self):
        return self.backup_schedules.get(database_name="")

    @property
    def engine(self):
        return self.database_engine or self.template_key

    database_node_id = models.CharField(max_length=64, blank=True, editable=False)
    database_webhook_digest = models.CharField(max_length=64, blank=True, editable=False)
    repository = models.URLField(max_length=300, blank=True)
    revision = models.CharField(max_length=40, blank=True)
    git_branch = models.CharField(max_length=255, blank=True)
    build_target = models.CharField(max_length=100, blank=True)
    build_context = models.CharField(max_length=300, blank=True)
    dockerfile = models.CharField(max_length=300, blank=True)
    container_command = models.JSONField(null=True, blank=True)
    container_entrypoint = models.JSONField(null=True, blank=True)
    container_workdir = models.CharField(max_length=300, blank=True)
    container_user = models.CharField(max_length=100, blank=True)
    container_init = models.BooleanField(default=False)
    workload = EncryptedJSONField(default=dict, blank=True, editable=False)
    workload_revision = models.PositiveIntegerField(default=0, editable=False)
    submodule_connections = models.ManyToManyField(SourceConnection, blank=True, related_name="+")
    port = models.PositiveIntegerField(
        default=8080, validators=[MinValueValidator(1), MaxValueValidator(65535)]
    )
    global_mode = models.BooleanField(default=False)
    recreate = models.BooleanField(default=False)
    replicas = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(100)]
    )
    memory_mb = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(16)]
    )
    cpu_millicores = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1)]
    )
    reserve_memory_mb = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(6)])
    reserve_cpu_millicores = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    node_role = models.CharField(max_length=7, blank=True, choices=[("worker", "Workers only"), ("manager", "Managers only")])
    required_labels = models.CharField(max_length=512, blank=True)
    spread_by = models.CharField(max_length=63, blank=True)
    max_per_node = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(100)])
    probes = EncryptedJSONField(default=dict, blank=True)
    healthcheck = models.CharField(max_length=500, blank=True)
    health_interval = models.PositiveIntegerField(default=15, validators=[MinValueValidator(1)])
    health_timeout = models.PositiveIntegerField(default=5, validators=[MinValueValidator(1)])
    health_start_period = models.PositiveIntegerField(default=10)
    health_retries = models.PositiveIntegerField(default=3, validators=[MinValueValidator(1)])
    environment = EncryptedJSONField(default=dict, blank=True)
    environment_meta = EncryptedJSONField(default=dict, blank=True)
    volumes = models.JSONField(default=list, blank=True)
    tags = models.ManyToManyField(Tag, blank=True)

    class Meta:
        ordering = ["slug"]
        constraints = [models.UniqueConstraint(
            fields=["scope", "slug"], name="service_slug_per_environment",
        )]

    def __str__(self):
        return self.slug


class ServiceDomain(models.Model):
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="domains")
    hostname = models.CharField(max_length=253, unique=True)
    target_port = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(65535)])
    path_prefix = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["hostname"]

    def __str__(self):
        return self.hostname


class Deployment(TimeStampedModel):
    class Operation(models.TextChoices):
        DEPLOY = "deploy", "Deploy"
        ROLLBACK = "rollback", "Rollback"
        DELETE = "delete", "Delete"
        STOP = "stop", "Stop"
        RESTART = "restart", "Restart"
        NO_CACHE = "no_cache", "Redeploy without cache"

    class State(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        CONVERGING = "converging", "Waiting for tasks"
        PREVIEW = "preview", "Candidate"
        SUBMITTED = "submitted", "Deployed"
        FAILED = "failed", "Failed"

    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="deployments")
    operation = models.CharField(max_length=12, choices=Operation.choices, default=Operation.DEPLOY)
    approval = models.CharField(max_length=10, blank=True, default="")
    state = models.CharField(max_length=16, choices=State.choices, default=State.QUEUED)
    spec = EncryptedJSONField()
    image = models.CharField(max_length=400, blank=True)
    error = models.TextField(blank=True)
    rollback_target = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["application"],
                condition=models.Q(state__in=["queued", "running", "converging"]),
                name="one_active_deployment_per_application",
            )
        ]

    @property
    def status_label(self):
        if self.approval == "pending" and self.state == self.State.QUEUED:
            return "Awaiting approval"
        if self.state == self.State.SUBMITTED and self.operation == self.Operation.STOP:
            return "Stopped"
        if self.state == self.State.SUBMITTED and self.operation == self.Operation.RESTART:
            return "Restarted"
        return self.get_state_display()


#: A deployment in one of these states is still being worked on.
ACTIVE_DEPLOYMENT_STATES = (
    Deployment.State.QUEUED,
    Deployment.State.RUNNING,
    Deployment.State.CONVERGING,
)


class ServiceRuntime(models.Model):
    network_state = models.CharField(max_length=20, blank=True)
    network_revision = models.PositiveIntegerField(default=0)

    class Policy(models.TextChoices):
        AUTO = "automatic", "Automatic"
        MONITOR = "monitor", "Monitor only"
        PAUSED = "paused", "Paused"

    application = models.OneToOneField(Application, on_delete=models.CASCADE, related_name="runtime")
    # Only a successful deploy/rollback can move this pointer. Never read working drafts.
    applied = models.ForeignKey(Deployment, null=True, on_delete=models.SET_NULL)
    policy = models.CharField(max_length=16, choices=Policy.choices, default=Policy.AUTO)
    stopped = models.BooleanField(default=False)
    state = models.CharField(max_length=40, default="pending")
    message = models.CharField(max_length=500, blank=True)
    checked_at = models.DateTimeField(null=True)
    attempts = models.PositiveIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)
    replicas = models.JSONField(default=dict)
    scaling = models.JSONField(default=dict)
    scaling_revision = models.PositiveIntegerField(default=0)
    target_replicas = models.PositiveSmallIntegerField(null=True)
    # A pending decrease must not free capacity until Swarm confirms convergence.
    previous_replicas = models.PositiveSmallIntegerField(null=True)
    scaled_at = models.DateTimeField(null=True)
    scaling_status = models.CharField(max_length=240, blank=True)

    def __str__(self):
        return f"{self.application} ({self.state})"


class DemandSignal(models.Model):
    application = models.OneToOneField(Application, on_delete=models.CASCADE)
    deployment = models.ForeignKey(Deployment, on_delete=models.CASCADE)
    metric = models.CharField(max_length=32)
    value = models.FloatField()
    observed = models.DateTimeField()
    idle_since = models.DateTimeField(null=True)

    def __str__(self):
        return f"{self.application_id} / {self.metric}"


class SavedLogSearch(TimeStampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=60)
    scope = models.ForeignKey(Environment, null=True, on_delete=models.CASCADE)
    filters = EncryptedJSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "name"], name="unique_owner_log_search")]


class Incident(TimeStampedModel):
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="incidents")
    code = models.CharField(max_length=80)
    message = models.CharField(max_length=500)
    occurrences = models.PositiveIntegerField(default=1)
    acknowledged_at = models.DateTimeField(null=True)
    resolved_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["application", "code"], condition=models.Q(resolved_at=None), name="one_open_incident",
        )]


class SharedSetting(TimeStampedModel):
    name = models.CharField(max_length=100)
    scope = models.CharField(max_length=64)
    secret = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "name"], name="unique_setting_scope")]

    def __str__(self):
        return self.name


class SettingVersion(models.Model):
    setting = models.ForeignKey(SharedSetting, on_delete=models.CASCADE, related_name="versions")
    expires_at = models.DateTimeField(null=True, blank=True)
    value = EncryptedJSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    token = models.UUIDField(default=uuid.uuid4, unique=True)

    def __str__(self):
        return f"{self.setting_id} / {self.pk}"


class SettingBinding(models.Model):
    setting = models.ForeignKey(SharedSetting, on_delete=models.PROTECT, related_name="bindings")
    service = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="bindings")
    target = models.CharField(max_length=180)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["service", "target"], name="one_setting_per_target")]

    def __str__(self):
        return self.target


class StorageVolume(TimeStampedModel):
    name = models.SlugField(max_length=60, unique=True)
    source = models.CharField(max_length=160, unique=True)
    node = models.CharField(max_length=64)
    driver = models.CharField(max_length=64, default="local")
    options = EncryptedJSONField(default=dict)
    usage_bytes = models.BigIntegerField(null=True)
    service = models.ForeignKey(Application, null=True, on_delete=models.SET_NULL, related_name="storage")
    target = models.CharField(max_length=180, blank=True)
    generation = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=40, default="available")

    def __str__(self):
        return self.name


class VolumeArchive(TimeStampedModel):
    storage_connection = models.ForeignKey(BackupStorageConnection, null=True, on_delete=models.PROTECT)
    storage_key = models.CharField(max_length=1024, blank=True)
    volume = models.ForeignKey(StorageVolume, on_delete=models.PROTECT, related_name="archives")
    token = models.UUIDField(default=uuid.uuid4, unique=True)
    size = models.BigIntegerField(default=0)
    checksum = models.CharField(max_length=64)

    def __str__(self):
        return f"{self.volume_id} archive {self.pk}"


class ArchiveCheck(TimeStampedModel):
    database = models.OneToOneField("DatabaseBackupRun", null=True, on_delete=models.CASCADE)
    volume = models.OneToOneField(VolumeArchive, null=True, on_delete=models.CASCADE)
    state = models.CharField(max_length=20, default="queued")
    message = models.CharField(max_length=240, blank=True)
    generation = models.PositiveIntegerField(default=0)


class IdleWorker(models.Model):
    node = models.CharField(primary_key=True, max_length=128)
    instance = models.CharField(max_length=128)
    since = models.DateTimeField()
    sampled = models.DateTimeField()

    def __str__(self):
        return self.node


class ClusterReport(TimeStampedModel):
    name = models.SlugField(unique=True, max_length=64)
    revision = models.PositiveIntegerField(default=0)
    state = models.CharField(max_length=24, default="idle")
    message = models.CharField(max_length=240, blank=True)
    members = models.JSONField(default=list)
    checked = models.DateTimeField(null=True)


class StatefulSet(TimeStampedModel):
    scope = models.ForeignKey(Environment, on_delete=models.PROTECT)
    name = models.SlugField(max_length=32)
    registry = models.ForeignKey(SourceConnection, on_delete=models.PROTECT)
    template = EncryptedJSONField()
    desired = models.PositiveSmallIntegerField()
    revision = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=24, default="applying")
    message = models.CharField(max_length=256, blank=True)
    pending = models.ForeignKey(Deployment, null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "name"], name="stateful_per_scope")]


class StatefulReplica(models.Model):
    group = models.ForeignKey(StatefulSet, related_name="members", on_delete=models.PROTECT)
    ordinal = models.PositiveSmallIntegerField()
    service = models.OneToOneField(
        Application, on_delete=models.PROTECT, related_name="stateful_member"
    )
    volume = models.OneToOneField(
        StorageVolume, on_delete=models.PROTECT, related_name="stateful_member"
    )
    applied_revision = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["group", "ordinal"], name="unique_stateful_slot")
        ]

    def __str__(self):
        return f"{self.group.name}-{self.ordinal}"


class Fleet(TimeStampedModel):
    name = models.SlugField(max_length=60)
    scope = models.ForeignKey(Environment, on_delete=models.PROTECT, related_name="fleets")
    author = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)
    repository = models.CharField(max_length=300, blank=True)
    connection = models.ForeignKey(SourceConnection, null=True, on_delete=models.PROTECT)
    branch = models.CharField(max_length=200, default="main")
    revision = models.CharField(max_length=40, blank=True)
    automatic = models.BooleanField(default=False)
    checked = models.DateTimeField(null=True)
    message = models.CharField(max_length=250, blank=True)
    members = models.ManyToManyField(Application, blank=True, related_name="fleets")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["name", "scope"], name="unique_fleet_scope")]

    def __str__(self):
        return self.name


class FleetPlan(TimeStampedModel):
    fleet = models.ForeignKey(Fleet, on_delete=models.CASCADE, related_name="plans")
    manifest = EncryptedJSONField()
    revision = models.CharField(max_length=40, blank=True)
    applied_at = models.DateTimeField(null=True)
    preview = models.JSONField(default=list)
    deployments = models.JSONField(default=list)

    def __str__(self):
        return f"Plan {self.pk}"


class Rollout(TimeStampedModel):
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="rollouts")
    candidate = models.OneToOneField(Deployment, on_delete=models.CASCADE, related_name="rollout")
    baseline = models.ForeignKey(Deployment, on_delete=models.CASCADE, related_name="+")
    state = models.CharField(max_length=32, default="pending")
    weight = models.PositiveSmallIntegerField(default=0)
    requested = models.PositiveSmallIntegerField(default=0)
    threshold = models.PositiveSmallIntegerField(default=5)
    counters = models.JSONField(default=list)
    finished = models.BooleanField(default=False)
    message = models.CharField(max_length=250, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["application"], condition=models.Q(finished=False),
                                               name="one_preview_per_service")]

    def __str__(self):
        return f"Rollout {self.pk}"


class ServiceJob(TimeStampedModel):
    application = models.ForeignKey(Application, related_name="jobs", on_delete=models.CASCADE)
    name = models.SlugField(max_length=60)
    command = EncryptedJSONField()
    schedule = models.CharField(max_length=100, blank=True)
    timeout = models.PositiveIntegerField(default=600)
    enabled = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)
    author = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)
    last_slot = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["application", "name"], name="service_job_name")
        ]

    def __str__(self):
        return f"{self.application} / {self.name}"


class ServiceJobRun(models.Model):
    # The run outlives edits and deletion of its definition.
    job = models.ForeignKey(ServiceJob, null=True, on_delete=models.SET_NULL, related_name="runs")
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="job_runs")
    deployment = models.ForeignKey(Deployment, null=True, on_delete=models.SET_NULL)
    actor = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(max_length=60)
    command = EncryptedJSONField()
    timeout = models.PositiveIntegerField()
    scheduled_for = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    state = models.CharField(max_length=16, default="queued")
    result = models.CharField(max_length=16, blank=True)
    cancel_requested = models.BooleanField(default=False)
    exit_code = models.IntegerField(null=True)
    message = models.CharField(max_length=240, blank=True)
    output = EncryptedJSONField(default=str, blank=True)

    class Meta:
        ordering = ["-pk"]
        indexes = [models.Index(fields=["application", "finished_at"], name="app_job_runs")]
        constraints = [
            models.UniqueConstraint(fields=["job"], condition=models.Q(finished_at__isnull=True),
                                    name="one_active_service_job"),
            models.UniqueConstraint(fields=["job", "scheduled_for"], name="service_job_slot"),
        ]

    def __str__(self):
        return f"{self.name} #{self.pk} ({self.state})"


class ResourceSample(models.Model):
    # One cluster snapshot plus one compact record per deployed service per sweep.
    application = models.ForeignKey(Application, null=True, on_delete=models.CASCADE, related_name="samples")
    collected_at = models.DateTimeField(db_index=True)
    data = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(fields=["application", "-collected_at"], name="recent_resource_samples")]

    def __str__(self):
        return f"{self.application_id or 'cluster'} at {self.collected_at}"


class ClusterEvent(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    application = models.ForeignKey(Application, null=True, on_delete=models.CASCADE, related_name="events")
    node = models.CharField(max_length=128, blank=True)
    code = models.CharField(max_length=64)
    level = models.CharField(max_length=12, default="info")
    message = models.CharField(max_length=500)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["application", "-id"], name="service_event_recent")]

    def __str__(self):
        return f"{self.code}: {self.message}"


class Stack(TimeStampedModel):
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=500, blank=True)
    creator = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)
    members = models.ManyToManyField("auth.User", related_name="assigned_stacks", blank=True)
    source = models.ForeignKey(Application, null=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=32)
    revision = models.PositiveIntegerField(default=1)

    def __str__(self):
        return self.name


class StackVersion(models.Model):
    stack = models.ForeignKey(Stack, related_name="versions", on_delete=models.CASCADE)
    number = models.PositiveIntegerField()
    definition = EncryptedJSONField()
    notes = models.CharField(max_length=500, blank=True)
    author = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [models.UniqueConstraint(fields=["stack", "number"], name="stack_revision")]

    def __str__(self):
        return f"{self.stack} v{self.number}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Stack versions are immutable.")
        return super().save(*args, **kwargs)


class StackRun(models.Model):
    version = models.ForeignKey(StackVersion, related_name="runs", on_delete=models.CASCADE)
    actor = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)
    plan = EncryptedJSONField(null=True)
    deploy = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    applied_at = models.DateTimeField(null=True)

    def __str__(self):
        return f"Stack run #{self.pk}"


class StackInstance(models.Model):
    run = models.ForeignKey(StackRun, related_name="instances", on_delete=models.CASCADE)
    service = models.OneToOneField(Application, on_delete=models.CASCADE)
    overrides = EncryptedJSONField()
    deployment = models.ForeignKey(Deployment, on_delete=models.SET_NULL, null=True)

    def __str__(self):
        return f"{self.run} · {self.service}"


class DatabaseBackupSchedule(models.Model):
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="backup_schedules")
    database_name = models.CharField(max_length=64, blank=True)
    storage_connection = models.ForeignKey(BackupStorageConnection, null=True, blank=True, on_delete=models.PROTECT)
    enabled = models.BooleanField(default=True)

    interval_hours = models.PositiveSmallIntegerField(default=24, choices=[(1, "Hourly"), (24, "Daily"), (168, "Weekly")])
    next_run = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["application", "database_name"], name="database_schedule")]

    def __str__(self):
        return f"Database backup schedule for {self.application_id}"


class DatabaseBackupRun(TimeStampedModel):
    class State(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        READY = "ready", "Completed"
        FAILED = "failed", "Failed"

    application = models.ForeignKey(Application, on_delete=models.PROTECT, related_name="backup_runs")
    storage_connection = models.ForeignKey(
        BackupStorageConnection, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="backup_runs",
    )
    database_name = models.CharField(max_length=64, blank=True)
    source = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT)
    target = models.CharField(max_length=32, blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.QUEUED)
    size = models.PositiveBigIntegerField(default=0)
    checksum = models.CharField(max_length=64, blank=True)
    storage_key = models.CharField(max_length=500, blank=True)
    error = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["application"], condition=models.Q(state__in=["queued", "running"]),
                name="one_active_database_backup_run",
            ),
        ]
