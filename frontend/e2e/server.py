import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


def seed_workspace():
    from django.contrib.auth import get_user_model

    from apps.deployments.models import Application, Environment, Project, SourceConnection
    from apps.servers.models import Server
    from orchestrator.fake import FakeOrchestrator

    engine = FakeOrchestrator()
    cluster = engine.set_swarm()
    worker = engine.add_node("worker-101", labels={"zone": "north"})
    Server.objects.create(pk=101, name=worker.hostname, address=worker.address, status="ready",
                          role="worker", cluster_id=cluster.cluster_id, swarm_node_id=worker.id)

    get_user_model().objects.create_superuser("browser-operator", password="local-browser-test-password")
    for member in ("browser-member", "browser-peer"):
        get_user_model().objects.create_user(member, password="local-browser-test-password", is_staff=True)
    project = Project.objects.create(name="Example project", slug="example")
    scope = Environment.objects.create(name="Staging", project=project, slug="staging")
    registry = SourceConnection.objects.create(name="Docker Hub", kind="registry", host="docker.io")
    for provider, name, host in (
        ("github", "Example GitHub", "github.com"), ("gitlab", "Example GitLab", "gitlab.com"),
    ):
        SourceConnection.objects.create(
            name=name, kind="git", host=host, oauth_provider=provider, oauth_account="browser-fixture",
            credential="browser-fixture",
        )
    Application.objects.create(scope=scope, slug="demo-service", image="nginx:alpine", connection=registry)
    Application.objects.create(scope=scope, slug="demo-database", image="postgres:17", database_engine="postgres")
    seed_metrics(scope, registry)

    if os.environ.get("ANNOUNCEMENT_DIR"):
        from apps.core import upgrades

        inventory = Project.objects.create(name="Inventory", slug="inventory")
        stock = Environment.objects.create(name="Staging", project=inventory, slug="staging")
        Application.objects.create(scope=stock, slug="stock-db", image="postgres:17", database_engine="postgres")
        shop = Project.objects.create(name="Storefront", slug="storefront")
        staging = Environment.objects.create(name="Staging", project=shop, slug="staging")
        for name in ("storefront-api", "email-worker"):
            Application.objects.create(scope=staging, slug=name, image="nginx:alpine", connection=registry)

        # Never contact the host upgrade bridge or GitHub for a release capture.
        upgrades.BRIDGE = Path(os.environ["BUMBLECD_DATA_DIR"]) / "bridge"
        (upgrades.BRIDGE / "requests").mkdir(parents=True)
        status = upgrades.BRIDGE / "status"
        status.mkdir()
        # Show the safety pause on the way to the release being announced.
        target = os.environ.get("BUMBLECD_BUILD_VERSION", "")
        if not upgrades.release_order(target):
            target = "v1.3.1"
        upgrades.BUILD_TAG = "v1.3.0" if upgrades.release_order(target) > (1, 3, 0) else "v1.2.0"
        (status / "state").write_text(f"paused {target}")
        (status / "settings").write_text("deploy.example.org 0 384m")
        upgrades.latest_release = lambda **kwargs: upgrades.BUILD_TAG


def seed_metrics(scope, registry):
    from datetime import timedelta

    from django.utils import timezone

    from apps.deployments.models import (
        Application,
        Deployment,
        ResourceSample,
        ServiceJobRun,
        ServiceRuntime,
    )
    from apps.deployments.services import snapshot

    app = Application.objects.create(
        slug="metrics-test", scope=scope, connection=registry, image="nginx:alpine",
        cpu_millicores=500, memory_mb=256,
    )
    job = Deployment.objects.create(application=app, state="submitted", image=app.image, spec=snapshot(app))
    ServiceRuntime.objects.create(application=app, applied=job)
    ServiceJobRun.objects.create(
        application=app, deployment=job, name="daily-report", command="echo report-ready",
        timeout=600, finished_at=timezone.now(), state="succeeded", exit_code=0, output="report-ready",
    )
    for index in range(12):
        stamp = timezone.now() - timedelta(seconds=(11 - index) * 30)
        ResourceSample.objects.create(collected_at=stamp, data={"nodes": {"node": {
            "name": "worker-101", "state": "ready", "availability": "active", "cpu_total": 2000,
            "cpu": 25 + index % 5, "memory": 440 + 3 * index, "memory_total": 1024, "disk": 640,
            "disk_total": 2048, "capacity_memory": 1024, "reserved_cpu": 200, "reserved_memory": 256,
            "rx_rate": 400 + index * 42, "tx_rate": 1200 - index * 45,
        }}})
        ResourceSample.objects.create(collected_at=stamp, application=app, data={
            "deployment": str(job.pk), "desired": 1, "requests": 3 + index % 6,
            "latency": 48 + index % 3, "errors": 0, "replicas": {"sampletask": {
                "slot": 1, "memory": 64 + index % 3, "cpu": 130 + (index % 4) * 20,
                "rx_rate": 400 + index * 42, "tx_rate": 1200 - index * 45,
            }},
        })


def start_https(directory):
    """Separate loopback TLS endpoint for browser WebAuthn tests."""
    import ssl
    import threading
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    from wsgiref.simple_server import make_server

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from django.core.wsgi import get_wsgi_application

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = Path(directory) / "test.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    server = make_server("127.0.0.1", 8770, get_wsgi_application())
    server.base_environ["HTTPS"] = "on"
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def main():
    with TemporaryDirectory(prefix="bumblecd-browser-") as directory:
        os.environ.update(
            DJANGO_SETTINGS_MODULE="config.settings.dev",
            BUMBLECD_DATA_DIR=directory,
            BUMBLECD_DATABASE_URL="",
            BUMBLECD_ORCHESTRATOR="orchestrator.fake:FakeOrchestrator",
            BUMBLECD_ALLOWED_HOSTS="127.0.0.1",
        )
        import django

        django.setup()
        from django.core.management import call_command

        call_command("migrate", verbosity=0, interactive=False)
        setup = "--setup" in sys.argv
        if not setup:
            seed_workspace()
        from django.conf import settings
        from django.test import override_settings

        storages = {**settings.STORAGES, "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
        }}
        with override_settings(
            ALLOWED_HOSTS=["localhost", "127.0.0.1"],
            DEBUG=False, STORAGES=storages, WEB_SETUP=setup, SETUP_TOKEN="test-install-token" if setup else "",
        ):
            call_command("collectstatic", verbosity=0, interactive=False)
            port = 8769 if setup else 8768
            if not setup:
                start_https(directory)
            call_command("runserver", f"127.0.0.1:{port}", use_reloader=False, use_static_handler=False)


if __name__ == "__main__":
    main()
