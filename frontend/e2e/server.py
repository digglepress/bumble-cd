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


def main():
    with TemporaryDirectory(prefix="waggle-browser-") as directory:
        os.environ.update(
            DJANGO_SETTINGS_MODULE="config.settings.dev",
            WAGGLE_DATA_DIR=directory,
            WAGGLE_DATABASE_URL="",
            WAGGLE_ORCHESTRATOR="orchestrator.fake:FakeOrchestrator",
            WAGGLE_ALLOWED_HOSTS="127.0.0.1",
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
            DEBUG=False, STORAGES=storages, WEB_SETUP=setup, SETUP_TOKEN="test-install-token" if setup else "",
        ):
            call_command("collectstatic", verbosity=0, interactive=False)
            port = 8769 if setup else 8768
            call_command("runserver", f"127.0.0.1:{port}", use_reloader=False, use_static_handler=False)


if __name__ == "__main__":
    main()
