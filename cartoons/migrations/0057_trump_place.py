import django.db.models.deletion as deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cartoons", "0056_remove_editor_theme"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TrumpBid",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID",
                )),
                ("cartoon_title", models.CharField(max_length=100)),
                ("amount", models.PositiveBigIntegerField()),
                ("purchased_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                ("request_key", models.UUIDField(unique=True)),
                ("removed_at", models.DateTimeField(null=True)),
                ("buyer", models.ForeignKey(
                    null=True, on_delete=deletion.SET_NULL,
                    to=settings.AUTH_USER_MODEL,
                )),
                ("cartoon", models.ForeignKey(
                    null=True, on_delete=deletion.SET_NULL,
                    to="cartoons.cartoon",
                )),
                ("payment", models.OneToOneField(
                    on_delete=deletion.PROTECT, to="cartoons.leafentry",
                )),
                ("previous", models.ForeignKey(
                    null=True, on_delete=deletion.PROTECT, related_name="+",
                    to="cartoons.trumpbid",
                )),
                ("removed_by", models.ForeignKey(
                    null=True, on_delete=deletion.SET_NULL, related_name="+",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
        ),
        migrations.CreateModel(
            name="TrumpSlot",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID",
                )),
                ("current", models.ForeignKey(
                    null=True, on_delete=deletion.PROTECT,
                    to="cartoons.trumpbid",
                )),
            ],
        ),
    ]
