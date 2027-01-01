from datetime import date

from django.db import migrations
from django.utils import timezone


def preserve_fans(apps, schema_editor):
    preferences = apps.get_model("cartoons", "UserPreference")
    preferences.objects.using(schema_editor.connection.alias).filter(
        fan_until__gt=timezone.now(),
    ).update(fan_manual_until=date.max)


class Migration(migrations.Migration):
    dependencies = [("cartoons", "0063_trumpbid_single")]

    operations = [
        migrations.RunPython(preserve_fans),
        migrations.RemoveField(model_name="userpreference", name="fan_until"),
        migrations.DeleteModel(name="FanLink"),
    ]
