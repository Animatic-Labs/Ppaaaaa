import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("cartoons", "0049_cartoon_layers"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="FanLink",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("discord", models.CharField(max_length=24, unique=True)),
                ("started", models.DateField(null=True)),
                ("last", models.DateField(null=True)),
            ],
        ),
        migrations.CreateModel(
            name="LeafEntry",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("created", models.DateTimeField(auto_now_add=True)),
                ("amount", models.BigIntegerField()),
                ("kind", models.CharField(max_length=24)),
                ("actor", models.CharField(blank=True, max_length=150)),
                ("recipient", models.CharField(blank=True, max_length=150)),
                ("reason", models.CharField(max_length=200)),
                (
                    "key",
                    models.CharField(
                        default=uuid.uuid4, max_length=100, unique=True
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="LeafOrder",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("amount", models.PositiveIntegerField()),
                (
                    "payment",
                    models.CharField(max_length=64, null=True, unique=True),
                ),
                ("state", models.CharField(default="new", max_length=20)),
                ("created", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.RemoveConstraint(
            model_name="userpreference",
            name="allowed_profile_badge",
        ),
        migrations.AddField(
            model_name="cartoon",
            name="sound_paid",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="userpreference",
            name="fan_until",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="userpreference",
            name="profile_badge",
            field=models.CharField(
                choices=[
                    ("none", "Без значка"),
                    ("pumpkin", "Тыква"),
                    ("fan", "Фанат"),
                ],
                default="none",
                max_length=10,
            ),
        ),
        migrations.AddConstraint(
            model_name="userpreference",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("profile_badge__in", ["none", "fan"]),
                    models.Q(
                        ("profile_badge", "pumpkin"),
                        ("pumpkin_badge_allowed", True),
                    ),
                    _connector="OR",
                ),
                name="allowed_profile_badge",
            ),
        ),
        migrations.AddField(
            model_name="fanlink",
            name="owner",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="leafentry",
            name="owner",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="leaforder",
            name="owner",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
