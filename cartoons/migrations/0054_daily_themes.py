import uuid

import django.db.models.deletion as deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cartoons", "0053_manual_fan"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="DailyThemeClock",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID",
                )),
                ("last_day", models.DateField(null=True)),
                ("carry", models.PositiveBigIntegerField(default=0)),
            ],
        ),
        migrations.CreateModel(
            name="DailyTheme",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID",
                )),
                ("title", models.CharField(max_length=180)),
                ("created", models.DateTimeField(auto_now_add=True)),
                ("request_key", models.UUIDField(
                    default=uuid.uuid4, unique=True,
                )),
                ("status", models.CharField(
                    choices=[
                        ("pending", "На проверке"), ("approved", "В пуле"),
                        ("rejected", "Отклонена"), ("selected", "Выбрана"),
                    ], default="pending", max_length=10,
                )),
                ("day", models.DateField(null=True, unique=True)),
                ("fund", models.PositiveBigIntegerField(default=0)),
                ("settled_at", models.DateTimeField(null=True)),
                ("carried_out", models.BooleanField(default=False)),
                ("proposer", models.ForeignKey(
                    null=True, on_delete=deletion.SET_NULL,
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
        ),
        migrations.AddField(
            model_name="leafentry", name="daily_theme",
            field=models.ForeignKey(
                null=True, on_delete=deletion.PROTECT, related_name="ledger",
                to="cartoons.dailytheme",
            ),
        ),
        migrations.CreateModel(
            name="DailyEntry",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID",
                )),
                ("submitted", models.DateTimeField(auto_now_add=True)),
                ("excluded", models.BooleanField(default=False)),
                ("votes", models.PositiveIntegerField(default=0)),
                ("prize", models.PositiveBigIntegerField(default=0)),
                ("author", models.ForeignKey(
                    null=True, on_delete=deletion.SET_NULL,
                    to=settings.AUTH_USER_MODEL,
                )),
                ("cartoon", models.OneToOneField(
                    null=True, on_delete=deletion.SET_NULL,
                    related_name="daily_entry", to="cartoons.cartoon",
                )),
                ("theme", models.ForeignKey(
                    on_delete=deletion.PROTECT, related_name="entries",
                    to="cartoons.dailytheme",
                )),
            ],
            options={
                "constraints": [models.UniqueConstraint(
                    fields=("theme", "author"),
                    name="daily_one_entry_per_author",
                )],
            },
        ),
    ]
