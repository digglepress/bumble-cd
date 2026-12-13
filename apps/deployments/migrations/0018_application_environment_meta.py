from django.db import migrations

import apps.core.fields


class Migration(migrations.Migration):

    dependencies = [
        ("deployments", "0017_alter_deployment_operation"),
    ]

    operations = [
        migrations.AddField(
            model_name="application",
            name="environment_meta",
            field=apps.core.fields.EncryptedJSONField(blank=True, default=dict),
        ),
    ]
