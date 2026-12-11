import netfields.fields
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("net", "0012_prefixlistentry")]

    operations = [
        migrations.AlterField(
            model_name="connection", name="mac_address", field=netfields.fields.MACAddressField(blank=True, null=True)
        )
    ]
