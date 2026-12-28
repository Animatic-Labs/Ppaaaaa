import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def link_actors(apps, schema_editor):
    alias = schema_editor.connection.alias
    users = apps.get_model(settings.AUTH_USER_MODEL).objects.using(alias)
    entries = apps.get_model("cartoons", "LeafEntry").objects.using(alias)
    entries = entries.filter(kind__in=["issue", "award"]).exclude(actor="")
    for user in users.filter(is_superuser=True).iterator():
        matches = entries.filter(
            actor=user.username,
            created__gte=user.date_joined,
        )
        for pk, name in matches.values_list("pk", "actor").iterator():
            if name == user.username:
                entries.filter(pk=pk).update(actor_user_id=user.pk)


class Migration(migrations.Migration):

    dependencies = [
        ("cartoons", "0051_leafentry_cartoon"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="leafentry",
            name="actor_user",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(link_actors, migrations.RunPython.noop),
    ]
