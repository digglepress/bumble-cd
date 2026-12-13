from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("deployments", "0018_application_environment_meta"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="application",
            name="secret_names",
        ),
    ]
