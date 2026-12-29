from django.db import migrations, models


def migrate_filter(apps, schema_editor):
    pref = apps.get_model("cartoons", "UserPreference")
    pref.objects.using(schema_editor.connection.alias).filter(
        rec_author_filter=True,
    ).update(rec_filter="author")


def restore_filter(apps, schema_editor):
    pref = apps.get_model("cartoons", "UserPreference")
    pref.objects.using(schema_editor.connection.alias).filter(
        rec_filter="author",
    ).update(rec_author_filter=True)


class Migration(migrations.Migration):
    dependencies = [("cartoons", "0057_trump_place")]

    operations = [
        migrations.AddField(
            model_name="userpreference",
            name="rec_filter",
            field=models.CharField(
                max_length=20, default="no_anonymous",
                choices=[
                    ("no_anonymous", "Кроме анонимных"),
                    ("all", "Все мульты"),
                    ("author", "Автор"),
                ],
            ),
        ),
        migrations.RunPython(migrate_filter, restore_filter),
        migrations.RemoveField(
            model_name="userpreference",
            name="rec_author_filter",
        ),
    ]
