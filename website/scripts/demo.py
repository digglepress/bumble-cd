"""Run a disposable documentation fixture. Call from capture.mjs only."""
import os
import sys
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
preview = sys.argv[2] == "preview"
prefix = "BUMBLECD_" if (ROOT / "config/environment.py").exists() else "WAGGLE_"


def seed():
    from django.contrib.auth import get_user_model
    from django.utils.timezone import now

    from apps.deployments.models import (
        Application,
        BackupStorageConnection,
        DatabaseBackupRun,
        DatabaseBackupSchedule,
        Deployment,
        Environment,
        Project,
        SourceConnection,
    )
    from apps.deployments.services import make_spec, snapshot
    from apps.servers.models import Server
    from orchestrator.fake import FakeOrchestrator

    get_user_model().objects.create_superuser("demo", password=os.environ["DEMO_PASSWORD"])
    engine = FakeOrchestrator()
    engine.add_node("manager", role="manager", address="192.0.2.10")
    cluster = engine.set_swarm()
    for i in (1, 2):
        node = engine.add_node(f"worker-0{i}", address=f"192.0.2.{10 + i}")
        Server.objects.create(name=node.hostname, address=node.address, status="ready", role="worker",
                              cluster_id=cluster.cluster_id, swarm_node_id=node.id)
    shop = Project.objects.create(name="Storefront", slug="storefront")
    scope = Environment.objects.create(name="Staging", slug="staging", project=shop)
    for name in ("Production", "Testing"):
        Environment.objects.create(name=name, slug=name.lower(), project=shop)
    hub = SourceConnection.objects.create(kind="registry", name="Docker Hub", host="docker.io")
    SourceConnection.objects.create(kind="git", name="Storefront", host="github.com", oauth_provider="github")
    web = Application.objects.create(slug="storefront-web", scope=scope, image="nginx:alpine",
                                     replicas=2, port=80, connection=hub, cpu_millicores=500, memory_mb=256)
    for host in ("shop.example.org", "www.shop.example.org"):
        web.domains.create(hostname=host)
    db = Application.objects.create(slug="orders-db", scope=scope, image="postgres:17", port=5432,
        database_engine="postgres", environment={"POSTGRES_DB": "orders", "POSTGRES_USER": "store",
        "POSTGRES_PASSWORD": os.environ["DEMO_PASSWORD"]},
        volumes=[{"name": "data", "target": "/var/lib/postgresql/data"}])
    cache = Application.objects.create(slug="sessions", scope=scope, image="redis:7-alpine", port=6379,
        database_engine="redis", environment={prefix+"DB_PASSWORD": os.environ["DEMO_PASSWORD"]},
        volumes=[{"name": "data", "target": "/data"}])
    assets = Application.objects.create(slug="assets", scope=scope, image="httpd:alpine", port=80, connection=hub)
    for index, app in enumerate((cache, db, assets, web)):
        job = Deployment.objects.create(application=app, image=app.image, spec=snapshot(app), state="submitted")
        engine.create_service(make_spec(job, app.image))
        if hasattr(app, "probes"):
            from apps.deployments.models import ServiceRuntime
            ServiceRuntime.objects.create(application=app, applied=job)
        Deployment.objects.filter(pk=job.pk).update(created_at=now()-timedelta(minutes=46-index*12))
    bucket = BackupStorageConnection.objects.create(name="Offsite backups", bucket="storefront-snapshots")
    DatabaseBackupSchedule.objects.create(application=db, storage_connection=bucket,
                                           next_run=now()+timedelta(hours=8))
    for i in (3, 2, 1):
        item = DatabaseBackupRun.objects.create(application=db, state="ready", storage_connection=bucket,
            size=5602189-24410*i, storage_key=f"orders-{i}.sql.gz")
        DatabaseBackupRun.objects.filter(pk=item.pk).update(created_at=now()-timedelta(days=i))
    if hasattr(web, "probes"):
        from apps.deployments.models import ResourceSample
        for i in range(36):
            point = now()-timedelta(seconds=30*(35-i))
            ResourceSample.objects.create(collected_at=point, application=web, data={
                "deployment": str(job.pk), "desired": 2, "requests": 12+i % 8,
                "latency": 38+i % 7, "errors": 0, "replicas": {f"web-{n}": {
                    "slot": n, "memory": 54+n*i, "cpu": 120+((i*n) % 7)*25,
                    "rx_rate": 560+i*22, "tx_rate": 1220-i*14} for n in (1,2)}})


with TemporaryDirectory(prefix="site-demo-") as temp:
    for key in list(os.environ):
        if key.startswith(("BUMBLECD_", "WAGGLE_")):
            del os.environ[key]
    os.environ.update({prefix + key: value for key, value in {
        "DATA_DIR":temp, "DATABASE_URL":"", "ORCHESTRATOR":"orchestrator.fake:FakeOrchestrator",
        "ALLOWED_HOSTS":"127.0.0.1", "BUILD_VERSION":"" if preview else sys.argv[2],
    }.items()})
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings.dev"
    import django
    django.setup()
    from django.core.management import call_command
    call_command("migrate", interactive=False, verbosity=0)
    seed()
    call_command("runserver", "127.0.0.1:"+sys.argv[3], use_reloader=False)
