from django.db import migrations

import peering.fields


class Migration(migrations.Migration):
    dependencies = [("peering", "0112_normalise_prefix_list_entries")]

    operations = [
        migrations.AlterField(
            model_name="directpeeringsession",
            name="password",
            field=peering.fields.SessionPasswordField(blank=True, max_length=255, null=True),
        ),
        migrations.AlterField(
            model_name="internetexchangepeeringsession",
            name="password",
            field=peering.fields.SessionPasswordField(blank=True, max_length=255, null=True),
        ),
        migrations.AlterField(
            model_name="requestedsession",
            name="session_secret",
            field=peering.fields.SessionPasswordField(blank=True, max_length=255),
        ),
    ]
