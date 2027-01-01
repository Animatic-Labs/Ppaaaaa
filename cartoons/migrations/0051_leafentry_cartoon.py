from datetime import timedelta

from django.db.models import Q
import django.db.models.deletion
from django.db import migrations, models


def link_charges(apps, schema_editor):
    alias = schema_editor.connection.alias
    entries = apps.get_model("cartoons", "LeafEntry").objects.using(alias)
    cartoons = apps.get_model("cartoons", "Cartoon").objects.using(alias)
    prefix = "Озвучка "
    charges = entries.filter(kind="sound", owner__isnull=False)
    for charge in charges.iterator():
        if not charge.reason.startswith(prefix):
            continue
        title = charge.reason[len(prefix):]
        window = (charge.created, charge.created + timedelta(seconds=1))
        matches = cartoons.filter(
            Q(created_at__range=window) | Q(updated_at__range=window),
            author_id=charge.owner_id,
            title=title,
        ).values_list("pk", "title")[:2]
        if len(matches) == 1 and matches[0][1] == title:
            entries.filter(pk=charge.pk).update(cartoon_id=matches[0][0])


class Migration(migrations.Migration):

    dependencies = [
        ("cartoons", "0050_fanlink_leafentry_leaforder_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="leafentry",
            name="cartoon",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="cartoons.cartoon",
            ),
        ),
        migrations.RunPython(link_charges, migrations.RunPython.noop),
    ]
