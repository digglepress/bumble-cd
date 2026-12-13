from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def create_owner_role(apps, schema_editor):
    TeamRole = apps.get_model("core", "TeamRole")
    Access = apps.get_model("core", "TeamMemberAccess")
    User = apps.get_model(settings.AUTH_USER_MODEL.split(".")[0], settings.AUTH_USER_MODEL.split(".")[1])
    role, _ = TeamRole.objects.get_or_create(
        slug="owner",
        defaults={
            "name": "Owner",
            "description": "Full access to every Waggle capability.",
            "permissions": ["*"],
            "is_system": True,
        },
    )
    for user in User.objects.filter(is_superuser=True):
        Access.objects.get_or_create(user_id=user.pk, defaults={"role_id": role.pk, "overrides": {}})


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0002_deployment_policy"),
    ]

    operations = [
        migrations.CreateModel(
            name="TeamRole",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("name", models.CharField(max_length=80, unique=True)),
                ("slug", models.SlugField(max_length=90, unique=True)),
                ("description", models.CharField(blank=True, max_length=240)),
                ("permissions", models.JSONField(blank=True, default=list)),
                ("is_system", models.BooleanField(default=False)),
            ],
            options={"ordering": ["name", "id"]},
        ),
        migrations.CreateModel(
            name="TeamMemberAccess",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("overrides", models.JSONField(blank=True, default=dict)),
                ("role", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="members", to="core.teamrole")),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="waggle_access", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["user__username", "id"]},
        ),
        migrations.RunPython(create_owner_role, migrations.RunPython.noop),
    ]
